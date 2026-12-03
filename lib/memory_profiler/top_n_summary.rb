# frozen_string_literal: true

module MemoryProfiler
  # A transmittable, mergeable summary of grouped statistics from a single
  # sampling run (e.g. one background worker). Carrying grouped stats instead
  # of raw Stat objects keeps payloads small while still allowing a
  # deterministic global top-N merge across workers.
  class TopNSummary
    attr_reader :sample_id, :metric_method, :stats

    # @param sample_id [Object] identity of the sampling part. Summaries with
    #   the same sample_id are considered duplicates of one observation and
    #   are only counted once when merging.
    # @param metric_method [Symbol] the Stat attribute used for grouping.
    # @param stats [Hash] { metric => [memsize, object_count] }
    # @param complete [Boolean] false when stats were truncated to a local
    #   preview and the source can no longer provide the remaining groups.
    def initialize(sample_id, metric_method, stats, complete: true)
      @sample_id = sample_id
      @metric_method = metric_method
      @stats = stats
      @complete = complete
    end

    # Build a summary from a StatHash (or any Hash including TopN).
    # When +max+ is given and there are more groups than +max+, only the
    # locally displayable groups (the union of the top +max+ by memory and
    # by objects) are kept and the summary is marked incomplete.
    def self.collect(sample_id, stat_hash, metric_method, max: nil)
      stats = stat_hash.grouped_stats(metric_method)
      complete = true

      if max && stats.size > max
        by_memory = stats.sort_by { |metric, (memsize, _)| [-memsize, metric] }.first(max).map!(&:first)
        by_objects = stats.sort_by { |metric, (_, count)| [-count, metric] }.first(max).map!(&:first)
        keep = by_memory | by_objects
        stats = stats.select { |metric, _| keep.include?(metric) }
        complete = false
      end

      new(sample_id, metric_method, stats, complete: complete)
    end

    def complete?
      @complete
    end

    # Deterministically merge summaries from multiple workers into a global
    # top-N. Duplicate deliveries of the same sampling part (same sample_id)
    # are counted once, so the merged result never exceeds the observable set
    # of a single computation. Ranking and tie-breaking match TopN#top_n_memory
    # and TopN#top_n_objects exactly.
    #
    # Returns a MergedTopN; check MergedTopN#complete? — it is false when any
    # contributing summary only provided a truncated local preview, meaning
    # the global ranking may be missing evidence.
    def self.merge(summaries, max)
      metric_methods = summaries.map(&:metric_method).uniq
      if metric_methods.size > 1
        raise ArgumentError, "cannot merge summaries grouped by different metrics: #{metric_methods.inspect}"
      end

      seen = {}
      merged = Hash.new { |hash, key| hash[key] = [0, 0] }
      complete = true

      summaries.each do |summary|
        next if seen[summary.sample_id]

        seen[summary.sample_id] = true
        complete &&= summary.complete?

        summary.stats.each do |metric, (memsize, count)|
          entry = merged[metric]
          entry[0] += memsize
          entry[1] += count
        end
      end

      memory = merged.to_a
        .sort_by! { |metric, (memsize, _)| [-memsize, metric] }
        .take(max)
        .map! { |metric, (memsize, _)| { data: metric, count: memsize } }

      objects = merged.to_a
        .sort_by! { |metric, (_, count)| [-count, metric] }
        .take(max)
        .map! { |metric, (_, count)| { data: metric, count: count } }

      MergedTopN.new(memory, objects, complete)
    end
  end

  # The result of merging TopNSummary objects. +memory+ and +objects+ use the
  # same entry shape ({ data:, count: }) as TopN#top_n.
  class MergedTopN
    attr_reader :memory, :objects

    def initialize(memory, objects, complete)
      @memory = memory
      @objects = objects
      @complete = complete
    end

    # True only when every contributing summary carried its full grouped
    # statistics. False means hidden groups may exist and the ranking lacks
    # evidence.
    def complete?
      @complete
    end

    def to_a
      [memory, objects]
    end
  end
end
