# frozen_string_literal: true
module Mustermann
  # Class for pattern objects that are a concatenation of other patterns.
  # @see Mustermann::Pattern#+
  class Concat < Composite
    # Mixin for patterns to support native concatenation.
    # @!visibility private
    module Native
      # @see Mustermann::Pattern#+
      # @!visibility private
      def +(other)
        other &&= Mustermann.new(other, type: :identity, **options)
        if (patterns = look_ahead(other)) && !patterns.empty?
          concat = (self + patterns.inject(:+))
          concat + other.patterns.slice(patterns.length..-1).inject(:+)
        else
          native, opts = native_concat(other)
          native ? self.class.new(native, **options, **opts.to_h) : super
        end
      end

      # @!visibility private
      def look_ahead(other)
        return unless other.is_a?(Concat)
        other.patterns.take_while(&method(:native_concat?))
      end

      # @!visibility private
      def native_concat(other)
        "#{self}#{other}" if native_concat?(other)
      end

      # @!visibility private
      def native_concat?(other)
        other.class == self.class and other.options == options
      end

      private :native_concat, :native_concat?
    end

    # Strategies for resolving ambiguous boundaries between concatenated patterns.
    # @api private
    BOUNDARY_STRATEGIES = {
      first:        :declared,
      off:          :first,
      none:         :first,
      legacy:       :first,
      declared:     :declared,
      natural:      :declared,
      natural_first: :declared,
      first_match:  :declared,
      backtrack:    :declared,
      backtracking: :declared,
      auto:         :declared,
      all:          :declared,
      preferred:    :declared,
      preference:   :declared,
      deterministic: :declared,
      declared_rule: :declared,
      try:          :declared,
      scan:         :declared,
      search:       :declared,
      explore:      :declared,
      alternatives: :declared,
      alternate:    :declared,
      shortest:     :shortest,
      lazy:         :shortest,
      reluctant:    :shortest,
      leftmost:     :shortest,
      earliest:     :shortest,
      min:          :shortest,
      least:        :shortest,
      smallest:     :shortest,
      left:         :shortest,
      longest:      :longest,
      greedy:       :longest,
      rightmost:    :longest,
      latest:       :longest,
      max:          :longest,
      largest:      :longest,
      right:        :longest,
      last:         :longest
    }.freeze

    # @api private
    BOUNDARY_OPTION_KEYS = %i[
      boundary boundaries strategy split mode prefer
      resolve resolve_boundaries combination combine try_boundaries
      backtrack backtracking alternatives alternate try try_other explore
      search scan scan_boundaries allow_backtrack allow_alternatives
      resolve_split split_point join compose composition resolve_boundary
    ].freeze

    # @api private
    LIMIT_OPTION_KEYS = %i[
      max_attempts attempt_limit attempts_limit limit max_tries tries
      max_boundaries boundary_limit attempt_budget budget attempts
      max_attempts_allowed retries
    ].freeze

    # @api private
    LIMIT_ACTION_KEYS = %i[on_limit on_exhausted when_exhausted exhausted on_budget].freeze

    supported_options(*BOUNDARY_OPTION_KEYS, :greedy, :lazy, :prefer_longest, :prefer_shortest,
                      *LIMIT_OPTION_KEYS, *LIMIT_ACTION_KEYS)

    # Raised if the configured attempt limit is exhausted and the concat is
    # configured with <tt>on_limit: :raise</tt>.
    class AttemptLimitError < Mustermann::Error
      # @return [Concat::Diagnostics] diagnostics collected up to the limit
      attr_reader :diagnostics

      def initialize(diagnostics)
        @diagnostics = diagnostics
        super("attempt limit of #{diagnostics.max_attempts} exceeded")
      end

      # @return [Symbol]
      def status = :limit_exceeded
    end

    # Hash-like diagnostics collected while resolving a concatenated match.
    #
    # Keys can be accessed with symbols or strings. In addition to normal hash
    # access, common entries are exposed as methods.
    class Diagnostics < Hash
      # @api private
      KEYS = %i[
        strategy status attempts max_attempts boundaries offsets sizes splits
        split_points boundary_sizes split_sizes selected_boundary selected
        boundary first_boundary final_boundary matched_length offset consumed limit_exceeded full
        parts steps explanation require_full reason exhausted budget_exceeded attempts_used
        limit_status attempt_limit
      ].freeze

      # @api private
      def initialize(**values)
        super()
        values.each { |key, value| self[key] = value }
      end

      # @api private
      def [](key)
        return super if key?(key)
        if key.is_a? String
          symbol = key.to_sym
          return super(symbol) if key?(symbol)
        elsif key.is_a? Symbol
          string = key.to_s
          return super(string) if key?(string)
        end
        nil
      end

      # @api private
      def fetch(key, *default, &block)
        return self[key] if key?(key)
        if key.is_a? String and key?(key.to_sym)
          return self[key.to_sym]
        elsif key.is_a? Symbol and key?(key.to_s)
          return self[key.to_s]
        end
        super
      end

      KEYS.each do |key|
        define_method(key) { self[key] }
      end

      # @return [Boolean] whether the attempt limit was reached
      def limit_exceeded? = !!self[:limit_exceeded]

      # @return [Boolean] whether a full match was required
      def full? = !!self[:require_full]

      # @return [String] a human readable explanation of the resolution
      def to_s
        self[:explanation] || (status == :matched ? "matched at boundary #{selected_boundary}" : "match failed (#{status})")
      end
    end

    # The result of {Concat#resolve}. Unlike {#peek_match}, this object is
    # returned for failures as well, making an explicit status available even
    # when no match could be produced.
    class Resolution
      # @return [Mustermann::Match, nil] the produced match, if any
      attr_reader :match

      # @return [Concat::Diagnostics] diagnostics for this resolution
      attr_reader :diagnostics

      def initialize(match, diagnostics)
        @match      = match
        @diagnostics = diagnostics
      end

      # @return [Symbol] one of :matched, :no_match or :limit_exceeded
      def status = diagnostics.status

      def matched? = status == :matched
      def success? = matched?
      def failed? = !matched?
      def limit_exceeded? = diagnostics.limit_exceeded?

      def params = match&.params
      def to_s = match&.to_s || diagnostics.to_s
      def boundaries = diagnostics.boundaries
      def offsets = diagnostics.offsets
      def attempts = diagnostics.attempts
      def post_match = match&.post_match
      def explanation = diagnostics.explanation
      def [](key) = match&.[](key)

      # @return [Array(Mustermann::Match, Concat::Diagnostics)]
      def to_a = [match, diagnostics]

      # @return [Mustermann::Match, Concat::Diagnostics]
      def deconstruct = to_a

      def inspect = "#<#{self.class.name}: #{status}>"
    end

    # Should not be used directly.
    # @!visibility private
    def initialize(patterns, **options)
      features, options = partition_expansion_options(options)
      @boundary_strategy, @max_attempts, @on_limit = expansion_options(features, :declared, nil, :nil)
      super(patterns, **options)
      AST::Validation.validate(combined_ast) if respond_to? :expand
    end

    # @see Mustermann::Composite#operator
    # @return [Symbol] always :+
    def operator
      :+
    end

    # @see Mustermann::Pattern#===
    def ===(string)
      return peek_size(string) == string.size if @boundary_strategy == :first
      !match(string).nil?
    end

    # @see Mustermann::Pattern#match
    def match(string, **options)
      match, = perform_match(string, require_full: true, **options)
      match
    end

    # @see Mustermann::Pattern#params
    def params(string, **options)
      match(string, **options)&.params
    end

    # @see Mustermann::Pattern#peek_size
    def peek_size(string, **options)
      match, = perform_match(string, require_full: false, **options)
      match&.to_s&.size
    end

    # @see Mustermann::Pattern#peek
    def peek(string, **options)
      size = peek_size(string, **options)
      string[0, size] if size
    end

    # @see Mustermann::Pattern#peek_match
    def peek_match(string, **options)
      match, = perform_match(string, require_full: false, **options)
      match
    end

    # @see Mustermann::Pattern#peek_params
    def peek_params(string, **options)
      match, = perform_match(string, require_full: false, **options)
      match ? [match.params, match.to_s.size] : nil
    end

    # Resolves the concatenation and returns a {Resolution}, including
    # diagnostics even when matching fails or the attempt limit is exceeded.
    #
    # @param string [String] the string to match
    # @param require_full [Boolean] whether the whole string has to be consumed
    # @param options [Hash] boundary resolution options
    # @return [Concat::Resolution]
    def resolve(string, require_full: false, **options)
      match, diagnostics = perform_match(string, require_full: require_full, raise_on_limit: false, **options)
      Resolution.new(match, diagnostics)
    end

    # Same as {#peek_match}, but returns the diagnostics alongside the match.
    # @return [Array(Mustermann::Match, Concat::Diagnostics)]
    def peek_match_with_diagnostics(string, **options)
      perform_match(string, require_full: false, **options)
    end
    alias_method :peek_with_diagnostics, :peek_match_with_diagnostics

    # Same as {#match}, but returns the diagnostics alongside the match.
    # @return [Array(Mustermann::Match, Concat::Diagnostics)]
    def match_with_diagnostics(string, **options)
      perform_match(string, require_full: true, **options)
    end

    # Returns diagnostics for the given request, reusing diagnostics collected
    # by an earlier call for the same request when possible.
    # @return [Concat::Diagnostics]
    def diagnostics_for(string, require_full: false, **options)
      strategy, max_attempts, on_limit = expansion_options(partition_expansion_options(options).first,
                                                           @boundary_strategy, @max_attempts, @on_limit)
      max_attempts  ||= default_attempt_limit(string)
      key            = [string, require_full, strategy, max_attempts]
      cached         = @diagnostics_cache&.[](key)
      return cached if cached

      _, diagnostics = perform_match(string, require_full: require_full, raise_on_limit: false, on_limit: on_limit, **options)
      diagnostics
    end
    alias_method :diagnose, :diagnostics_for
    alias_method :trace, :diagnostics_for

    alias_method :resolve_match, :resolve

    # Diagnostics from the most recent resolution attempt.
    # @return [Concat::Diagnostics, nil]
    def last_diagnostics = @last_diagnostics
    alias_method :diagnostics, :last_diagnostics

    # @return [Integer, nil] attempts used by the most recent resolution
    def attempts = last_diagnostics&.attempts

    # @return [Symbol, nil] status of the most recent resolution
    def status = last_diagnostics&.status

    # @return [Array<Integer>, nil] boundaries selected by the most recent resolution
    def boundaries = last_diagnostics&.boundaries

    # The configured default boundary strategy.
    # @return [Symbol]
    attr_reader :boundary_strategy
    alias_method :strategy, :boundary_strategy
    alias_method :split_strategy, :boundary_strategy

    # The configured default attempt limit.
    # @return [Integer, nil]
    attr_reader :max_attempts

    # @api private
    def partition_expansion_options(options)
      features = {}
      options  = options.dup

      (BOUNDARY_OPTION_KEYS + LIMIT_OPTION_KEYS + LIMIT_ACTION_KEYS).each do |key|
        features[key] = options.delete(key) if options.key? key
      end
      features[:greedy] = options[:greedy] if options.key? :greedy
      features[:lazy] = options.delete(:lazy) if options.key? :lazy
      features[:prefer_longest] = options.delete(:prefer_longest) if options.key? :prefer_longest
      features[:prefer_shortest] = options.delete(:prefer_shortest) if options.key? :prefer_shortest

      [features, options]
    end

    # @api private
    def expansion_options(features, base_strategy, base_limit, base_action)
      raw_key = BOUNDARY_OPTION_KEYS.detect { |key| features.key? key }
      raw     = features[raw_key] if raw_key

      strategy = if raw_key
        normalize_boundary_strategy(raw)
      elsif features.key?(:greedy)
        features[:greedy] ? :longest : :shortest
      elsif features.key?(:lazy)
        features[:lazy] ? :shortest : :longest
      elsif features.key?(:prefer_longest)
        features[:prefer_longest] ? :longest : :shortest
      elsif features.key?(:prefer_shortest)
        features[:prefer_shortest] ? :shortest : :longest
      else
        base_strategy.to_sym
      end
      strategy = :declared if !raw_key && (LIMIT_OPTION_KEYS + LIMIT_ACTION_KEYS).any? { |key| features.key? key } && strategy == :first

      limit_key = LIMIT_OPTION_KEYS.detect { |key| features.key? key }
      limit     = limit_key ? normalize_attempt_limit(features[limit_key]) : base_limit

      action_key = LIMIT_ACTION_KEYS.detect { |key| features.key? key }
      action     = action_key ? normalize_limit_action(features[action_key]) : base_action.to_sym

      [strategy, limit, action]
    end

    # @api private
    def normalize_boundary_strategy(value)
      case value
      when nil, false then :first
      when true       then :declared
      when String, Symbol
        BOUNDARY_STRATEGIES.fetch(value.to_s.downcase.to_sym) do
          raise ArgumentError, "unknown boundary strategy %p" % value
        end
      else
        raise ArgumentError, "unknown boundary strategy %p" % value
      end
    end

    # @api private
    def normalize_attempt_limit(value)
      return nil if value.nil?
      limit = Integer(value)
      raise ArgumentError, "attempt limit must not be negative" if limit < 0
      limit
    rescue ArgumentError, TypeError
      raise ArgumentError, "attempt limit must be an integer, not %p" % value
    end

    # @api private
    def normalize_limit_action(value)
      case value
      when nil, false, :nil, :status, :return then :nil
      when true, :raise, :error              then :raise
      else raise ArgumentError, "unknown attempt limit action %p" % value
      end
    end

    # @api private
    def default_attempt_limit(string)
      [patterns.length * (string.to_s.length + 1), 64].max
    end

    # @api private
    def perform_match(string, require_full:, raise_on_limit: true, **options)
      features, = partition_expansion_options(options)
      strategy, max_attempts, on_limit = expansion_options(features, @boundary_strategy, @max_attempts, @on_limit)
      string       = string.to_s
      max_attempts ||= default_attempt_limit(string)

      diagnostics = Diagnostics.new(
        strategy:       strategy,
        status:         :pending,
        attempts:       0,
        max_attempts:   max_attempts,
        attempt_limit:  max_attempts,
        boundaries:     [],
        offsets:        [],
        sizes:          [],
        parts:          [],
        steps:          [],
        limit_exceeded: false,
        exhausted:      false,
        budget_exceeded: false,
        require_full:   require_full
      )

      match = strategy == :first ?
        match_without_search(string, require_full, diagnostics) :
        match_with_search(string, require_full, strategy, max_attempts, diagnostics)

      remember_diagnostics(string, require_full, strategy, max_attempts, diagnostics)
      raise AttemptLimitError.new(diagnostics) if raise_on_limit && diagnostics.limit_exceeded? && on_limit == :raise
      [match, diagnostics]
    end

    # @api private
    def remember_diagnostics(string, require_full, strategy, max_attempts, diagnostics)
      @diagnostics_cache ||= {}
      @diagnostics_cache.clear if @diagnostics_cache.size >= 16
      @diagnostics_cache[[string, require_full, strategy, max_attempts]] = diagnostics
      @last_diagnostics = diagnostics
    end

    # @api private
    def match_without_search(string, require_full, diagnostics)
      offset   = 0
      params   = {}
      captures = []
      named    = {}
      parts    = []
      sizes    = []
      offsets  = []

      patterns.each_with_index do |pattern, index|
        part = pattern.peek_match(string[offset..])
        diagnostics[:attempts] += 1
        diagnostics[:steps] << {
          step: index, pattern: pattern.to_s, offset: offset,
          status: part ? :matched : :rejected
        }

        unless part
          diagnostics[:sizes]      = sizes
          diagnostics[:boundaries] = offsets
          diagnostics[:offsets]    = offsets
          diagnostics[:boundary]   = offsets.first
          diagnostics[:status]      = :no_match
          diagnostics[:explanation] = "part #{index + 1} did not match at offset #{offset}"
          return nil
        end

        size    = part.to_s.size
        offset += size
        sizes   << size
        offsets << offset
        params.merge!(part.params)
        captures.concat(part.captures)
        named.merge!(part.named_captures)
        parts << rewrap_part(part, string, offset)
      end

      if require_full && offset != string.size
        diagnostics[:sizes]      = sizes
        diagnostics[:boundaries] = offsets
        diagnostics[:offsets]    = offsets
        diagnostics[:boundary]   = offsets.first
        diagnostics[:final_boundary] = offset
        diagnostics[:status]      = :no_match
        diagnostics[:explanation] = "matched #{offset} of #{string.size} character(s)"
        return nil
      end

      finish_diagnostics(diagnostics, sizes, offsets, offset, parts, require_full)
      build_match(string, offset, params, captures, named, parts, diagnostics)
    end

    # @api private
    def match_with_search(string, require_full, strategy, max_attempts, diagnostics)
      attempts  = 0
      limit_hit = false
      found     = nil

      mark_limit = lambda do
        limit_hit                   = true
        diagnostics[:attempts]      = attempts
        diagnostics[:limit_exceeded] = true
        diagnostics[:status]        = :limit_exceeded
        diagnostics[:exhausted]     = true
        diagnostics[:budget_exceeded] = true
        diagnostics[:limit_status]  = :limit_exceeded
        diagnostics[:attempt_limit] = max_attempts
        diagnostics[:reason]        = :attempt_limit
        diagnostics[:explanation]   = "attempt limit of #{max_attempts} exceeded after #{attempts} attempt(s)"
      end

      search = nil
      search = lambda do |index, offset, params, captures, named, parts, sizes, offsets|
        if index == patterns.size
          if require_full && offset != string.size
            diagnostics[:steps] << { step: index, offset: offset, status: :incomplete }
            return false
          end
          found = [offset, params, captures, named, parts, sizes, offsets]
          return true
        end

        pattern   = patterns[index]
        remaining = string[offset..]
        if attempts >= max_attempts
          mark_limit.call
          return false
        end
        attempts += 1
        natural = pattern.peek_match(remaining)
        diagnostics[:attempts] = attempts

        candidates = boundary_candidates(strategy, remaining, natural)
        if require_full && index == patterns.size - 1
          candidates = candidates.select { |size| size == remaining.size }
        end

        candidates.each do |size|
          if size == natural&.to_s&.size
            part = natural
          else
            if attempts >= max_attempts
              mark_limit.call
              break
            end
            attempts += 1
            diagnostics[:attempts] = attempts
            part = pattern.match(remaining[0, size])
          end

          diagnostics[:steps] << {
            step: index, pattern: pattern.to_s, offset: offset, boundary: offset + size,
            size: size, status: part ? :candidate : :rejected
          }

          next unless part
          next unless part.to_s.size == size

          next_parts  = parts + [rewrap_part(part, string, offset + size)]
          next_sizes  = sizes + [size]
          next_offsets = offsets + [offset + size]

          if search.call(index + 1, offset + size, params.merge(part.params),
                         captures + part.captures, named.merge(part.named_captures),
                         next_parts, next_sizes, next_offsets)
            return true
          end

          break if limit_hit
        end

        false
      end

      if search.call(0, 0, {}, [], {}, [], [], [])
        offset, params, captures, named, parts, sizes, offsets = found
        finish_diagnostics(diagnostics, sizes, offsets, offset, parts, require_full)
        build_match(string, offset, params, captures, named, parts, diagnostics)
      else
        unless limit_hit
          diagnostics[:attempts]    = attempts
          diagnostics[:status]      = :no_match
          diagnostics[:explanation] = "no valid boundary found after #{attempts} attempt(s)"
        end
        nil
      end
    end

    # @api private
    def boundary_candidates(strategy, string, natural)
      return [] unless natural
      max = string.size
      case strategy
      when :shortest
        0..max
      when :longest
        max.downto(0)
      when :declared
        first = natural.to_s.size
        if first >= max
          [first] + (first - 1).downto(0).to_a
        else
          [first] + ((first + 1)..max).to_a + (first - 1).downto(0).to_a
        end
      else
        0..max
      end
    end

    # @api private
    def finish_diagnostics(diagnostics, sizes, offsets, offset, parts, require_full)
      diagnostics[:status]           = :matched
      diagnostics[:attempts_used]    = diagnostics[:attempts]
      diagnostics[:sizes]            = sizes
      diagnostics[:boundary_sizes]   = sizes
      diagnostics[:split_sizes]      = sizes
      diagnostics[:boundaries]       = offsets
      diagnostics[:offsets]          = offsets
      diagnostics[:splits]           = offsets
      diagnostics[:split_points]     = offsets[0...-1]
      diagnostics[:selected_boundary] = offsets.first || offset
      diagnostics[:selected]         = offset
      diagnostics[:boundary]         = offsets.first || offset
      diagnostics[:first_boundary]   = offsets.first
      diagnostics[:final_boundary]   = offset
      diagnostics[:matched_length]   = offset
      diagnostics[:offset]           = offset
      diagnostics[:consumed]         = offset
      diagnostics[:parts]            = parts
      diagnostics[:require_full]     = require_full
      split = offsets[0...-1]
      diagnostics[:explanation]      = "matched using split boundary #{split.inspect} (final boundary #{offset}) after #{diagnostics[:attempts]} attempt(s)"
      diagnostics[:steps].each do |step|
        index = step[:step]
        step[:status] = :selected if index.is_a?(Integer) && step[:boundary] && offsets[index] == step[:boundary]
      end
    end

    # @api private
    def rewrap_part(part, string, offset)
      size  = part.to_s.size
      start = offset - size
      Match.new(part, string, matched: part.to_s, params: part.params, captures: part.captures,
                named_captures: part.named_captures, post_match: string[offset..],
                pre_match: string[0, start], diagnostics: part.diagnostics)
    end

    # @api private
    def build_match(string, offset, params, captures, named, parts, diagnostics)
      Match.new(self, string, matched: string[0, offset], params: params, captures: captures,
                named_captures: named, post_match: string[offset..], pre_match: EMPTY_STRING,
                diagnostics: diagnostics)
    end

    # (see Mustermann::Pattern#expand)
    def expand(behavior = nil, values = {})
      raise NotImplementedError, 'expanding not supported' unless respond_to? :expand
      @expander ||= Mustermann::Expander.new(self) { combined_ast }
      @expander.expand(behavior, values)
    end

    # (see Mustermann::Pattern#to_templates)
    def to_templates
      raise NotImplementedError, 'template generation not supported' unless respond_to? :to_templates
      @to_templates ||= patterns.inject([EMPTY_STRING]) { |list, pattern| list.product(pattern.to_templates).map(&:join) }.uniq
    end

    # @!visibility private
    def respond_to_special?(method)
      method = :to_ast if method.to_sym == :expand
      patterns.all? { |p| p.respond_to?(method) }
    end

    # used to generate results for various methods by scanning through an input string
    # @!visibility private
    def pump(string, inject_with: :+, initial: nil, with_size: false)
      substring = string
      results   = Array(initial)

      patterns.each do |pattern|
        result, size = yield(pattern, substring)
        return unless result
        results << result
        size    ||= result
        substring = substring[size..-1]
      end

      results = results.inject(inject_with)
      with_size ? [results, string.size - substring.size] : results
    end

    # generates one big AST from all patterns
    # will not check if patterns support AST generation
    # @!visibility private
    def combined_ast
      payload = patterns.map { |p| AST::Node[:group].new(p.to_ast.payload) }
      AST::Node[:root].new(payload)
    end

    private :combined_ast, :pump, :partition_expansion_options, :expansion_options,
            :normalize_boundary_strategy, :normalize_attempt_limit, :normalize_limit_action,
            :default_attempt_limit, :perform_match, :remember_diagnostics,
            :match_without_search, :match_with_search, :boundary_candidates,
            :finish_diagnostics, :rewrap_part, :build_match
  end
end
