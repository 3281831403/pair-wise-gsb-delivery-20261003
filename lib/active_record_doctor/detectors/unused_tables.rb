# frozen_string_literal: true

require "active_record_doctor/detectors/base"
require "active_record_doctor/detectors/unused_tables/view_catalog"

module ActiveRecordDoctor
  module Detectors
    class UnusedTables < Base # :nodoc:
      @description = "detect tables not referenced by any model or view"
      @config = {
        ignore_tables: {
          description: "tables whose corresponding models should not be checked for existence",
          global: true
        }
      }

      private

      def message(table:, status:, detail: nil)
        case status
        when :droppable
          "The #{table} table is not referenced by any Rails model or view visible in the catalog and can be dropped"
        when :uncertain
          "The #{table} table has no Rails model; its usage could not be confirmed: #{detail}"
        else
          raise("unknown unused_tables status #{status.inspect}")
        end
      end

      def detect
        each_connection_scope do |connection, scope_name, model_tables|
          catalog = ViewCatalog.new(connection, scope_name: scope_name, logger: @logger)

          catalog.tables.each do |table|
            next if ignored?(table, config(:ignore_tables))

            if model_tables.include?(table)
              log("#{table} - referenced by a Rails model in #{scope_name}; retained")
              next
            end

            usage = analyze_table(catalog, table)
            report_usage(table, usage, scope_name)
          end

          report_unresolvable(catalog)
        end
      end

      # Enumerates each database connection reachable from the loaded Rails
      # models together with the tables their models are bound to. Each
      # connection is analyzed against its own catalog, so tables in another
      # schema or database are attributed to the scope that can see them.
      def each_connection_scope
        scopes = {}

        # Include every established connection pool even when no loaded model
        # uses it, otherwise tables without any model would be skipped instead
        # of diagnosed.
        ActiveRecord::Base.connection_handler.each_connection_pool do |pool|
          scopes[connection_for(pool)] = { tables: Set.new }
        end

        models.each do |model|
          connection = model.connection
          table_name = model.table_name
          next if table_name.nil?
          next if model.abstract_class?
          # Stale model classes can remain loaded after their tables were
          # dropped. A binding only counts when the table is visible in the
          # model's own catalog, otherwise a leftover class would hide an
          # actually unused table.
          next unless connection.data_sources.include?(table_name.to_s)

          scopes[connection] ||= { tables: Set.new }
          scopes[connection][:tables] << table_name.to_s
        end

        scopes.each do |connection, data|
          scope_name = scope_name_for(connection)
          log("Analyzing catalog visible to #{scope_name}") do
            yield(connection, scope_name, data[:tables])
          end
        end
      end

      def connection_for(pool)
        if pool.respond_to?(:lease_connection)
          pool.lease_connection
        else
          pool.connection
        end
      end

      def scope_name_for(connection)
        db_config = connection.pool.db_config
        "#{db_config.name} (#{connection.adapter_name})"
      rescue StandardError
        connection.adapter_name
      end

      def analyze_table(catalog, table)
        result = Usage.new

        catalog.views.each do |view|
          walk_view_chain(catalog, view, [view], Set.new([view]), table, result)
        end

        apply_catalog_uncertainty(catalog, table, result)

        result
      end

      # Follows a single view chain. The visited set is duplicated at every
      # step and kept per chain so dependency cycles are explained instead of
      # aborting the walk; only edges taken from the actual catalog participate.
      def walk_view_chain(catalog, current_view, path, visited, target, result)
        if catalog.definition_errors.key?(current_view)
          result.chains << path
          return
        end

        (catalog.edges[current_view] || []).each do |reference|
          resolution = catalog.resolve(reference)

          case resolution.status
          when :missing
            # Recorded on the catalog during construction; nothing to follow.
            next
          when :ambiguous
            next
          else
            relation = resolution.relations.first

            if relation == target
              result.add_used(path + [relation])
            elsif catalog.views.include?(relation)
              if visited.include?(relation)
                cycle = path[path.index(relation)..] + [relation]
                log(
                  "Dependency cycle reached from #{path.first}: #{cycle.join(' -> ')}; " \
                  "the chain beyond the cycle is not treated as evidence"
                )
                next
              end

              walk_view_chain(
                catalog,
                relation,
                path + [relation],
                visited.dup.add(relation),
                target,
                result
              )
            end
          end
        end
      end

      def apply_catalog_uncertainty(catalog, table, result)
        reasons = catalog.unresolvable_names[table].dup

        catalog.definition_errors.each_key do |view|
          reasons << "view #{view} definition is not readable in the visible catalog"
        end

        return if reasons.empty?

        result.reasons.concat(reasons)
        result.status = :uncertain if result.status != :used
      end

      # Relations referenced by views but absent from the visible tables still
      # need an explicit, uncertain entry: not seeing them in the catalog does
      # not prove they can be dropped.
      def report_unresolvable(catalog)
        catalog.unresolvable_names.each do |name, reasons|
          next if catalog.tables.include?(name)
          next if ignored?(name, config(:ignore_tables))

          problem!(
            table: name,
            status: :uncertain,
            detail: reasons.uniq.join("; ")
          )
        end
      end

      def report_usage(table, usage, scope_name)
        case usage.status
        when :used
          log("#{table} - reached by view chain(s) in #{scope_name}; retained")
          usage.chains.each do |chain|
            log("  evidence: #{chain.join(' -> ')}")
          end
        when :uncertain
          problem!(
            table: table,
            status: :uncertain,
            detail: usage.reasons.uniq.join("; ")
          )
        else
          problem!(table: table, status: :droppable)
        end
      end

      # Accumulates evidence gathered for a single table.
      class Usage
        attr_reader :chains, :reasons
        attr_accessor :status

        def initialize
          @status = :none
          @chains = []
          @reasons = []
        end

        def add_used(chain)
          @chains << chain
          @status = :used
        end
      end
    end
  end
end
