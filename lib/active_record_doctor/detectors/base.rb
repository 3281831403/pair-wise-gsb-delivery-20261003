# frozen_string_literal: true

require "active_record_doctor/check_constraint_proof"

module ActiveRecordDoctor
  module Detectors
    # Base class for all active_record_doctor detectors.
    class Base
      BASE_CONFIG = {
        enabled: {
          description: "set to false to disable the detector altogether"
        }
      }.freeze

      class << self
        attr_reader :description

        def run(*args, **kwargs, &block)
          new(*args, **kwargs, &block).run
        end

        def underscored_name
          name.demodulize.underscore.to_sym
        end

        def config
          @config.merge(BASE_CONFIG)
        end

        def locals_and_globals
          locals = []
          globals = []

          config.each do |key, metadata|
            locals << key
            globals << key if metadata[:global]
          end

          [locals, globals]
        end
      end

      def initialize(config:, logger:, io:)
        @problems = []
        @config = config
        @logger = logger
        @io = io
      end

      def run
        log(underscored_name) do
          @problems = []

          if config(:enabled)
            detect
          else
            log("disabled; skipping")
          end

          @problems.each do |problem|
            @io.puts(message(**problem))
          end

          success = @problems.empty?
          if success
            log("No problems found")
          else
            log("Found #{@problems.count} problem(s)")
          end
          @problems = nil
          success
        end
      end

      private

      def config(key)
        local = @config.detectors.fetch(underscored_name).fetch(key)
        return local if !self.class.config.fetch(key)[:global]

        global = @config.globals[key]
        return local if global.nil?

        # Right now, all globals are arrays so we can merge them here. Once
        # we add non-array globals we'll need to support per-global merging.
        Array.new(local).concat(global)
      end

      def detect
        raise("#detect should be implemented by a subclass")
      end

      def message(**_attrs)
        raise("#message should be implemented by a subclass")
      end

      def log(message, &block)
        @logger.log(message, &block)
      end

      def problem!(**attrs)
        log("Problem found") do
          attrs.each do |key, value|
            log("#{key}: #{value.inspect}")
          end
        end
        @problems << attrs
      end

      def warning(message)
        warn("active_record_doctor warning: #{message}")
      end

      def connection
        @connection ||= ActiveRecord::Base.connection
      end

      def indexes(table_name)
        connection.indexes(table_name)
      end

      def primary_key(table_name)
        primary_key_name = connection.primary_key(table_name)
        return nil if primary_key_name.nil?

        column(table_name, primary_key_name)
      end

      def column(table_name, column_name)
        connection.columns(table_name).find { |column| column.name == column_name }
      end

      # Kept for backwards compatibility with detectors that only need a
      # boolean answer. Only a validated, provably NULL-rejecting constraint
      # counts as protection.
      def not_null_check_constraint_exists?(table, column)
        check_constraint_protection(table, column) == :proven
      end

      # Describes the protection a CHECK constraint offers against NULL values
      # in a column:
      #
      #   :proven       - a validated constraint can be statically proven to
      #                   reject NULL (including AND/OR/NOT combinations).
      #   :unvalidated  - a constraint mentioning the column exists but the
      #                   catalog has no evidence it was validated.
      #   :unproven     - validated constraints mention the column but none
      #                   can be proven to reject NULL (e.g. an OR branch
      #                   still permits it).
      #   :absent       - no CHECK constraint mentions the column, or none
      #                   can be inspected.
      def check_constraint_protection(table, column)
        constraints = check_constraints(table)

        if constraints.nil?
          # The catalog cannot be inspected on this Rails/database
          # combination. Retain the historical single-expression reading so
          # behavior does not regress, and explain why richer detection is
          # unavailable.
          warning(
            "CHECK constraints on #{table} cannot be inspected on this " \
            "Active Record/database combination; falling back to matching " \
            "`#{column.name} IS NOT NULL` expressions only"
          )
          return legacy_not_null_check_constraint?(table, column) ? :proven : :absent
        end

        matching = constraints.select do |constraint|
          expression_mentions_column?(constraint.expression, column.name)
        end
        return :absent if matching.empty?

        validated = matching.select(&:validated?)
        # If any matching constraint is not validated then there is no
        # catalog-wide evidence that NULL is rejected, even when other
        # constraints happen to be validated.
        return :unvalidated if validated.length != matching.length

        if validated.any? { |constraint| proven_not_null?(constraint.expression, column.name) }
          :proven
        else
          :unproven
        end
      end

      # Returns CheckConstraint-like objects, or nil when the current
      # Active Record/database combination exposes no usable CHECK catalog.
      def check_constraints(table_name)
        if connection.supports_check_constraints?
          connection.check_constraints(table_name).map do |constraint|
            CheckConstraint.new(constraint.expression, constraint.validated?)
          end
        elsif Utils.postgresql?(connection)
          rows =
            connection.select_all(<<-SQL).to_a
              SELECT pg_get_constraintdef(oid, true) AS definition, convalidated
              FROM pg_constraint
              WHERE contype = 'c'
                AND conrelid = #{connection.quote(table_name)}::regclass
            SQL

          rows.map do |row|
            expression = row["definition"][/CHECK \((.+)\)/m, 1]
            CheckConstraint.new(expression, catalog_boolean(row["convalidated"]))
          end
        else
          # We don't support this Rails/database combination yet.
          nil
        end
      end

      CheckConstraint = Struct.new(:expression, :validated?)

      # Native catalog queries can return booleans either as real booleans or
      # as adapter-specific strings such as "t"/"f".
      def catalog_boolean(value)
        value == true || value == 1 || value.to_s.casecmp?("true") || value.to_s == "t"
      end

      # Legacy reading used before catalog-backed detection existed: only the
      # exact, single `column IS NOT NULL` expression was recognized. It stays
      # as the fallback on platforms where no richer catalog is available.
      def legacy_not_null_check_constraint?(table, column)
        legacy_check_expressions(table).any? do |expression|
          simple_not_null_expression?(expression, column.name)
        end
      end

      def simple_not_null_expression?(expression, column_name)
        escaped = Regexp.escape(column_name)
        patterns = [
          /\A#{escaped} IS NOT NULL\z/i,
          /\A"#{escaped}" IS NOT NULL\z/i,
          /\A`#{escaped}` IS NOT NULL\z/i,
          /\A\[#{escaped}\] IS NOT NULL\z/i
        ]
        patterns.any? { |pattern| expression =~ pattern }
      end

      def legacy_check_expressions(table)
        if connection.supports_check_constraints?
          connection.check_constraints(table).select(&:validated?).map(&:expression)
        elsif Utils.postgresql?(connection)
          definitions =
            connection.select_values(<<-SQL)
              SELECT pg_get_constraintdef(oid, true)
              FROM pg_constraint
              WHERE contype = 'c'
                AND convalidated
                AND conrelid = #{connection.quote(table)}::regclass
            SQL

          definitions.map { |definition| definition[/CHECK \((.+)\)/m, 1] }
        else
          []
        end
      end

      # Keep the historical single-expression fast path: the common, exact
      # `column IS NOT NULL` form is matched cheaply first. Anything more
      # complex goes through the static proof instead of being evaluated.
      def proven_not_null?(expression, column_name)
        simple_not_null_expression?(expression, column_name) ||
          CheckConstraintProof.provably_rejects_null?(expression, column_name)
      end

      def expression_mentions_column?(expression, column_name)
        CheckConstraintProof.mentions_column?(expression, column_name)
      end

      def models
        ActiveRecord::Base.descendants.sort_by(&:name)
      end

      def underscored_name
        self.class.underscored_name
      end

      def each_model(except: [], abstract: nil, existing_tables_only: false)
        log("Iterating over Active Record models") do
          models.each do |model|
            case
            when model.name.start_with?("HABTM_")
              log("#{model.name} - has-belongs-to-many model; skipping")
            when ignored?(model.name, except)
              log("#{model.name} - ignored via the configuration; skipping")
            when abstract && !model.abstract_class?
              log("#{model.name} - non-abstract model; skipping")
            when abstract == false && model.abstract_class?
              log("#{model.name} - abstract model; skipping")
            when existing_tables_only && (model.table_name.nil? || !model.table_exists?)
              log("#{model.name} - backed by a non-existent table #{model.table_name}; skipping")
            else
              log(model.name) do
                yield(model)
              end
            end
          end
        end
      end

      def each_index(table_name, except: [], multicolumn_only: false)
        indexes = connection.indexes(table_name)

        message =
          if multicolumn_only
            "Iterating over multi-column indexes on #{table_name}"
          else
            "Iterating over indexes on #{table_name}"
          end

        log(message) do
          indexes.each do |index|
            case
            when ignored?(index.name, except)
              log("#{index.name} - ignored via the configuration; skipping")
            when multicolumn_only && !index.columns.is_a?(Array)
              log("#{index.name} - single-column index; skipping")
            else
              log("Index #{index.name} on #{table_name}") do
                yield(index, indexes)
              end
            end
          end
        end
      end

      def each_attribute(model, except: [], type: nil)
        log("Iterating over attributes of #{model.name}") do
          connection.columns(model.table_name).each do |column|
            case
            when ignored?("#{model.name}.#{column.name}", except)
              log("#{model.name}.#{column.name} - ignored via the configuration; skipping")
            when type && !Array(type).include?(column.type)
              log("#{model.name}.#{column.name} - ignored due to the #{column.type} type; skipping")
            else
              log("#{model.name}.#{column.name}") do
                yield(column)
              end
            end
          end
        end
      end

      def each_column(table_name, only: nil, except: [])
        log("Iterating over columns of #{table_name}") do
          connection.columns(table_name).each do |column|
            case
            when ignored?("#{table_name}.#{column.name}", except)
              log("#{column.name} - ignored via the configuration; skipping")
            when only.nil? || only.include?(column.name)
              log(column.name.to_s) do
                yield(column)
              end
            end
          end
        end
      end

      def looks_like_foreign_key?(column)
        type = column.type.to_s

        column.name.end_with?("_id") &&
          (type == "integer" || type.include?("uuid"))
      end

      def each_foreign_key(table_name)
        log("Iterating over foreign keys on #{table_name}") do
          connection.foreign_keys(table_name).each do |foreign_key|
            log("#{foreign_key.name} - #{foreign_key.from_table}(#{foreign_key.options[:column]}) to #{foreign_key.to_table}(#{foreign_key.options[:primary_key]})") do # rubocop:disable Layout/LineLength
              yield(foreign_key)
            end
          end
        end
      end

      def each_table(except: [])
        log("Iterating over tables") do
          connection.tables.each do |table|
            case
            when ignored?(table, except)
              log("#{table} - ignored via the configuration; skipping")
            else
              log(table) do
                yield(table)
              end
            end
          end
        end
      end

      def each_data_source(except: [])
        log("Iterating over data sources") do
          connection.data_sources.each do |data_source|
            if ignored?(data_source, except)
              log("#{data_source} - ignored via the configuration; skipping")
            else
              log(data_source) do
                yield(data_source)
              end
            end
          end
        end
      end

      def each_association(model, except: [], type: [:has_many, :has_one, :belongs_to], has_scope: nil, through: nil)
        type = Array(type)

        log("Iterating over associations on #{model.name}") do
          associations = type.map do |type1|
            # Skip inherited associations from STI to prevent them
            # from being reported multiple times on subclasses.
            model.reflect_on_all_associations(type1) - model.superclass.reflect_on_all_associations(type1)
          end.flatten

          associations.each do |association|
            case
            when ignored?("#{model.name}.#{association.name}", except)
              log("#{model.name}.#{association.name} - ignored via the configuration; skipping")
            when through && !association.is_a?(ActiveRecord::Reflection::ThroughReflection)
              log("#{model.name}.#{association.name} - is not a through association; skipping")
            when through == false && association.is_a?(ActiveRecord::Reflection::ThroughReflection)
              log("#{model.name}.#{association.name} - is a through association; skipping")
            when has_scope && association.scope.nil?
              log("#{model.name}.#{association.name} - doesn't have a scope; skipping")
            when has_scope == false && association.scope
              log("#{model.name}.#{association.name} - has a scope; skipping")
            else
              log("#{association.macro} :#{association.name}") do
                yield(association)
              end
            end
          end
        end
      end

      def ignored?(name, patterns)
        patterns.any? { |pattern| pattern === name || name == pattern.to_s } # rubocop:disable Style/CaseEquality
      end
    end
  end
end
