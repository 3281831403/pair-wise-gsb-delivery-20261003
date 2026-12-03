# frozen_string_literal: true

module MemoryProfiler
  # Aggregates the string portion of memory profiles collected from several
  # independent Ruby processes.
  #
  # Each collector sends the "allocated" and "retained" statistics of a single
  # sample. A sample is identified by the collecting process and a sample
  # number, and every delivery belongs to a revision (a corrected re-send uses a
  # new revision). The two halves of a revision are buffered and only become
  # visible together, so a reader never observes a mix of two revisions.
  #
  # Strings are counted by the full bytes of their original encoding; their
  # short display names are kept for diagnostics only.
  class StringAggregator

    # Raised when the same (process, sample, revision, type) is delivered twice
    # with different content. The already published counts stay untouched.
    class ConflictingSampleError < StandardError
    end

    SampleState = Struct.new(:published_revision, :chunks, keyword_init: true) do
      def initialize(*)
        super
        self.published_revision ||= nil
        self.chunks ||= {}
      end
    end

    TYPES = ["allocated", "retained"].freeze

    attr_reader :top, :samples

    # @param top [Integer, nil] maximum number of string groups returned by the
    #   string report helpers. nil returns every group.
    def initialize(top: 50)
      @top = top
      # totals[type][identity][location] => count
      @totals = { "allocated" => {}, "retained" => {} }
      # samples[[process, sample_number]] => SampleState
      @samples = {}
    end

    # Accepts one half (allocated or retained) of a sample revision.
    #
    # The payload is any enumerable of MemoryProfiler::Stat objects (for example
    # a StatHash). It is reduced immediately: only the per-string, per-location
    # counts needed to publish and later retract the revision are retained, so
    # the original Stat objects are never held on to.
    #
    # Re-delivering an identical half is a tolerated retry. Re-delivering a half
    # with different content raises ConflictingSampleError without changing any
    # visible count.
    #
    # @return [Boolean] true when this delivery completed a revision and made it
    #   visible for the first time, false otherwise (a buffered half, a retry,
    #   or a stale revision).
    def receive(process:, sample:, revision: 1, type:, stats:)
      type = normalize_type(type)
      key = [process, sample]
      state = @samples[key] ||= SampleState.new
      chunk_key = [revision, type]

      summary, display = summarize(stats)

      if (existing = state.chunks[chunk_key])
        unless existing[:summary] == summary
          raise ConflictingSampleError,
                "conflicting #{type} stats received for process #{process.inspect}, " \
                "sample #{sample.inspect}, revision #{revision.inspect}; the " \
                "previously confirmed #{type == "allocated" ? "allocation" : "retention"} " \
                "counts remain in effect"
        end
        return false
      end

      state.chunks[chunk_key] = { summary: summary, display: display }
      publish_if_complete(state, revision)
    end

    # Mirrors Results#strings_allocated. Returns an array of
    # [display_string, [[location, count], ...]] groups sorted like the original
    # string report.
    def strings_allocated
      build_report("allocated")
    end

    # Mirrors Results#strings_retained.
    def strings_retained
      build_report("retained")
    end

    # Number of times a string with the exact bytes and encoding of +string+
    # was allocated at +location+.
    def allocated_count_for(string, location)
      count_for("allocated", string, location)
    end

    # Number of times a string with the exact bytes and encoding of +string+
    # was retained at +location+.
    def retained_count_for(string, location)
      count_for("retained", string, location)
    end

    private

    def normalize_type(type)
      normalized = type.to_s
      unless TYPES.include?(normalized)
        raise ArgumentError, "unknown stat type #{type.inspect}, expected one of #{TYPES.inspect}"
      end
      normalized
    end

    # Reduces a Stat collection into [summary, display]. Accepts a StatHash
    # (object_id => Stat) or any enumerable of Stat objects.
    # summary[identity][location] => count, display[identity] => short string.
    def summarize(stats)
      summary = {}
      display = {}

      each_stat(stats) do |stat|
        string = stat.string_value
        next unless string

        identity = [string.encoding.name, string.b]
        location = stat.location

        by_location = summary[identity] ||= {}
        by_location[location] = by_location.fetch(location, 0) + 1
        display[identity] ||= display_string(string)
      end

      [summary, display]
    end

    def each_stat(stats)
      if stats.is_a?(Hash)
        stats.each_value { |stat| yield stat }
      else
        stats.each { |stat| yield stat }
      end
    end

    # The report shows at most the first 200 characters, in the original
    # encoding. This is a diagnostic label and never participates in identity.
    def display_string(string)
      String.new(encoding: string.encoding) << string[0, 200]
    end

    def publish_if_complete(state, revision)
      has_allocated = state.chunks.key?([revision, "allocated"])
      has_retained = state.chunks.key?([revision, "retained"])
      return false unless has_allocated && has_retained

      # Never let a late, lower revision overwrite a newer published one.
      return false if state.published_revision && revision < state.published_revision

      retract(state)

      TYPES.each do |type|
        chunk = state.chunks[[revision, type]]
        apply(type, chunk[:summary], chunk[:display])
      end
      state.published_revision = revision

      true
    end

    def retract(state)
      return unless state.published_revision

      TYPES.each do |type|
        chunk = state.chunks[[state.published_revision, type]]
        subtract(type, chunk[:summary])
      end
    end

    def apply(type, summary, display)
      totals = @totals[type]
      summary.each do |identity, by_location|
        group = totals[identity] ||= { display: nil, locations: {} }
        group[:display] ||= display[identity]
        by_location.each do |location, count|
          group[:locations][location] = group[:locations].fetch(location, 0) + count
        end
      end
    end

    def subtract(type, summary)
      totals = @totals[type]
      summary.each do |identity, by_location|
        group = totals[identity]
        by_location.each do |location, count|
          remaining = group[:locations][location] - count
          if remaining.zero?
            group[:locations].delete(location)
          else
            group[:locations][location] = remaining
          end
        end
        totals.delete(identity) if group[:locations].empty?
      end
    end

    def count_for(type, string, location)
      identity = [string.encoding.name, string.b]
      group = @totals[type][identity]
      return 0 unless group
      group[:locations].fetch(location, 0)
    end

    def build_report(type)
      groups = @totals[type].map do |identity, group|
        locations = group[:locations]
          .map { |location, count| [location, count] }
          .sort_by { |location, count| [-count, location.to_s] }
        [group[:display] || identity[1], identity, locations]
      end

      if @top && groups.size > @top
        groups.sort_by! { |_display, identity, locations| [locations.sum { |_, count| count }, identity] }
        groups = groups.drop(groups.size - @top)
      end

      groups
        .sort_by! do |_display, identity, locations|
          total = locations.sum { |_, count| count }
          [-total, identity]
        end
        .map! { |display, _identity, locations| [display, locations] }
    end
  end
end
