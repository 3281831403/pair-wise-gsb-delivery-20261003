# frozen_string_literal: true

module ActiveRecordDoctor
  module Detectors
    class MismatchedForeignKeyType < Base # :nodoc:
      # One position-aligned pair from a foreign key.
      #
      # The reading keeps the constraint, the connection used for each side and
      # the resolved column objects. This lets a diagnostic be traced back to
      # the exact pair and the type evidence used for its verdict.
      PairReading = Struct.new(
        :constraint,
        :position,
        :source_table,
        :target_table,
        :source_name,
        :target_name,
        :source_column,
        :target_column,
        :source_connection,
        :target_connection,
        :status,
        :reason,
        :source_type,
        :target_type,
        :source_effective_type,
        :target_effective_type,
        keyword_init: true
      ) do
        def constraint_name
          constraint.respond_to?(:name) ? constraint.name : nil
        end

        def matching?
          status == :matching
        end

        def mismatching?
          status == :mismatching
        end

        def unverified?
          status == :unverified
        end

        def incomplete?
          status == :incomplete
        end

        def confirmed?
          matching? || mismatching?
        end

        def diagnostic_attributes
          {
            from_table: source_table,
            from_column: source_name,
            from_type: source_type,
            to_table: target_table,
            to_column: target_name,
            to_type: target_type
          }
        end

        def evidence_description
          case reason
          when :constraint_columns_incomplete
            missing = []
            missing << "source column at position #{position + 1}" if source_name.nil?
            missing << "target column at position #{position + 1}" if target_name.nil?

            "constraint #{constraint_name.inspect} on #{source_table} " \
              "is missing #{missing.join(" and ")}"
          when :column_definition_unavailable
            if source_column.nil?
              "column definition for source #{source_name.inspect} " \
                "on #{source_table} could not be read"
            else
              "column definition for target #{target_name.inspect} " \
                "on #{target_table} could not be read"
            end
          when :domain_evidence_missing
            "type compatibility cannot be confirmed for #{source_name.inspect} " \
              "(#{source_type.inspect}) and #{target_name.inspect} " \
              "(#{target_type.inspect}) because the current connection cannot " \
              "confirm the domain base type and constraints"
          else
            reason.to_s
          end
        end
      end

      # Normalizes only type spellings that represent the same adapter storage
      # type. Distinct widths such as smallint and bigint remain distinct.
      module TypeComparison # :nodoc:
        INTEGER_ALIASES = {
          "int2" => "smallint",
          "smallint" => "smallint",
          "int4" => "integer",
          "integer" => "integer",
          "int" => "integer",
          "serial" => "integer",
          "int8" => "bigint",
          "bigint" => "bigint",
          "bigserial" => "bigint",
          "tinyint" => "tinyint",
          "mediumint" => "mediumint"
        }.freeze

        KNOWN_TYPES = [
          "smallint", "integer", "bigint", "tinyint", "mediumint",
          "real", "float", "double precision",
          "numeric", "decimal",
          "boolean", "bool",
          "text", "string", "varchar", "character varying", "character", "char",
          "date", "time", "timestamp", "timestamp without time zone",
          "timestamp with time zone", "timestamptz", "datetime",
          "json", "jsonb", "uuid",
          "binary", "varbinary", "blob", "bytea", "xml",
          "cidr", "inet", "macaddr", "bit", "bit varying"
        ].freeze

        module_function

        def canonical_type(type)
          return nil if type.nil?

          normalized = type.to_s.strip.downcase
          normalized = normalized.sub(/\s*\([^)]*\)\s*/, " ").strip
          normalized = normalized.gsub(/\s+/, " ")
          INTEGER_ALIASES.fetch(normalized, normalized)
        end

        def confirmable_type?(canonical_type)
          INTEGER_ALIASES.key?(canonical_type) || KNOWN_TYPES.include?(canonical_type)
        end
      end

      # Resolves domain evidence through the connection that owns a column.
      # A domain is used only when the current catalog exposes enough information
      # to identify its base type; otherwise the pair stays unverified.
      module DomainEvidence # :nodoc:
        module_function

        def resolve(connection, column, reported_type)
          descriptor = descriptor_from_column(column)
          descriptor ||= descriptor_from_connection(connection, reported_type, column)
          descriptor ||= postgresql_domain(connection, reported_type)
          normalize(descriptor)
        rescue StandardError
          nil
        end

        def descriptor_from_column(column)
          return nil unless column

          if column.respond_to?(:domain) && column.domain
            return normalize(column.domain)
          end

          if column.respond_to?(:domain_base_sql_type) && column.domain_base_sql_type
            constraints = column.respond_to?(:domain_constraints) ? column.domain_constraints : nil
            return { base_type: column.domain_base_sql_type, constraints: constraints }
          end

          if column.respond_to?(:base_sql_type) && column.base_sql_type
            { base_type: column.base_sql_type }
          else
            nil
          end
        end

        def descriptor_from_connection(connection, type_name, column)
          return nil unless connection.respond_to?(:domain_definition)

          descriptor = connection.domain_definition(type_name, column)
          normalize(descriptor) if descriptor
        end

        def normalize(descriptor)
          return nil if descriptor.nil?
          return { base_type: descriptor.to_s, constraints: [] } if descriptor.is_a?(String)

          base_type =
            if descriptor.respond_to?(:[])
              descriptor[:base_type] || descriptor["base_type"] ||
                descriptor[:base_sql_type] || descriptor["base_sql_type"] ||
                descriptor[:base] || descriptor["base"]
            elsif descriptor.respond_to?(:base_type)
              descriptor.base_type
            end
          return nil if base_type.nil?

          constraints =
            if descriptor.respond_to?(:[])
              descriptor[:constraints] || descriptor["constraints"] ||
                descriptor[:check_constraints] || descriptor["check_constraints"] || []
            elsif descriptor.respond_to?(:constraints)
              descriptor.constraints || []
            else
              []
            end

          { base_type: base_type.to_s, constraints: Array(constraints) }
        end

        def postgresql_domain?(connection)
          connection.respond_to?(:adapter_name) &&
            ["PostgreSQL", "PostGIS"].include?(connection.adapter_name)
        end

        def postgresql_domain(connection, type_name)
          return nil unless postgresql_domain?(connection)

          canonical = TypeComparison.canonical_type(type_name)
          return nil if TypeComparison.confirmable_type?(canonical)

          name = type_name.to_s.sub(/^.*\./, "").delete('"')
          row = connection.select_all(<<~SQL).first
            SELECT t.typname, format_type(base.oid, NULL) AS base_type
            FROM pg_type t
            LEFT JOIN pg_type base ON base.oid = t.typbasetype
            WHERE t.typtype = 'd'
              AND t.typname = #{connection.quote(name)}
          SQL
          return nil unless row && row["base_type"]

          constraints = connection.select_values(<<~SQL)
            SELECT pg_get_constraintdef(c.oid, true)
            FROM pg_constraint c
            JOIN pg_type t ON t.oid = c.contypid
            WHERE c.contype = 'c'
              AND c.convalidated
              AND t.typname = #{connection.quote(name)}
          SQL

          { base_type: row["base_type"], constraints: constraints }
        rescue StandardError
          nil
        end
      end

      # Pairs columns in the order stored by the constraint and classifies each
      # pair independently. Column resolution and domain evidence are injectable
      # so tenant catalog doubles with different access styles can use the same
      # reading contract.
      class PairScanner # :nodoc:
        DEFAULT_COLUMN_RESOLVER = ->(connection, table_name, column_name) do
          next nil if connection.nil? || column_name.nil?

          connection.columns(table_name).find do |column|
            column.name.to_s == column_name.to_s
          end
        end

        def initialize(column_resolver: nil, domain_resolver: nil)
          @column_resolver = column_resolver || DEFAULT_COLUMN_RESOLVER
          @domain_resolver = domain_resolver ||
            ->(connection, column, type_name) { DomainEvidence.resolve(connection, column, type_name) }
        end

        def inspect(constraint:, source_table:, source_connection:, target_connection: nil)
          target_connection ||= source_connection
          source_references = ordered_references(constraint, :column)
          target_references = ordered_references(constraint, :primary_key)
          position_count = [source_references.size, target_references.size].max

          Array.new(position_count) do |position|
            build_pair(
              constraint: constraint,
              position: position,
              source_table: source_table.to_s,
              target_table: constraint.to_table.to_s,
              source_reference: source_references[position],
              target_reference: target_references[position],
              source_connection: source_connection,
              target_connection: target_connection
            )
          end
        end

        private

        attr_reader :column_resolver, :domain_resolver

        def ordered_references(constraint, accessor)
          value = constraint.public_send(accessor)
          return [] if value.nil?

          Array(value)
        end

        def build_pair(
          constraint:, position:, source_table:, target_table:,
          source_reference:, target_reference:, source_connection:, target_connection:
        )
          source_name = reference_name(source_reference)
          target_name = reference_name(target_reference)
          provenance = {
            constraint: constraint,
            position: position,
            source_table: source_table,
            target_table: target_table,
            source_name: source_name,
            target_name: target_name,
            source_connection: source_connection,
            target_connection: target_connection
          }

          if source_name.nil? || target_name.nil?
            return PairReading.new(
              **provenance,
              source_column: nil,
              target_column: nil,
              source_type: nil,
              target_type: nil,
              source_effective_type: nil,
              target_effective_type: nil,
              status: :incomplete,
              reason: :constraint_columns_incomplete
            )
          end

          source_column = column_from_reference(source_reference) ||
            resolve_column(source_connection, source_table, source_name)
          target_column = column_from_reference(target_reference) ||
            resolve_column(target_connection, target_table, target_name)

          if source_column.nil? || target_column.nil?
            return PairReading.new(
              **provenance,
              source_column: source_column,
              target_column: target_column,
              source_type: source_column&.sql_type,
              target_type: target_column&.sql_type,
              source_effective_type: nil,
              target_effective_type: nil,
              status: :unverified,
              reason: :column_definition_unavailable
            )
          end

          source_type = source_column.sql_type
          target_type = target_column.sql_type

          if source_type == target_type
            return PairReading.new(
              **provenance,
              source_column: source_column,
              target_column: target_column,
              source_type: source_type,
              target_type: target_type,
              source_effective_type: TypeComparison.canonical_type(source_type),
              target_effective_type: TypeComparison.canonical_type(target_type),
              status: :matching,
              reason: :same_reported_type
            )
          end

          source_key = comparable_key(source_connection, source_column, source_type)
          target_key = comparable_key(target_connection, target_column, target_type)

          if source_key.nil? || target_key.nil?
            PairReading.new(
              **provenance,
              source_column: source_column,
              target_column: target_column,
              source_type: source_type,
              target_type: target_type,
              source_effective_type: source_key,
              target_effective_type: target_key,
              status: :unverified,
              reason: :domain_evidence_missing
            )
          elsif TypeComparison.canonical_type(source_key) == TypeComparison.canonical_type(target_key)
            PairReading.new(
              **provenance,
              source_column: source_column,
              target_column: target_column,
              source_type: source_type,
              target_type: target_type,
              source_effective_type: TypeComparison.canonical_type(source_key),
              target_effective_type: TypeComparison.canonical_type(target_key),
              status: :matching,
              reason: :equivalent_type
            )
          else
            PairReading.new(
              **provenance,
              source_column: source_column,
              target_column: target_column,
              source_type: source_type,
              target_type: target_type,
              source_effective_type: TypeComparison.canonical_type(source_key),
              target_effective_type: TypeComparison.canonical_type(target_key),
              status: :mismatching,
              reason: :type_mismatch
            )
          end
        end

        def reference_name(reference)
          return nil if reference.nil?
          return reference.name.to_s if reference.respond_to?(:name) && !reference.is_a?(String) && !reference.is_a?(Symbol)

          reference.to_s
        end

        def column_from_reference(reference)
          return nil unless reference.respond_to?(:sql_type) && reference.respond_to?(:name)
          return nil if reference.is_a?(String) || reference.is_a?(Symbol)

          reference
        end

        def resolve_column(connection, table_name, column_name)
          column_resolver.call(connection, table_name, column_name)
        rescue StandardError
          nil
        end

        def comparable_key(connection, column, reported_type)
          domain = domain_resolver.call(connection, column, reported_type)
          return TypeComparison.canonical_type(domain[:base_type]) if domain && domain[:base_type]

          canonical = TypeComparison.canonical_type(reported_type)
          TypeComparison.confirmable_type?(canonical) ? canonical : nil
        end
      end
    end
  end
end
