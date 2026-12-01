require 'json'

module RSpecShard
  # Reads per-example runtimes recorded by a previous RSpec run and turns them
  # into per-example weights.
  #
  # Two on-disk shapes are supported:
  #
  #   * The output of RSpec's built-in JSON formatter (an object containing an
  #     "examples" array, each entry having an "id" and a "run_time").
  #   * A compact map of example id => run_time seconds.
  #
  # A timing file is never required: groups with no recorded history fall back
  # to a deterministic default estimate (see +PlanBuilder+).
  class Timing
    # Fallback assumed cost, in seconds, of a single example whose runtime has
    # never been observed. Chosen to be clearly smaller than any real recorded
    # value in the demo suite so that "unknown" work is visible but never
    # dominates genuinely slow, known groups.
    DEFAULT_EXAMPLE_ESTIMATE = 1.0

    attr_reader :example_times

    def initialize(example_times)
      @example_times = example_times
    end

    def self.load(path)
      return new({}) if path.nil? || !File.exist?(path)

      data = JSON.parse(File.read(path))
      times = extract_times(data)
      new(times)
    rescue JSON::ParserError => e
      raise ArgumentError, "Could not parse timing file #{path.inspect}: #{e.message}"
    end

    # Total recorded runtime for the given example ids. Returns +nil+ when the
    # group has no recorded history at all so the caller can distinguish
    # "measured" groups from "estimated" ones.
    def weight_for(example_ids)
      known = example_ids.map { |id| @example_times[id] }.compact
      return nil if known.empty?

      known.inject(0.0, :+)
    end

    def self.extract_times(data)
      if data.is_a?(Hash) && data.key?('examples')
        data['examples'].each_with_object({}) do |entry, hash|
          hash[entry['id']] = entry['run_time'].to_f
        end
      elsif data.is_a?(Hash)
        data.each_with_object({}) do |(id, runtime), hash|
          hash[id] = runtime.to_f
        end
      else
        raise ArgumentError, 'Timing data must be a JSON object or an RSpec JSON report'
      end
    end
  end
end
