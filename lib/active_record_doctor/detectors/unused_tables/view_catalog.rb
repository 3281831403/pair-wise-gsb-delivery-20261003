# frozen_string_literal: true

require "set"

module ActiveRecordDoctor
  module Detectors
    class UnusedTables < Base
      # A ViewCatalog describes view-to-view and view-to-table relationships
      # visible through a single database connection. All evidence is gathered
      # from the database catalog reachable via that connection (the "local
      # directory"), so an empty or partial catalog never proves that a
      # relation is absent elsewhere - it can only describe what was visible in
      # this scope.
      #
      # The catalog is used to explain why a table without a Rails model is
      # still retained: a verifiable chain of catalog views ending at the
      # table, uncertainty (unreadable definition, unresolvable reference,
      # ambiguous name), or no evidence at all. Only the last case may be
      # treated as a drop candidate by the caller.
      class ViewCatalog
        # A single relation mentioned in a view definition. An unqualified
        # name has schema == nil.
        Reference = Struct.new(:schema, :name, keyword_init: true) do
          def qualified?
            !schema.nil?
          end

          def label
            qualified? ? "#{schema}.#{name}" : name
          end
        end

        # Result of resolving a reference against the visible catalog.
        #   :resolved   - exactly one visible relation matches, stored in #relations
        #   :ambiguous  - several visible relations share the bare name
        #   :missing    - no visible relation matches the reference
        Resolution = Struct.new(:status, :relations, keyword_init: true)

        attr_reader :scope_name, :tables, :views, :edges, :definition_errors
        attr_reader :unresolvable_names

        def initialize(connection, scope_name:, logger:)
          @connection = connection
          @scope_name = scope_name
          @logger = logger

          # The raw lists preserve duplicate bare names (e.g. identically
          # named tables in attached schemas) while the sets support fast
          # membership checks.
          @table_list = connection.tables.map(&:to_s)
          @view_list = connection.views.map(&:to_s)
          @tables = Set.new(@table_list)
          @views = Set.new(@view_list)
          @definition_errors = {}
          @edges = {}
          # Maps a bare relation name referenced by a view to the list of
          # reasons why it could not be verified against the visible catalog.
          @unresolvable_names = Hash.new { |hash, key| hash[key] = [] }

          build
        end

        # Resolves a reference against the relations visible in this catalog.
        def resolve(reference)
          if reference.qualified?
            if @tables.include?(reference.label) || @views.include?(reference.label)
              return Resolution.new(status: :resolved, relations: [reference.label])
            end

            # Adapters expose relations on the search path without a schema
            # prefix. Accept the bare name only when it identifies exactly one
            # visible relation, otherwise the qualification cannot be checked.
            relations = relations_named(reference.name)
            return Resolution.new(status: :resolved, relations: relations) if relations.size == 1
            return Resolution.new(status: :ambiguous, relations: relations) if relations.size > 1

            Resolution.new(status: :missing, relations: [])
          else
            relations = relations_named(reference.name)
            return Resolution.new(status: :resolved, relations: relations) if relations.size == 1
            return Resolution.new(status: :ambiguous, relations: relations) if relations.size > 1

            Resolution.new(status: :missing, relations: [])
          end
        end

        # Records why a reference could not be verified so the detector can
        # report uncertainty even when the referenced relation is absent from
        # the visible tables.
        def record_unresolvable(view, reference, resolution)
          reason =
            case resolution.status
            when :missing
              "#{reference.label} is referenced by #{view} but not found in the visible catalog"
            when :ambiguous
              "#{reference.label} referenced by #{view} matches more than one relation in the visible catalog"
            else
              return
            end

          @unresolvable_names[reference.name] << reason
        end

        private

        def build
          @views.each do |view|
            definition = read_view_definition(view)
            next if definition.nil?

            references = extract_references(definition)
            @edges[view] = references

            references.each do |reference|
              resolution = resolve(reference)
              record_unresolvable(view, reference, resolution)
            end
          end
        end

        def read_view_definition(view)
          definition =
            if Utils.postgresql?(@connection)
              @connection.select_values(<<~SQL).first
                SELECT pg_get_viewdef(c.oid, true)
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind IN ('v', 'm')
                  AND c.relname = #{@connection.quote(view)}
                  AND n.nspname = ANY (current_schemas(false))
              SQL
            elsif Utils.mysql?(@connection)
              @connection.select_values(<<~SQL).first
                SELECT view_definition
                FROM information_schema.views
                WHERE table_schema = database()
                  AND table_name = #{@connection.quote(view)}
              SQL
            else
              rows = @connection.select_rows(<<~SQL)
                SELECT sql
                FROM sqlite_master
                WHERE type = 'view' AND name = #{@connection.quote(view)}
                UNION ALL
                SELECT sql
                FROM sqlite_temp_master
                WHERE type = 'view' AND name = #{@connection.quote(view)}
              SQL
              rows.map(&:first).compact.first
            end

          if definition.nil?
            @definition_errors[view] = "empty or inaccessible view definition"
            @logger.log("Could not read the definition of view #{view} in #{@scope_name}")
          end

          definition
        rescue StandardError => error
          @definition_errors[view] = "#{error.class}: #{error.message}"
          @logger.log("Could not read the definition of view #{view} in #{@scope_name}: #{error.message}")
          nil
        end

        def extract_references(definition)
          extract_relation_tokens(strip_sql_comments(definition)).map do |token|
            parts = token.split(".").map { |part| unquote_identifier(part) }
            Reference.new(
              schema: parts.size > 1 ? parts[-2] : nil,
              name: parts[-1]
            )
          end
        end

        # Removes line comments, block comments and string literals so that
        # table names appearing inside them cannot be mistaken for references.
        # Quoted identifiers are kept (with surrounding whitespace) and handled
        # during token extraction.
        def strip_sql_comments(sql)
          sql.gsub(/--[^\n]*/, " ")
             .gsub(%r{/\*.*?\*/}m, " ")
             .gsub(/'(?:[^']|'')*'/, " ")
        end

        def extract_relation_tokens(sql)
          identifier =
            /(?:[A-Za-z_][A-Za-z0-9_$]*|"(?:""|[^"])+"|\[[^\]]+\]|`(?:``|[^`])+`)/

          sql.scan(/\b(?:FROM|JOIN)\s+(#{identifier}(?:\s*\.\s*#{identifier})?)/i)
             .map { |(match)| match.gsub(/\s+/, "") }
             .uniq
        end

        def unquote_identifier(part)
          part.gsub(/\A["`\[]|["`\]]\z/, "")
              .gsub(/""/, '"')
              .gsub(/``/, "`")
        end

        def relations_named(name)
          (@table_list + @view_list).select do |relation|
            relation == name || relation.end_with?(".#{name}")
          end.to_a
        end
      end
    end
  end
end
