module RSpec
  module Core
    # Records why an example was selected or rejected while the normal
    # filtering decision is being made. The records are populated eagerly so
    # reading them later never re-runs a metadata predicate.
    #
    # @private
    class FilterDecision
      attr_reader :example, :reason, :category, :rule, :details

      def initialize(example, selected, reason, category, rule=nil, details={})
        @example  = example
        @selected = selected
        @reason   = reason
        @category = category
        @rule     = rule
        @details  = details
      end

      def selected?
        @selected
      end

      alias included? selected?

      def excluded?
        !selected?
      end

      def rule_key
        rule && rule.keys.first
      end

      def rule_value
        rule && rule.values.first
      end

      def file_scoped?
        category == :file_scoped
      end

      def to_h
        {
          :example   => example,
          :selected  => selected?,
          :reason    => reason,
          :category  => category,
          :rule      => rule,
          :details   => details
        }
      end
    end

    # The result of an explained filtering pass. It contains the same
    # examples as an ordinary pruning pass plus one decision for every
    # example that was considered.
    #
    # @private
    class FilterExplanation
      include Enumerable

      def initialize
        @decisions = []
        @decisions_by_example = {}
      end

      def record(decision)
        @decisions << decision
        @decisions_by_example[decision.example] = decision
      end

      def each(&block)
        return enum_for(:each) unless block
        @decisions.each(&block)
      end

      def decisions
        @decisions
      end

      def decisions_by_example
        @decisions_by_example
      end

      def [](example)
        @decisions_by_example[example]
      end

      def decision_for(example)
        self[example]
      end

      alias decision decision_for

      def selected
        @decisions.select { |decision| decision.selected? }.map { |decision| decision.example }
      end

      alias examples selected
      alias selected_examples selected

      def selected?(example)
        decision = decision_for(example)
        decision ? decision.selected? : false
      end

      def excluded?(example)
        decision = decision_for(example)
        decision ? decision.excluded? : false
      end

      def reason_for(example)
        decision = decision_for(example)
        decision && decision.reason
      end

      def reasons
        @decisions.map { |decision| decision.reason }
      end

      def reasons_by_example
        @decisions_by_example.inject({}) do |hash, (example, decision)|
          hash[example] = decision.reason
          hash
        end
      end

      def to_h
        reasons_by_example
      end

      def empty?
        @decisions.empty?
      end

      def size
        @decisions.size
      end

      alias length size
    end

    # An array of selected examples that also exposes the decision records
    # produced while selecting them.
    #
    # @private
    class FilterResult < Array
      attr_reader :explanation

      def initialize(examples, explanation)
        replace(examples)
        @explanation = explanation
      end

      def selected
        self
      end

      alias examples selected
      alias selected_examples selected

      def decisions
        explanation.decisions
      end

      def decisions_by_example
        explanation.decisions_by_example
      end

      def each_decision(&block)
        explanation.each(&block)
      end

      def decision_for(example)
        explanation.decision_for(example)
      end

      alias decision decision_for

      def reason_for(example)
        explanation.reason_for(example)
      end

      def reasons
        explanation.reasons
      end

      def reasons_by_example
        explanation.reasons_by_example
      end

      def selected?(example)
        explanation.selected?(example)
      end

      def excluded?(example)
        explanation.excluded?(example)
      end
    end

    # @private
    class FilterManager
      attr_reader :exclusions, :inclusions

      def initialize
        @exclusions, @inclusions = FilterRules.build
      end

      # @api private
      #
      # @param file_path [String]
      # @param line_numbers [Array]
      def add_location(file_path, line_numbers)
        # locations is a hash of expanded paths to arrays of line
        # numbers to match against. e.g.
        #   { "path/to/file.rb" => [37, 42] }
        add_path_to_arrays_filter(:locations, File.expand_path(file_path), line_numbers)
      end

      def add_ids(rerun_path, scoped_ids)
        # ids is a hash of relative paths to arrays of ids
        # to match against. e.g.
        #   { "./path/to/file.rb" => ["1:1", "2:4"] }
        rerun_path = Metadata.relative_path(File.expand_path rerun_path)
        add_path_to_arrays_filter(:ids, rerun_path, scoped_ids)
      end

      def empty?
        inclusions.empty? && exclusions.empty?
      end

      # Filters examples using the normal selection rules.
      #
      # When an explanation is requested, the selected examples are returned
      # in a FilterResult that also exposes the decisions made for every
      # example. No further filtering is performed by those readers.
      #
      # @param examples [Array]
      # @param explanation [Boolean, Hash, FilterExplanation] optional request
      #   for an explanation, or a collector to populate
      # @return [Array, FilterResult]
      def prune(examples, explanation=nil)
        explanation = normalize_explanation(explanation)
        return prune_with_explanation(examples) if explanation == true
        return prune_with_explanation(examples, explanation) if explanation

        prune_without_explanation(examples)
      end

      # Runs the filter once and returns the selected examples together with
      # an explanation object. The returned value is an Array, so existing
      # consumers can use it in the same way as the result of #prune.
      #
      # @param examples [Array]
      # @param explanation [FilterExplanation] optional collector to populate
      # @return [FilterResult] selected examples and their decisions
      def prune_with_explanation(examples, explanation=FilterExplanation.new)
        explanation ||= FilterExplanation.new
        selected = prune_with_decision_recording(examples, explanation)
        FilterResult.new(selected, explanation)
      end

      alias explain prune_with_explanation
      alias filter_plan prune_with_explanation

      def prune_without_explanation(examples)
        # Semantically, this is unnecessary (the filtering below will return the empty
        # array unmodified), but for perf reasons it's worth exiting early here. Users
        # commonly have top-level examples groups that do not have any direct examples
        # and instead have nested groups with examples. In that kind of situation,
        # `examples` will be empty.
        return examples if examples.empty?

        examples = prune_conditionally_filtered_examples(examples)

        if inclusions.standalone?
          examples.select { |e| inclusions.include_example?(e) }
        else
          locations, ids, non_scoped_inclusions = inclusions.split_file_scoped_rules

          examples.select do |ex|
            file_scoped_include?(ex.metadata, ids, locations) do
              !exclusions.include_example?(ex) && non_scoped_inclusions.include_example?(ex)
            end
          end
        end
      end

      def exclude(*args)
        exclusions.add(args.last)
      end

      def exclude_only(*args)
        exclusions.use_only(args.last)
      end

      def exclude_with_low_priority(*args)
        exclusions.add_with_low_priority(args.last)
      end

      def include(*args)
        inclusions.add(args.last)
      end

      def include_only(*args)
        inclusions.use_only(args.last)
      end

      def include_with_low_priority(*args)
        inclusions.add_with_low_priority(args.last)
      end

    private

      def normalize_explanation(explanation)
        return nil unless explanation
        return explanation if explanation == true
        return explanation if FilterExplanation === explanation

        if Hash === explanation
          return true if explanation[:explain] == true
          return explanation[:explanation] if explanation.key?(:explanation)
          return explanation[:explain] if explanation.key?(:explain)
          return nil
        end

        explanation
      end

      def prune_with_decision_recording(examples, explanation)
        return [] if examples.empty?

        locations, ids, non_scoped_inclusions = nil, nil, nil
        standalone = inclusions.standalone?
        unless standalone
          locations, ids, non_scoped_inclusions = inclusions.split_file_scoped_rules
        end

        examples.inject([]) do |selected, example|
          decision = decide(example, standalone, locations, ids, non_scoped_inclusions)
          explanation.record(decision)
          selected << example if decision.selected?
          selected
        end
      end

      def decide(example, standalone, locations, ids, non_scoped_inclusions)
        metadata = example.metadata

        conditional_rejection = conditional_rejection_for(metadata)
        if conditional_rejection
          return decision(example, false, conditional_rejection[:reason], :conditional,
                          conditional_rejection[:rule], conditional_rejection[:details])
        end

        if standalone
          return standalone_decision(example)
        end

        scope_result = file_scope_result(example, ids, locations)
        return scope_result[:decision] if scope_result[:decision]

        normal_filter_decision(example, non_scoped_inclusions, scope_result[:details])
      end

      def conditional_rejection_for(metadata)
        unless metadata.fetch(:if, true)
          return {
            :reason => "excluded by :if",
            :rule => { :if => metadata[:if] },
            :details => { :condition => :if, :conditional => true }
          }
        end

        if metadata[:unless]
          return {
            :reason => "excluded by :unless",
            :rule => { :unless => metadata[:unless] },
            :details => { :condition => :unless, :conditional => true }
          }
        end

        nil
      end

      def standalone_decision(example)
        rule = first_matching_rule(inclusions, example.metadata)

        if rule
          key, value = rule
          decision(example, true, "matched #{key}", :inclusion, { key => value },
                   :standalone => true, :rule_key => key, :rule_value => value)
        else
          decision(example, false, "no matching full_description filter", :inclusion,
                   nil, :standalone => true)
        end
      end

      def file_scope_result(example, ids, locations)
        metadata = example.metadata
        rerun_path = metadata[:rerun_file_path]
        id_filters = ids[rerun_path]
        location_filters = locations[File.expand_path(rerun_path)]

        if id_filters.empty? && location_filters.empty?
          return { :details => { :file_scoped => false } }
        end

        if MetadataFilter.filter_applies?(:ids, ids, metadata)
          rule = { :ids => id_filters }
          details = { :file_scoped => true, :file_scope_rule => :ids,
                      :file_scope_filters => id_filters }
          { :decision => decision(example, true, "explicit id", :file_scoped, rule, details) }
        elsif MetadataFilter.filter_applies?(:locations, locations, metadata)
          rule = { :locations => location_filters }
          details = { :file_scoped => true, :file_scope_rule => :locations,
                      :file_scope_filters => location_filters }
          { :decision => decision(example, true, "explicit location", :file_scoped, rule, details) }
        else
          reason = if id_filters.empty?
                     "no matching explicit location"
                   elsif location_filters.empty?
                     "no matching explicit id"
                   else
                     "no matching explicit id or location"
                   end
          details = {
            :file_scoped => true, :file_scoped_miss => true,
            :file_scope_id_filters => id_filters,
            :file_scope_location_filters => location_filters
          }
          { :decision => decision(example, false, reason, :file_scoped, nil, details) }
        end
      end

      def normal_filter_decision(example, non_scoped_inclusions, scope_details={})
        metadata = example.metadata

        rule = first_matching_rule(exclusions, metadata)
        if rule
          key, value = rule
          return decision(example, false, exclusion_reason(key, value), :exclusion,
                          { key => value }, scope_details.merge(:rule_key => key, :rule_value => value))
        end

        if non_scoped_inclusions.empty?
          return decision(example, true, "no inclusion filter", :default, nil, scope_details)
        end

        rule = first_matching_rule(non_scoped_inclusions, metadata)
        if rule
          key, value = rule
          return decision(example, true, inclusion_reason(key, value), :inclusion,
                          { key => value }, scope_details.merge(:rule_key => key, :rule_value => value))
        end

        decision(example, false, "no inclusion filter matched", :inclusion, nil, scope_details)
      end

      def first_matching_rule(rules, metadata)
        rules.each_pair do |key, value|
          return [key, value] if MetadataFilter.filter_applies?(key, value, metadata)
        end
        nil
      end

      def exclusion_reason(key, value)
        return "excluded by predicate" if Proc === value
        "excluded #{key}"
      end

      def inclusion_reason(key, value)
        return "predicate passed" if Proc === value
        "included #{key}"
      end

      def decision(example, selected, reason, category, rule=nil, details={})
        FilterDecision.new(example, selected, reason, category, rule, details)
      end

      def add_path_to_arrays_filter(filter_key, path, values)
        filter = inclusions.delete(filter_key) || Hash.new { |h, k| h[k] = [] }
        filter[path].concat(values)
        inclusions.add(filter_key => filter)
      end

      def prune_conditionally_filtered_examples(examples)
        examples.reject do |ex|
          meta = ex.metadata
          !meta.fetch(:if, true) || meta[:unless]
        end
      end

      # When a user specifies a particular spec location, that takes priority
      # over any exclusion filters (such as if the spec is tagged with `:slow`
      # and there is a `:slow => true` exclusion filter), but only for specs
      # defined in the same file as the location filters. Excluded specs in
      # other files should still be excluded.
      def file_scoped_include?(ex_metadata, ids, locations)
        no_id_filters = ids[ex_metadata[:rerun_file_path]].empty?
        no_location_filters = locations[
          File.expand_path(ex_metadata[:rerun_file_path])
        ].empty?

        return yield if no_location_filters && no_id_filters

        MetadataFilter.filter_applies?(:ids, ids, ex_metadata) ||
        MetadataFilter.filter_applies?(:locations, locations, ex_metadata)
      end
    end

    # @private
    class FilterRules
      PROC_HEX_NUMBER = /0x[0-9a-f]+@?/
      PROJECT_DIR = File.expand_path('.')

      attr_accessor :opposite
      attr_reader :rules

      def self.build
        exclusions = ExclusionRules.new
        inclusions = InclusionRules.new
        exclusions.opposite = inclusions
        inclusions.opposite = exclusions
        [exclusions, inclusions]
      end

      def initialize(rules={})
        @rules = rules
      end

      def add(updated)
        @rules.merge!(updated).each_key { |k| opposite.delete(k) }
      end

      def add_with_low_priority(updated)
        updated = updated.merge(@rules)
        opposite.each_pair { |k, v| updated.delete(k) if updated[k] == v }
        @rules.replace(updated)
      end

      def use_only(updated)
        updated.each_key { |k| opposite.delete(k) }
        @rules.replace(updated)
      end

      def clear
        @rules.clear
      end

      def delete(key)
        @rules.delete(key)
      end

      def fetch(*args, &block)
        @rules.fetch(*args, &block)
      end

      def [](key)
        @rules[key]
      end

      def empty?
        rules.empty?
      end

      def each_pair(&block)
        @rules.each_pair(&block)
      end

      def description
        rules.inspect.gsub(PROC_HEX_NUMBER, '').gsub(PROJECT_DIR, '.').gsub(' (lambda)', '')
      end

      def include_example?(example)
        MetadataFilter.apply?(:any?, @rules, example.metadata)
      end
    end

    # @private
    ExclusionRules = FilterRules

    # @private
    class InclusionRules < FilterRules
      def add(*args)
        apply_standalone_filter(*args) || super
      end

      def add_with_low_priority(*args)
        apply_standalone_filter(*args) || super
      end

      def include_example?(example)
        @rules.empty? || super
      end

      def standalone?
        is_standalone_filter?(@rules)
      end

      def split_file_scoped_rules
        rules_dup = @rules.dup
        locations = rules_dup.delete(:locations) { Hash.new([]) }
        ids       = rules_dup.delete(:ids)       { Hash.new([]) }

        return locations, ids, self.class.new(rules_dup)
      end

    private

      def apply_standalone_filter(updated)
        return true if standalone?
        return nil unless is_standalone_filter?(updated)

        replace_filters(updated)
        true
      end

      def replace_filters(new_rules)
        @rules.replace(new_rules)
        opposite.clear
      end

      def is_standalone_filter?(rules)
        rules.key?(:full_description)
      end
    end
  end
end
