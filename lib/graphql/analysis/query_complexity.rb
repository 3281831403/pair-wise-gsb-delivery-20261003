# frozen_string_literal: true
#--
# typed: true
module GraphQL
  module Analysis
    # Calculate the complexity of a query, using [Field#complexity](rdoc-ref:GraphQL::Schema::Field#complexity) values.
    #
    # By default, {#result} is the query's total complexity as a number.
    # Pass `report: true` to also collect a per-type breakdown of the
    # calculation; in that case {#result} is a {QueryComplexity::Report}
    # which compares like its {Report#total_complexity}:
    #
    #   class ComplexityReport < GraphQL::Analysis::QueryComplexity
    #     def initialize(query)
    #       super(query, report: true)
    #     end
    #   end
    #
    #   report = GraphQL::Analysis.analyze_query(query, [ComplexityReport]).first
    #   report.total_complexity # => 12
    #   report.queries[query].types # => { QueryType => TypeReport, ... }
    #
    class QueryComplexity < Analyzer
      # State for the query complexity calculation:
      # - `complexities_on_type` holds complexity scores for each type
      #
      # **Parameters**
      #
      # - `query` (`GraphQL::Query`)
      # - `report` (`Boolean`) — When true, {#result} returns a {QueryComplexity::Report} breaking the total down by possible type and response key
      def initialize(query, report: false)
        super(query)
        @report_enabled = report
        @report = nil
        @skip_introspection_fields = !query.schema.max_complexity_count_introspection_fields
        @complexities_on_type_by_query = {}
        @intersect_cache = Hash.new { |h, k| h[k] = {}.compare_by_identity }.compare_by_identity
        @possible_types_cache = {}.compare_by_identity
      end

      # Override this method to use the complexity result
      #
      # **Returns**
      #
      # - `Integer, QueryComplexity::Report` — The query's complexity, or a breakdown of it when initialized with `report: true`
      def result
        complexity = case subject.schema.complexity_cost_calculation_mode_for(subject.context)
        when :future
          max_possible_complexity
        when :legacy
          max_possible_complexity(mode: :legacy)
        when :compare
          future_complexity = max_possible_complexity
          legacy_complexity = max_possible_complexity(mode: :legacy)
          if future_complexity != legacy_complexity
            subject.schema.legacy_complexity_cost_calculation_mismatch(subject, future_complexity, legacy_complexity)
          else
            future_complexity
          end
        when nil
          subject.logger.warn <<~MESSAGE
            GraphQL-Ruby's complexity cost system is getting some "breaking fixes" in a future version. See the migration notes at https://graphql-ruby.org/api-doc/#{GraphQL::VERSION}/GraphQL/Schema.html#complexity_cost_calculation_mode_for-class_method

            To opt into the future behavior, configure your schema (#{subject.schema.name ? subject.schema.name : subject.schema.ancestors}) with:

              complexity_cost_calculation_mode(:future) # or `:legacy`, `:compare`

          MESSAGE
          max_possible_complexity(mode: :legacy)
        else
          raise ArgumentError, "Expected `:future`, `:legacy`, `:compare`, or `nil` from `#{query.schema}.complexity_cost_calculation_mode_for` but got: #{query.schema.complexity_cost_calculation_mode.inspect}"
        end

        @report_enabled ? @report : complexity
      end

      # ScopedTypeComplexity models a tree of GraphQL types mapped to inner selections, ie:
      # Hash<GraphQL::BaseType, Hash<String, ScopedTypeComplexity>>
      class ScopedTypeComplexity < Hash
        # A proc for defaulting empty namespace requests as a new scope hash.
        DEFAULT_PROC = ->(h, k) { h[k] = {} }

        attr_reader :field_definition, :response_path, :query

        # **Parameters**
        #
        # - `parent_type` (`Class`) — The owner of `field_definition`
        # - `field_definition` (`GraphQL::Field, GraphQL::Schema::Field`) — Used for getting the `.complexity` configuration
        # - `query` (`GraphQL::Query`) — Used for `query.possible_types`
        # - `response_path` (`Array<String>`) — The path to the response key for the field
        #
        # **Returns**
        #
        # - `Hash<GraphQL::BaseType, Hash<String, ScopedTypeComplexity>>`
        #
        # :call-seq:
        #   initialize(Class parent_type, GraphQL::Field | GraphQL::Schema::Field field_definition, GraphQL::Query query, Array[String] response_path) -> Hash[GraphQL::BaseType, Hash[String, ScopedTypeComplexity]]
        def initialize(parent_type, field_definition, query, response_path)
          super(&DEFAULT_PROC)
          @parent_type = parent_type
          @field_definition = field_definition
          @query = query
          @response_path = response_path
          @nodes = []
        end

        # **Returns**
        #
        # - `Array<GraphQL::Language::Nodes::Field>`
        attr_reader :nodes

        def own_complexity(child_complexity)
          @field_definition.calculate_complexity(query: @query, nodes: @nodes, child_complexity: child_complexity)
        end

        def composite?
          !empty?
        end
      end

      # A detailed breakdown of a complexity calculation, returned by
      # {QueryComplexity#result} when the analyzer is initialized with `report: true`.
      #
      # The report mirrors the calculation itself: selections are merged by
      # response key on each possible concrete type (repeated selections of the
      # same response key are counted once, while different aliases are listed
      # separately), and mutually-exclusive types contribute their maximum,
      # never their sum.
      class Report
        include Comparable

        # **Returns**
        #
        # - `Integer` — The query's total complexity; the same number that would be returned without a report
        attr_reader :total_complexity

        # **Returns**
        #
        # - `Hash<GraphQL::Query, QueryComplexity::ScopeReport>` — The root scope of each analyzed query
        attr_reader :queries

        def initialize(total_complexity, queries)
          @total_complexity = total_complexity
          @queries = queries
        end

        # Compares by {total_complexity}, so limits keep working with a report:
        #
        #   report > query.max_complexity # => true or false
        def <=>(other)
          other = other.total_complexity if other.is_a?(Report)
          total_complexity <=> other
        end

        def to_i
          @total_complexity
        end

        def inspect
          "#<GraphQL::Analysis::QueryComplexity::Report total_complexity=#{total_complexity}>"
        end
      end

      # The breakdown of one merged scope: the concrete types which may
      # apply at this point in the query, and the cost of each one.
      class ScopeReport
        # **Returns**
        #
        # - `Hash<GraphQL::BaseType, QueryComplexity::TypeReport>` — The cost of each possible concrete type at this scope
        attr_reader :types

        # **Returns**
        #
        # - `Integer` — The maximum complexity among {#types} (mutually-exclusive types are never added together)
        attr_reader :max_complexity

        def initialize
          @types = {}.compare_by_identity
          @max_complexity = 0
        end

        # @api private
        def add_type(type, type_report, complexity)
          type_report.total_complexity = complexity
          @types[type] = type_report
          if complexity > @max_complexity
            @max_complexity = complexity
          end
        end
      end

      # The breakdown of one concrete type within a {ScopeReport}: the
      # response keys which may execute on this type, billed as merged.
      class TypeReport
        # **Returns**
        #
        # - `GraphQL::BaseType` — The concrete type these selections apply to
        attr_reader :type

        # **Returns**
        #
        # - `Hash<String, QueryComplexity::FieldReport>` — Merged selections by response key
        attr_reader :fields

        # **Returns**
        #
        # - `Integer` — The total billed cost of {#fields} on this type
        attr_reader :total_complexity

        def initialize(type)
          @type = type
          @fields = {}
          @total_complexity = 0
        end

        # @api private
        attr_writer :total_complexity

        # @api private
        def add_field(response_key, field_report)
          @fields[response_key] = field_report
        end

        # @api private
        # Identical selections may be shared among several possible types;
        # give each one its own report of the same contents.
        def for_type(type)
          if type == @type
            self
          else
            copy = self.class.new(type)
            copy.instance_variable_set(:@fields, @fields.dup)
            copy
          end
        end
      end

      # The billed cost of one merged response key within a {TypeReport}.
      class FieldReport
        # **Returns**
        #
        # - `String` — The response key (the alias, if one is used)
        attr_reader :response_key

        # **Returns**
        #
        # - `GraphQL::Schema::Field` — The definition whose complexity was billed
        attr_reader :field_definition

        # **Returns**
        #
        # - `Integer` — The billed cost of this field, including its children
        attr_reader :complexity

        # **Returns**
        #
        # - `Integer, nil` — The cost of this field's merged child selections
        attr_reader :child_complexity

        # **Returns**
        #
        # - `QueryComplexity::ScopeReport, nil` — The per-type breakdown of child selections, for composite fields
        attr_reader :children

        def initialize(response_key, field_definition, complexity, child_complexity, children)
          @response_key = response_key
          @field_definition = field_definition
          @complexity = complexity
          @child_complexity = child_complexity
          @children = children
        end
      end

      def on_enter_field(node, parent, visitor)
        # We don't want to visit fragment definitions,
        # we'll visit them when we hit the spreads instead
        return if visitor.visiting_fragment_definition?
        return if visitor.skipping?
        return if @skip_introspection_fields && visitor.field_definition.introspection?
        parent_type = visitor.parent_type_definition
        field_key = node.alias || node.name

        # Find or create a complexity scope stack for this query.
        scopes_stack = @complexities_on_type_by_query[visitor.query] ||= [ScopedTypeComplexity.new(nil, nil, query, visitor.response_path)]

        # Find or create the complexity costing node for this field.
        scope = scopes_stack.last[parent_type][field_key] ||= ScopedTypeComplexity.new(parent_type, visitor.field_definition, visitor.query, visitor.response_path)
        scope.nodes.push(node)
        scopes_stack.push(scope)
      end

      def on_leave_field(node, parent, visitor)
        # We don't want to visit fragment definitions,
        # we'll visit them when we hit the spreads instead
        return if visitor.visiting_fragment_definition?
        return if visitor.skipping?
        return if @skip_introspection_fields && visitor.field_definition.introspection?
        scopes_stack = @complexities_on_type_by_query[visitor.query]
        scopes_stack.pop
      end

      private

      # **Returns**
      #
      # - `Integer`
      #
      # :call-seq:
      #   max_possible_complexity(mode:) -> Integer
      def max_possible_complexity(mode: :future)
        report_queries = @report_enabled ? {}.compare_by_identity : nil
        total = @complexities_on_type_by_query.reduce(0) do |t, (query, scopes_stack)|
          scope_report = report_queries && (report_queries[query] = ScopeReport.new)
          t + merged_max_complexity_for_scopes(query, [scopes_stack.first], mode, scope_report)
        end
        @report = Report.new(total, report_queries) if report_queries
        total
      end

      # **Parameters**
      #
      # - `query` (`GraphQL::Query`) — Used for `query.possible_types`
      # - `scopes` (`Array<ScopedTypeComplexity>`) — Array of scoped type complexities
      # - `mode` (`:future, :legacy`)
      # - `scope_report` (`QueryComplexity::ScopeReport, nil`) — When given, it's populated with a per-type breakdown of this scope
      #
      # **Returns**
      #
      # - `Integer`
      #
      # :call-seq:
      #   merged_max_complexity_for_scopes(GraphQL::Query query, Array[ScopedTypeComplexity] scopes, :future | :legacy mode) -> Integer
      def merged_max_complexity_for_scopes(query, scopes, mode, scope_report = nil)
        # Aggregate a set of all possible scope types encountered (scope keys).
        # Use a hash, but ignore the values; it's just a fast way to work with the keys.
        possible_scope_types = scopes.each_with_object({}) do |scope, memo|
          memo.merge!(scope)
        end

        # Expand abstract scope types into their concrete implementations;
        # overlapping abstracts coalesce through their intersecting types.
        possible_scope_types.keys.each do |possible_scope_type|
          next unless possible_scope_type.kind.abstract?

          query.types.possible_types(possible_scope_type).each do |impl_type|
            possible_scope_types[impl_type] ||= true
          end
          possible_scope_types.delete(possible_scope_type)
        end

        complexities_by_selections = {}

        # Aggregate the lexical selections that may apply to each possible type,
        # and then return the maximum cost among possible typed selections.
        possible_scope_types.each_key.reduce(0) do |max, possible_scope_type|
          # Collect inner selections from all scopes that intersect with this possible type.
          all_inner_selections = scopes.each_with_object([]) do |scope, memo|
            scope.each do |scope_type, inner_selections|
              memo << inner_selections if types_intersect?(query, scope_type, possible_scope_type)
            end
          end

          # Find the maximum complexity for the scope type among possible lexical branches.
          selections_key = all_inner_selections.map(&:object_id)
          cached = complexities_by_selections[selections_key]
          if cached
            complexity, type_report = cached
            type_report &&= type_report.for_type(possible_scope_type)
          else
            type_report = scope_report && TypeReport.new(possible_scope_type)
            complexity = case mode
            when :legacy
              legacy_merged_max_complexity(query, all_inner_selections, type_report)
            when :future
              merged_max_complexity(query, all_inner_selections, type_report)
            else
              raise ArgumentError, "Expected :legacy or :future, not: #{mode.inspect}"
            end
            complexities_by_selections[selections_key] = [complexity, type_report]
          end
          scope_report.add_type(possible_scope_type, type_report, complexity) if scope_report
          complexity > max ? complexity : max
        end
      end

      def types_intersect?(query, a, b)
        return true if a == b

        if a.object_id < b.object_id
          first_cache = @intersect_cache[a]
          second_key = b
        else
          first_cache = @intersect_cache[b]
          second_key = a
        end

        if first_cache.key?(second_key)
          first_cache[second_key]
        else
          a_types = @possible_types_cache[a] ||= query.types.possible_types(a).to_set
          b_types = @possible_types_cache[b] ||= query.types.possible_types(b).to_set
          first_cache[second_key] = a_types.intersect?(b_types)
        end
      end

      # A hook which is called whenever a field's max complexity is calculated.
      # Override this method to capture individual field complexity details.
      #
      # **Parameters**
      #
      # - `scoped_type_complexity` (`ScopedTypeComplexity`)
      # - `max_complexity` (`Numeric`) — Field's maximum complexity including child complexity
      # - `child_complexity` (`Numeric, nil`) — Field's child complexity
      #
      # :call-seq:
      #   field_complexity(ScopedTypeComplexity scoped_type_complexity, Numeric max_complexity:, Numeric | nil child_complexity:)
      def field_complexity(scoped_type_complexity, max_complexity:, child_complexity: nil)
      end

      # **Parameters**
      #
      # - `inner_selections` (`Array<Hash<String, ScopedTypeComplexity>>`) — Field selections for a scope
      # - `type_report` (`QueryComplexity::TypeReport, nil`) — When given, it's populated with the billed cost of each merged response key
      #
      # **Returns**
      #
      # - `Integer` — Total complexity value for all these selections in the parent scope
      #
      # :call-seq:
      #   merged_max_complexity(query, Array[Hash[String, ScopedTypeComplexity]] inner_selections) -> Integer
      def merged_max_complexity(query, inner_selections, type_report = nil)
        child_scopes_by_key = {}
        inner_selections.each do |inner_selection|
          inner_selection.each do |k, v|
            scopes = child_scopes_by_key[k] ||= []
            scopes << v
          end
        end
        # Add up the total cost for each unique field name's coalesced selections
        total = 0
        child_scopes_by_key.each do |field_key, child_scopes|
          # Compute maximum possible cost of child selections;
          # composites merge their maximums, while leaf scopes are always zero.
          # FieldsWillMerge validation assures all scopes are uniformly composite or leaf.
          child_scope_report = nil
          maximum_children_cost = if child_scopes.any?(&:composite?)
            child_scope_report = type_report && ScopeReport.new
            merged_max_complexity_for_scopes(query, child_scopes, :future, child_scope_report)
          else
            0
          end

          # Identify the maximum cost and scope among possibilities
          maximum_cost = 0 #: Integer
          maximum_scope = child_scopes.reduce(child_scopes.last) do |max_scope, possible_scope|
            scope_cost = possible_scope.own_complexity(maximum_children_cost)
            if scope_cost > maximum_cost
              maximum_cost = scope_cost
              possible_scope
            else
              max_scope
            end
          end

          field_complexity(
            maximum_scope,
            max_complexity: maximum_cost,
            child_complexity: maximum_children_cost,
          )

          if type_report
            type_report.add_field(field_key, FieldReport.new(field_key, maximum_scope.field_definition, maximum_cost, maximum_children_cost, child_scope_report))
          end

          total += maximum_cost
        end

        total
      end

      def legacy_merged_max_complexity(query, inner_selections, type_report = nil)
        # Aggregate a set of all unique field selection keys across all scopes.
        # Use a hash, but ignore the values; it's just a fast way to work with the keys.
        unique_field_keys = inner_selections.each_with_object({}) do |inner_selection, memo|
          memo.merge!(inner_selection)
        end

        # Add up the total cost for each unique field name's coalesced selections
        unique_field_keys.each_key.reduce(0) do |total, field_key|
          composite_scopes = nil #: Array[untyped]?
          field_cost = 0 #: Integer
          field_scope = nil
          child_complexity = nil
          child_scope_report = nil

          # Collect composite selection scopes for further aggregation,
          # leaf selections report their costs directly.
          inner_selections.each do |inner_selection|
            child_scope = inner_selection[field_key]
            next unless child_scope

            # Empty child scopes are leaf nodes with zero child complexity.
            if child_scope.empty?
              field_cost = child_scope.own_complexity(0)
              field_scope = child_scope
              field_complexity(child_scope, max_complexity: field_cost, child_complexity: nil)
            else
              composite_scopes ||= []
              composite_scopes << child_scope
            end
          end

          if composite_scopes
            child_scope_report = type_report && ScopeReport.new
            child_complexity = merged_max_complexity_for_scopes(query, composite_scopes, :legacy, child_scope_report)

            # This is the last composite scope visited; assume it's representative (for backwards compatibility).
            # Note: it would be more correct to score each composite scope and use the maximum possibility.
            field_cost = composite_scopes.last.own_complexity(child_complexity)
            field_scope = composite_scopes.last
            field_complexity(composite_scopes.last, max_complexity: field_cost, child_complexity: child_complexity)
          end

          if type_report && field_cost > 0
            type_report.add_field(field_key, FieldReport.new(field_key, field_scope.field_definition, field_cost, child_complexity, child_scope_report))
          end

          # Like `merged_max_complexity`, a field never reduces the cost of its siblings.
          field_cost > 0 ? total + field_cost : total
        end
      end
    end
  end
end
