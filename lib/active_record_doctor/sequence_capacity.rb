# frozen_string_literal: true

require "json"
require "active_record_doctor/utils"

module ActiveRecordDoctor
  # Evidence-based capacity readings for sequences backing short primary keys.
  #
  # The calculator is intentionally independent from Active Record so tests can
  # drive the detector with a small local catalog double. The default catalog
  # adapter reads PostgreSQL catalogs through the current connection.
  module SequenceCapacity
    POSITION_LIST_LIMIT = 64

    class Error < StandardError; end
    class UnsupportedCatalog < Error; end

    class OwnershipChanged < Error
      attr_reader :column_sample, :sequence_sample

      def initialize(message, column_sample: nil, sequence_sample: nil)
        super(message)
        @column_sample = column_sample
        @sequence_sample = sequence_sample
      end
    end

    def self.read(
      table:, column:, catalog:, connection: nil, diagnostic: nil,
      clock: -> { Time.now.utc }
    )
      Inspector.new(clock: clock).read(
        table: table,
        column: column,
        catalog: catalog,
        connection: connection,
        diagnostic: diagnostic
      )
    end

    def self.calculate(snapshot, table_max_id: nil, column_sample: nil)
      Calculator.new(
        snapshot,
        table_max_id: table_max_id,
        column_sample: column_sample
      ).call
    end

    def self.error_receipt(
      table:, column:, diagnostic:, error:, clock: -> { Time.now.utc }
    )
      {
        status: :unavailable,
        detector: "short_primary_key_type",
        sampled_at: clock.call.utc.iso8601,
        target: { table: table.to_s, column: column_name(column) },
        diagnostic: diagnostic,
        connection: nil,
        sources: [],
        sequence: nil,
        capacity: Calculator.empty_capacity,
        uncertainties: ["sequence_read_failed: #{error.class}: #{error.message}"]
      }
    end

    def self.column_name(column)
      column.respond_to?(:name) ? column.name.to_s : column.to_s
    end

    def self.field(sample, *keys)
      return nil if sample.nil?

      keys.each do |key|
        if sample.is_a?(Hash)
          return sample[key] if sample.key?(key)
          string_key = key.to_s
          return sample[string_key] if sample.key?(string_key)
        elsif sample.respond_to?(key)
          return sample.public_send(key)
        end
      end

      nil
    end

    def self.integer_field(sample, *keys)
      value = field(sample, *keys)
      return nil if value.nil?
      return value.to_i if value.is_a?(Numeric)
      return value.to_i if value.to_s.match?(/\A-?\d+\z/)

      nil
    end

    def self.boolean_field(sample, *keys)
      value = field(sample, *keys)
      return nil if value.nil?
      return value unless [true, false].include?(value)

      ["true", "t", "1", "yes", "y"].include?(value.to_s.downcase)
    end

    # Orchestrates the two catalog reads and turns their evidence into a
    # receipt. All catalog failures are retained as reasons instead of being
    # allowed to discard the still-valid primary-key type diagnostic.
    class Inspector
      def initialize(clock: -> { Time.now.utc })
        @clock = clock
      end

      def read(table:, column:, catalog:, connection:, diagnostic:)
        column_name = SequenceCapacity.column_name(column)
        sampled_at = @clock.call.utc.iso8601
        sources = []
        uncertainties = []

        column_sample = nil
        begin
          column_sample = read_column_sample(catalog, table, column_name)
          sources << source_record(
            column_sample,
            kind: "column_catalog",
            sampled_at: sampled_at
          )
        rescue StandardError => error
          uncertainties <<
            "column_catalog_read_failed: #{error.class}: #{error.message}"
        end
        sources << column_metadata_source(column, connection, sampled_at)

        sequence_sample = nil
        begin
          sequence_sample = read_sequence_sample(
            catalog, table, column_name, column_sample
          )
          sources << source_record(
            sequence_sample,
            kind: "sequence_catalog",
            sampled_at: sampled_at
          )
        rescue OwnershipChanged
          raise
        rescue StandardError => error
          uncertainties <<
            "sequence_catalog_read_failed: #{error.class}: #{error.message}"
          return catalog_failure_receipt(
            status: :unavailable,
            table: table,
            column_name: column_name,
            diagnostic: diagnostic,
            sampled_at: sampled_at,
            connection: connection_identity(connection, nil, column_sample),
            sources: sources,
            sequence_sample: nil,
            uncertainties: uncertainties
          )
        end

        table_max_id, _table_max_error = read_table_max(
          catalog, table, column_name, sequence_sample
        )
        if _table_max_error
          uncertainties << _table_max_error
        elsif !table_max_id.nil?
          sources << {
            kind: "table_maximum",
            source: source_name(catalog, sequence_sample),
            connection_id: SequenceCapacity.field(sequence_sample, :connection_id),
            value: table_max_id,
            sampled_at: sampled_at
          }
        end

        ownership = verify_ownership(column_sample, sequence_sample, table, column_name)
        capacity = Calculator.new(
          sequence_sample,
          table_max_id: table_max_id,
          column_sample: column_sample
        ).call

        uncertainties.concat(Array(capacity[:uncertainties]))
        uncertainties.concat(ownership[:reasons])
        status =
          if ownership[:changed]
            :ownership_changed
          elsif ownership[:verified] && capacity[:reliable]
            :confirmed
          else
            :partial
          end

        if ownership[:changed]
          capacity = capacity.merge(
            reliable: false,
            status: :unreliable,
            remaining_count: nil,
            current_cycle_remaining_count: nil,
            unreserved_positions: [],
            possible_connection_reserved_positions: []
          )
        end

        {
          status: status,
          detector: "short_primary_key_type",
          sampled_at: sampled_at,
          connection: connection_identity(connection, sequence_sample, column_sample),
          target: { table: table.to_s, column: column_name },
          diagnostic: diagnostic,
          sources: compact_hashes(sources),
          sequence: sequence_summary(sequence_sample),
          capacity: capacity,
          uncertainties: uncertainties.uniq,
          ownership: {
            verified: ownership[:verified],
            changed: ownership[:changed]
          }
        }
      rescue OwnershipChanged => error
        ownership_error_receipt(error, table, column, diagnostic)
      rescue StandardError => error
        SequenceCapacity.error_receipt(
          table: table,
          column: column,
          diagnostic: diagnostic,
          error: error,
          clock: @clock
        )
      end

      def catalog_failure_receipt(
        status:, table:, column_name:, diagnostic:, sampled_at:, connection:,
        sources:, sequence_sample:, uncertainties:
      )
        {
          status: status,
          detector: "short_primary_key_type",
          sampled_at: sampled_at,
          connection: connection,
          target: { table: table.to_s, column: column_name },
          diagnostic: diagnostic,
          sources: compact_hashes(sources),
          sequence: sequence_summary(sequence_sample),
          capacity: Calculator.empty_capacity.merge(
            uncertainties: uncertainties.uniq
          ),
          uncertainties: uncertainties.uniq,
          ownership: { verified: false, changed: false }
        }
      end

      private

      def read_column_sample(catalog, table, column_name)
        return nil unless catalog.respond_to?(:column_sample)

        catalog.column_sample(table: table.to_s, column: column_name)
      end

      def read_sequence_sample(catalog, table, column_name, column_sample)
        if catalog.respond_to?(:sequence_snapshot)
          catalog.sequence_snapshot(
            table: table.to_s,
            column: column_name,
            column_sample: column_sample
          )
        elsif catalog.respond_to?(:read)
          catalog.read(table: table.to_s, column: column_name)
        else
          raise UnsupportedCatalog, "catalog must implement #sequence_snapshot or #read"
        end
      end

      def read_table_max(catalog, table, column_name, sequence_sample)
        method =
          if catalog.respond_to?(:table_maximum)
            :table_maximum
          elsif catalog.respond_to?(:table_max)
            :table_max
          end
        return [nil, nil] unless method

        [
          catalog.public_send(
            method,
            table: table.to_s,
            column: column_name,
            sequence_sample: sequence_sample
          ),
          nil
        ]
      rescue StandardError => error
        [nil, "table_max_unreadable: #{error.class}: #{error.message}"]
      end

      def source_record(sample, kind:, sampled_at:)
        {
          kind: kind,
          source: SequenceCapacity.field(sample, :source, :source_name) || "catalog",
          connection_id: SequenceCapacity.field(sample, :connection_id),
          revision: SequenceCapacity.field(sample, :catalog_revision, :revision),
          query: SequenceCapacity.field(sample, :query),
          sampled_at: SequenceCapacity.field(sample, :sampled_at) || sampled_at
        }
      end

      def column_metadata_source(column, connection, sampled_at)
        {
          kind: "column_metadata",
          source: "active_record_connection.columns",
          connection_id: connection_id_from(connection),
          column_type: SequenceCapacity.field(column, :type),
          sql_type: SequenceCapacity.field(column, :sql_type),
          sampled_at: sampled_at
        }
      end

      def source_name(catalog, sample)
        SequenceCapacity.field(sample, :source, :source_name) ||
          (catalog.respond_to?(:source_name) ? catalog.source_name : catalog.class.name)
      end

      def connection_identity(connection, sequence_sample, column_sample)
        identity = {
          adapter: connection_adapter(connection),
          database: connection_database(connection),
          connection_id: connection_id_from(connection) ||
            SequenceCapacity.field(sequence_sample, :connection_id) ||
            SequenceCapacity.field(column_sample, :connection_id)
        }
        identity.compact
      end

      def connection_adapter(connection)
        connection.respond_to?(:adapter_name) ? connection.adapter_name : nil
      end

      def connection_database(connection)
        return connection.current_database if connection.respond_to?(:current_database)
        SequenceCapacity.field(connection, :database)
      end

      def connection_id_from(connection)
        return nil if connection.nil?
        return connection.connection_id if connection.respond_to?(:connection_id)
        SequenceCapacity.field(connection, :connection_id, :id)
      end

      def verify_ownership(column_sample, sequence_sample, table, column_name)
        expected_schema = SequenceCapacity.field(column_sample, :schema, :table_schema)
        actual_schema = SequenceCapacity.field(sequence_sample, :owned_schema, :schema)
        actual_table = SequenceCapacity.field(
          sequence_sample, :owned_table, :owner_table, :table
        )
        actual_column = SequenceCapacity.field(
          sequence_sample, :owned_column, :owner_column, :column
        )

        reasons = []
        verified = true
        changed = false

        if actual_table.nil? || actual_column.nil?
          verified = false
          reasons << "sequence_ownership_unproven: catalog did not report the owning table and column"
        elsif actual_table.to_s != table.to_s || actual_column.to_s != column_name.to_s
          verified = false
          changed = true
          reasons <<
            "ownership_changed_between_samples: sequence " \
            "#{sequence_name(sequence_sample)} is owned by " \
            "#{actual_table}.#{actual_column}, while the column sample " \
            "identified #{table}.#{column_name}"
        elsif expected_schema && actual_schema && expected_schema.to_s != actual_schema.to_s
          verified = false
          changed = true
          reasons << "ownership_schema_changed_between_samples: #{expected_schema} != #{actual_schema}"
        end

        column_revision = SequenceCapacity.field(column_sample, :catalog_revision, :revision)
        sequence_revision = SequenceCapacity.field(sequence_sample, :catalog_revision, :revision)
        if column_revision && sequence_revision && column_revision != sequence_revision
          reasons << "catalog_revision_changed_between_samples: " \
                     "#{column_revision} -> #{sequence_revision}"
        end

        { verified: verified, changed: changed, reasons: reasons }
      end

      def sequence_name(sample)
        [
          SequenceCapacity.field(sample, :sequence_schema, :schema),
          SequenceCapacity.field(sample, :sequence_name, :name)
        ].compact.join(".")
      end

      def sequence_summary(sample)
        return nil if sample.nil?

        {
          schema: SequenceCapacity.field(sample, :sequence_schema, :schema),
          name: SequenceCapacity.field(sample, :sequence_name, :name),
          connection_id: SequenceCapacity.field(sample, :connection_id),
          start_value: SequenceCapacity.integer_field(sample, :start_value, :start),
          increment_by: SequenceCapacity.integer_field(sample, :increment_by, :increment, :step),
          minimum_value: SequenceCapacity.integer_field(sample, :minimum_value, :min_value, :min),
          maximum_value: SequenceCapacity.integer_field(sample, :maximum_value, :max_value, :max),
          cycle: SequenceCapacity.boolean_field(sample, :cycle, :is_cycled, :cycle_option),
          called: SequenceCapacity.boolean_field(sample, :called, :is_called),
          last_value: SequenceCapacity.integer_field(sample, :last_value),
          reserved_through: SequenceCapacity.integer_field(sample, :reserved_through, :reserved_to),
          owned_table: SequenceCapacity.field(sample, :owned_table, :owner_table),
          owned_column: SequenceCapacity.field(sample, :owned_column, :owner_column),
          catalog_revision: SequenceCapacity.field(sample, :catalog_revision, :revision)
        }
      end

      def ownership_error_receipt(error, table, column, diagnostic)
        column_sample = error.column_sample
        sequence_sample = error.sequence_sample
        {
          status: :ownership_changed,
          detector: "short_primary_key_type",
          sampled_at: @clock.call.utc.iso8601,
          target: { table: table.to_s, column: SequenceCapacity.column_name(column) },
          diagnostic: diagnostic,
          connection: nil,
          sources: [
            source_record(column_sample, kind: "column_catalog", sampled_at: @clock.call.utc.iso8601),
            source_record(
              sequence_sample,
              kind: "sequence_catalog",
              sampled_at: @clock.call.utc.iso8601
            )
          ].compact,
          sequence: sequence_summary(sequence_sample),
          capacity: Calculator.empty_capacity.merge(
            status: :unreliable,
            uncertainties: [error.message]
          ),
          uncertainties: [error.message]
        }
      end

      def compact_hashes(records)
        records.map { |record| record.compact }.reject { |record| record.empty? }
      end
    end

    # Pure arithmetic for one sequence snapshot. Counts are always counts of
    # progression positions still after the durable reservation cursor and
    # inside the current non-wrapped cycle.
    class Calculator
      def initialize(snapshot, table_max_id: nil, column_sample: nil)
        @snapshot = snapshot
        @table_max_id = table_max_id
        @column_sample = column_sample
        @uncertainties = []
      end

      def call
        if @snapshot.nil?
          return empty_result(
            "sequence_snapshot_missing: no sequence catalog row was available"
          )
        end

        start = integer(:start_value, :start)
        signed_step = integer(:increment_by, :increment)
        step = integer(:step)
        signed_step ||= signed_step_from_direction(step)
        minimum = integer(:minimum_value, :min_value, :min)
        maximum = integer(:maximum_value, :max_value, :max)
        cycle = boolean(:cycle, :is_cycled, :cycle_option) || false
        called = boolean(:called, :is_called)
        reserved = integer(:reserved_through, :reserved_to)
        last_value = integer(:last_value)

        validate_bounds!(start, signed_step, minimum, maximum)
        return unreliable_result if @uncertainties.any?

        step_abs = signed_step.abs
        direction = signed_step.negative? ? :desc : :asc
        cursor, cursor_basis = resolve_cursor(reserved, called, last_value, start)
        validate_cursor!(cursor, start, step_abs, minimum, maximum)
        return unreliable_result if @uncertainties.any?

        first_unreserved = cursor.nil? ? start : cursor + signed_step
        count, last_unreserved = count_positions(
          first: first_unreserved,
          signed_step: signed_step,
          step_abs: step_abs,
          minimum: minimum,
          maximum: maximum,
          direction: direction
        )

        positions =
          if count <= POSITION_LIST_LIMIT
            Array.new(count) { |index| first_unreserved + index * signed_step }
          else
            []
          end

        wrap_target = direction == :asc ? minimum : maximum
        add_cycle_note(cycle, count, last_unreserved, wrap_target, direction)

        reserved_positions = progression_positions(start, cursor, signed_step, step_abs)
        corroborated = corroborated_positions(reserved_positions, @table_max_id)
        # A cycled sequence reuses identifiers in later rounds. Its historical
        # cursor range cannot be interpreted as a one-way reservation gap.
        candidates = cycle ? [] : reserved_positions - corroborated
        connection_headroom = connection_headroom(snapshot)

        {
          reliable: true,
          status: :confirmed,
          direction: direction,
          step: step_abs,
          signed_step: signed_step,
          start_value: start,
          minimum_value: minimum,
          maximum_value: maximum,
          cycle: cycle,
          called: called,
          cursor: cursor,
          cursor_basis: cursor_basis,
          persisted_reserved_through: reserved || cursor,
          remaining_count: count,
          current_cycle_remaining_count: count,
          unreserved_positions: positions,
          first_unreserved: count.positive? ? first_unreserved : nil,
          last_unreserved: count.positive? ? last_unreserved : nil,
          wrap_target_position: cycle ? wrap_target : nil,
          wrapped_positions_counted_as_headroom: false,
          reserved_positions: reserved_positions,
          table_max_id: @table_max_id,
          table_max_corroborated_positions: corroborated,
          possible_connection_reserved_positions: candidates,
          connection_headroom: connection_headroom,
          uncertainties: @uncertainties.uniq
        }
      end

      def self.empty_capacity
        {
          reliable: false,
          status: :unavailable,
          remaining_count: nil,
          current_cycle_remaining_count: nil,
          unreserved_positions: [],
          possible_connection_reserved_positions: [],
          uncertainties: []
        }
      end

      private

      attr_reader :snapshot

      def integer(*keys)
        SequenceCapacity.integer_field(snapshot, *keys)
      end

      def boolean(*keys)
        SequenceCapacity.boolean_field(snapshot, *keys)
      end

      def signed_step_from_direction(step)
        return nil if step.nil?

        direction = SequenceCapacity.field(snapshot, :direction)
        descending =
          direction.to_s.downcase == "desc" || direction == -1 ||
          direction == "-1"
        descending ? -step.abs : step.abs
      end

      def validate_bounds!(start, signed_step, minimum, maximum)
        if signed_step.nil? || signed_step.zero?
          @uncertainties << "missing_step: sequence increment/direction is not catalog-proven"
        end
        @uncertainties << "missing_start: sequence start value is not catalog-proven" if start.nil?
        if minimum.nil? || maximum.nil?
          @uncertainties << "missing_bounds: minimum or maximum is not catalog-proven"
        end
        return if @uncertainties.any?

        if start < minimum || start > maximum
          @uncertainties << "invalid_start: start #{start} is outside #{minimum}..#{maximum}"
        end
        if minimum > maximum
          @uncertainties << "invalid_bounds: minimum #{minimum} is greater than maximum #{maximum}"
        end
      end

      def resolve_cursor(reserved, called, last_value, start)
        if !reserved.nil?
          [reserved, "persisted_reserved_through"]
        elsif called == true && !last_value.nil?
          [last_value, "sequence_last_value_called"]
        elsif called == false
          [nil, "never_called_start_is_first_allocation"]
        elsif !last_value.nil?
          [last_value, "last_value_without_call_state"]
        else
          [nil, "no_persisted_cursor"]
        end
      end

      def validate_cursor!(cursor, start, step_abs, minimum, maximum)
        return if cursor.nil?

        if cursor < minimum || cursor > maximum
          @uncertainties << "invalid_reservation_cursor: #{cursor} is outside #{minimum}..#{maximum}"
        end
        if ((cursor - start) % step_abs) != 0
          @uncertainties <<
            "misaligned_reservation_cursor: #{cursor} is not on the " \
            "#{start} + n*#{step_abs} progression"
        end
      end

      def count_positions(first:, signed_step:, step_abs:, minimum:, maximum:, direction:)
        if direction == :asc
          return [0, nil] if first > maximum

          count = (maximum - first) / step_abs + 1
          [count, first + (count - 1) * signed_step]
        else
          return [0, nil] if first < minimum

          count = (first - minimum) / step_abs + 1
          [count, first - (count - 1) * step_abs]
        end
      end

      def add_cycle_note(cycle, count, last_unreserved, wrap_target, _direction)
        if cycle
          if count.zero?
            @uncertainties <<
              "cycle_wrap_reuses_identifiers: current cycle is exhausted; " \
              "next allocation wraps to #{wrap_target}, a repeated number " \
              "that is not reliable new headroom"
          else
            @uncertainties <<
              "cycle_wrap_reuses_identifiers: after #{last_unreserved} the " \
              "sequence may wrap to #{wrap_target}; wrapped positions are " \
              "excluded from current-cycle remaining count"
          end
        elsif count.zero?
          @uncertainties <<
            "sequence_boundary_reached: no non-cycling progression position " \
            "remains before the boundary"
        end
      end

      def progression_positions(start, cursor, signed_step, step_abs)
        return [] if cursor.nil?

        if signed_step.positive?
          return [] if cursor < start
          count = (cursor - start) / step_abs + 1
          return [] if count > POSITION_LIST_LIMIT
          Array.new(count) { |index| start + index * signed_step }
        else
          return [] if cursor > start
          count = (start - cursor) / step_abs + 1
          return [] if count > POSITION_LIST_LIMIT
          Array.new(count) { |index| start - index * step_abs }
        end
      end

      def corroborated_positions(reserved_positions, table_max_id)
        return [] if table_max_id.nil? || reserved_positions.empty?
        reserved_positions.include?(table_max_id) ? [table_max_id] : []
      end

      def connection_headroom(sample)
        leases = SequenceCapacity.field(sample, :connection_leases, :leases) || []
        if leases.empty?
          return {
            status: :unknown,
            reason: "catalog does not expose per-connection caches or uncommitted leases"
          }
        end

        normalized = Array(leases).map do |lease|
          {
            connection_id: SequenceCapacity.field(lease, :connection_id, :id),
            source: SequenceCapacity.field(lease, :source, :kind) || "connection_lease",
            available_positions: Array(
              SequenceCapacity.field(
                lease, :available_positions, :cached_positions
              )
            ),
            reserved_positions: Array(SequenceCapacity.field(lease, :reserved_positions)),
            observed_at: SequenceCapacity.field(lease, :observed_at, :sampled_at)
          }
        end

        {
          status: :observed,
          leases: normalized,
          available_position_count: normalized.sum { |lease| lease[:available_positions].size }
        }
      end

      def empty_result(reason)
        Calculator.empty_capacity.merge(uncertainties: [reason])
      end

      def unreliable_result
        Calculator.empty_capacity.merge(uncertainties: @uncertainties)
      end
    end

    # Default catalog adapter for the current Active Record connection. The
    # acceptance tests replace this with an in-memory catalog double.
    class Catalog
      def initialize(connection)
        @connection = connection
      end

      def source_name
        "active_record_#{@connection.adapter_name.downcase}_catalog"
      end

      def column_sample(table:, column:)
        column_object = @connection.columns(table).find { |candidate| candidate.name == column }
        {
          source: source_name,
          connection_id: connection_id,
          table: table,
          column: column,
          column_type: column_object&.type,
          sql_type: column_object&.sql_type,
          sampled_at: Time.now.utc.iso8601
        }
      end

      def sequence_snapshot(table:, column:, column_sample: nil)
        unless ActiveRecordDoctor::Utils.postgresql?(@connection)
          raise UnsupportedCatalog,
                "sequence catalog reading is not supported for #{@connection.adapter_name}"
        end

        quoted_table = @connection.quote(table)
        quoted_column = @connection.quote(column)
        qualified_name = @connection.select_value(
          "SELECT pg_get_serial_sequence(#{quoted_table}, #{quoted_column})"
        )
        if qualified_name.nil? || qualified_name.to_s.empty?
          raise Error, "no sequence is owned by #{table}.#{column}"
        end

        schema, sequence_name = split_qualified_name(qualified_name)
        definition = @connection.select_one(<<~SQL)
          SELECT n.nspname AS sequence_schema,
                 c.relname AS sequence_name,
                 s.seqstart AS start_value,
                 s.seqincrement AS increment_by,
                 s.seqmin AS minimum_value,
                 s.seqmax AS maximum_value,
                 s.seqcycle AS cycle
          FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
          JOIN pg_sequence s ON s.seqrelid = c.oid
          WHERE c.relkind = 'S'
            AND n.nspname = #{@connection.quote(schema)}
            AND c.relname = #{@connection.quote(sequence_name)}
        SQL
        if definition.nil?
          raise Error, "sequence catalog row missing for #{qualified_name}"
        end

        state = @connection.select_one(
          "SELECT last_value, is_called FROM #{@connection.quote_table_name(qualified_name)}"
        )

        definition.merge(
          "source" => source_name,
          "connection_id" => connection_id,
          "last_value" => state["last_value"],
          "called" => state["is_called"],
          "owned_schema" => schema,
          "owned_table" => table,
          "owned_column" => column
        )
      end

      def table_maximum(table:, column:, sequence_sample: nil)
        quoted_column = @connection.quote_column_name(column)
        quoted_table = @connection.quote_table_name(table)
        @connection.select_value(
          "SELECT MAX(#{quoted_column}) FROM #{quoted_table}"
        )
      end

      private

      def connection_id
        database =
          @connection.respond_to?(:current_database) ?
            @connection.current_database : nil
        [@connection.adapter_name, database].compact.join(":")
      end

      def split_qualified_name(qualified_name)
        parts = qualified_name.to_s.split(".")
        if parts.size >= 2
          [parts[0].delete("\""), parts[1..].join(".").delete("\"")]
        else
          ["public", qualified_name.to_s.delete("\"")]
        end
      end
    end
  end
end
