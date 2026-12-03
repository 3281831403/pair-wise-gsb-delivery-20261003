# frozen_string_literal: true

module Net
  class SMTP
    # Conflict-aware view of the EHLO extension declarations.
    #
    # Response#capabilities is kept as a lightweight, last-declaration-wins
    # hash for display-only callers. Capabilities instead keeps every raw
    # declaration, groups them by the case-insensitive extension keyword and
    # validates each extension independently: a conflict on one extension
    # never invalidates the extensions that were already verified.
    class Capabilities
      include Enumerable

      # Extensions that advertise a single numeric threshold. Repeated
      # declarations carrying different values conflict with each other.
      THRESHOLD_KEYWORDS = ['SIZE'].freeze

      # Raised by Capability#verify! when an extension cannot be confirmed.
      class ConflictError < StandardError
        # The normalized extension keyword.
        attr_reader :keyword

        # The raw declarations responsible for the conflict.
        attr_reader :declarations

        def initialize(keyword, declarations)
          @keyword = keyword
          @declarations = declarations.dup.freeze
          super("conflicting #{keyword} declarations: " \
                "#{declarations.map(&:line).join(', ')}")
        end
      end

      # A single raw EHLO extension line as received from the server.
      class Declaration
        # Zero-based position among the EHLO extension lines.
        attr_reader :index

        # The raw declaration line, without the trailing line break.
        attr_reader :line

        # The extension keyword exactly as received.
        attr_reader :name

        # The parameters following the keyword on this line.
        attr_reader :params

        def initialize(index, line, name, params)
          @index = index
          @line = line
          @name = name
          @params = params.dup.freeze
        end

        # The normalized (upper case) extension keyword.
        def keyword
          @name.upcase
        end
      end

      # One advertised extension aggregated from all of its declarations.
      class Capability
        # The normalized (upper case) extension keyword.
        attr_reader :keyword

        # Every raw declaration of this extension, in receive order.
        attr_reader :declarations

        def initialize(keyword, declarations)
          @keyword = keyword
          @declarations = declarations.dup.freeze
        end

        # +true+ when the extension is a bare switch (no parameters).
        def switch?
          !threshold? && declarations.all? { |d| d.params.empty? }
        end

        # +true+ when the parameters of repeated declarations accumulate.
        def additive?
          !threshold? && !switch?
        end

        # +true+ when the extension carries a single numeric threshold.
        def threshold?
          THRESHOLD_KEYWORDS.include?(keyword)
        end

        # Normalized parameters: de-duplicated and sorted so the result does
        # not depend on the order in which the declarations arrived.
        def params
          @params ||= declarations.flat_map(&:params).uniq.sort.freeze
        end

        # Distinct numeric threshold candidates, sorted so the effective
        # threshold never depends on which declaration arrived first.
        def threshold_values
          @threshold_values ||= declarations.flat_map(&:params)
                                           .select { |v| v.match?(/\A\d+\z/) }
                                           .map(&:to_i)
                                           .uniq
                                           .sort
                                           .freeze
        end

        # Strict reading. A threshold is only confirmed when every
        # declaration advertises the same value. Bare switches and
        # additive extensions are always confirmed.
        def confirmed?
          return threshold_values.uniq.length <= 1 if threshold?
          true
        end

        # +true+ when the declarations disagree and cannot be confirmed.
        def conflict?
          !confirmed?
        end

        # Declarations responsible for a conflict, so the raw source of the
        # error can be located. Empty when there is no conflict.
        def conflicting_declarations
          return [].freeze unless conflict?
          declarations
        end

        # The effective threshold.
        #
        # With the +:strict+ strategy (the default) a disagreement is left
        # unconfirmed and +nil+ is returned. With the +:conservative+
        # strategy the smallest advertised threshold is used while the
        # conflict remains visible through #conflict?.
        def threshold(strategy: :strict)
          return nil unless threshold?
          return nil if conflict? && strategy == :strict
          threshold_values.min
        end

        # Raises ConflictError when this extension cannot be confirmed.
        def verify!
          if conflict?
            raise ConflictError.new(keyword, conflicting_declarations)
          end
          self
        end
      end

      # Builds a Capabilities object from a Response or a raw EHLO string.
      def self.parse(source)
        string = source.respond_to?(:string) ? source.string : source
        declarations = []
        return new(declarations) unless string[3, 1] == '-'
        string.lines.drop(1).each_with_index do |line, index|
          # Only continuation lines (fourth character '-') advertise an
          # extension; the final '250 OK'-style line terminates the reply.
          next unless line[3, 1] == '-'
          words = line[4..-1].split(' ')
          next if words.empty?
          declarations << Declaration.new(index, line.chomp,
                                          words.first, words.drop(1))
        end
        new(declarations)
      end

      def initialize(declarations)
        @declarations = declarations.dup.freeze
        groups = {}
        declarations.each do |declaration|
          (groups[declaration.keyword] ||= []) << declaration
        end
        @capabilities = groups.each_with_object({}) do |(keyword, grouped), h|
          h[keyword] = Capability.new(keyword, grouped)
        end
      end

      # Every raw declaration in the order received from the server. This
      # sequence is never sorted: sorted views only describe normalized
      # identities, never the server's original content.
      attr_reader :declarations

      def each(&block)
        @capabilities.values.each(&block)
      end

      # Raw declaration lines in the original receive order.
      def raw_lines
        declarations.map(&:line)
      end

      # Returns the Capability for the extension keyword. The lookup is
      # case-insensitive and returns +nil+ when it was not advertised.
      def [](keyword)
        @capabilities[keyword.to_s.upcase]
      end

      def fetch(keyword, *args, &block)
        @capabilities.fetch(keyword.to_s.upcase, *args, &block)
      end

      def key?(keyword)
        @capabilities.key?(keyword.to_s.upcase)
      end
      alias has_key? key?

      # Normalized extension keywords, sorted for order-independent results.
      def keywords
        @capabilities.keys.sort
      end

      # Extensions whose declarations conflict.
      def conflicts
        select(&:conflict?)
      end

      # Whether the named extension is confirmed under the strict reading.
      def confirmed?(keyword)
        capability = self[keyword]
        return false unless capability
        capability.confirmed?
      end

      # Extensions verified under the chosen strategy. A strict reading omits
      # conflicting extensions entirely; a conservative reading keeps them
      # with the effective threshold resolved to the smallest advertised
      # value, the conflict itself being preserved on the Capability.
      def verified(strategy: :strict)
        select { |capability| strategy == :conservative || capability.confirmed? }
      end

      # Effective numeric threshold of the named extension, or +nil+ when it
      # is absent or unconfirmed under the chosen strategy.
      def threshold(keyword, strategy: :strict)
        capability = self[keyword]
        return nil unless capability
        capability.threshold(strategy: strategy)
      end

      # Normalized keyword-to-parameters hash, sorted by keyword.
      def to_h
        keywords.to_h { |keyword| [keyword, self[keyword].params] }
      end
    end
  end
end
