# encoding: utf-8

module Benchmark
  module IPS

    # Report contains benchmarking entries.
    # Perform operations like add new entry, run comparison between entries.
    class Report

      # Represents benchmarking code data for Report.
      class Entry
        # Instantiate the Benchmark::IPS::Report::Entry.
        # @param [#to_s] label Label of entry.
        # @param [Integer] us Measured time in microsecond.
        # @param [Integer] iters Iterations.
        # @param [Object] stats Statistics.
        # @param [Integer] cycles Number of Cycles.
        def initialize(label, us, iters, stats, cycles)
          @label = label
          @microseconds = us
          @iterations = iters
          @stats = stats
          @measurement_cycle = cycles
          @show_total_time = false
        end

        # Stable identifier of the measurement round this entry belongs to.
        # Used to make merging the same round twice idempotent.
        # @return [Object] round identifier.
        attr_accessor :round_id

        # Label of entry.
        # @return [String] the label of entry.
        attr_reader :label

        # Measured time in microsecond.
        # @return [Integer] number of microseconds.
        attr_reader :microseconds

        # Number of Iterations.
        # @return [Integer] number of iterations.
        attr_reader :iterations

        # Statistical summary of samples.
        # @return [Object] statisical summary.
        attr_reader :stats

        # LEGACY: Iterations per second.
        # @return [Float] number of iterations per second.
        def ips
          @stats.central_tendency
        end

        # LEGACY: Standard deviation of iteration per second.
        # @return [Float] standard deviation of iteration per second.
        def ips_sd
          @stats.error
        end

        def samples
          @stats ? @stats.samples : nil
        end

        # Whether this entry is the result of merging several measurements.
        # @return [Boolean] false for ordinary, single-round entries.
        def merged?
          false
        end

        # Number of Cycles.
        # @return [Integer] number of cycles.
        attr_reader :measurement_cycle

        # Control if the total time the job took is reported.
        # Typically this value is not significant because it's very
        # close to the expected time, so it's suppressed by default.
        def show_total_time!
          @show_total_time = true
        end

        # Return entry's microseconds in seconds.
        # @return [Float] +@microseconds+ in seconds.
        def seconds
          @microseconds.to_f / 1_000_000.0
        end

        # Return entry's standard deviation of iteration per second in percentage.
        # @return [Float] +@ips_sd+ in percentage.
        def error_percentage
          @stats.error_percentage
        end

        alias_method :runtime, :seconds

        # Return Entry body text with left padding.
        # Body text contains information of iteration per second with
        # percentage of standard deviation, iterations in runtime.
        # @return [String] Left justified body.
        def body
          per_iter = (" (%s/i)" % Helpers.humanize_duration(1_000_000_000 / @stats.central_tendency)).rjust(15)

          case Benchmark::IPS.options[:format]
          when :human
            central_tendency = Helpers.scale(@stats.central_tendency)
            error_percentage = @stats.error_percentage
            left =
              if error_percentage.nil?
                "%s i/s" % [central_tendency]
              elsif error_percentage > 99.9
                "%s (± Inf%%) i/s" % [central_tendency]
              else
                "%s (±%4.1f%%) i/s" % [central_tendency, @stats.error_percentage]
              end.ljust(20)

            iters = Helpers.scale(@iterations)

            if @show_total_time
              left + per_iter + (" - %s in %10.6fs" % [iters, runtime])
            else
              left + per_iter + (" - %s" % iters)
            end
          else
            left =
              if @stats.error_percentage.nil?
                ("%10.1f i/s" % @stats.central_tendency).ljust(20)
              else
                ("%10.1f (±%.1f%%) i/s" % [@stats.central_tendency, @stats.error_percentage]).ljust(20)
              end

            if @show_total_time
              left + per_iter + (" - %10d in %10.6fs" % [@iterations, runtime])
            else
              left + per_iter + (" - %10d" % @iterations)
            end
          end
        end

        # Return header with padding if +@label+ is < length of 20.
        # @return [String] Right justified header (+@label+).
        def header
          @label.to_s.rjust(20)
        end

        # Return string representation of Entry object.
        # @return [String] Header and body.
        def to_s
          "#{header} #{body}"
        end

        # Print entry to current standard output ($stdout).
        def display
          $stdout.puts to_s
        end
      end # End of Entry

      # Raised when measurements built on different sampling definitions
      # (different stats objects) are merged without explicitly opting in to
      # synthesizing only the part that can be explained.
      class IncompatibleStatsError < ArgumentError; end

      # Entry produced by explicitly merging several measurements that share a
      # label. The central value is always recomputed from the total number of
      # iterations and total measured time of the valid rounds.
      class MergedEntry < Entry
        # Valid measurements kept in the merge.
        # @return [Array<Entry>] entries contributing to the totals.
        attr_reader :rounds

        # Measurements excluded from the merge and why.
        # @return [Array<Hash>] excluded round descriptions.
        attr_reader :exclusions

        # Name of the statistical basis used for the merged entry.
        # @return [String] human readable statistical basis.
        attr_reader :stats_basis

        # Merge every measurement of one label.
        # @param label [Object] label shared by the entries.
        # @param entries [Array<Entry>] measurements to merge.
        # @param strict [Boolean] when true, refuse to merge entries whose
        #   stats objects come from different sampling definitions.
        # @return [MergedEntry]
        def self.combine(label, entries, strict: true)
          raise ArgumentError, "no entries given for #{label.inspect}" if entries.empty?

          exclusions = []
          candidates = []

          entries.each do |entry|
            if entry.microseconds.nil? || entry.microseconds.to_i <= 0
              exclusions << excluded_round(entry, "measured no time (zero or invalid microseconds)")
            elsif entry.iterations.nil? || entry.iterations.to_i <= 0
              exclusions << excluded_round(entry, "completed no iterations")
            else
              candidates << entry
            end
          end

          if candidates.empty?
            raise ArgumentError,
              "no valid measurement to merge for #{label.inspect}: " \
              "every round had zero time or zero iterations"
          end

          assign_round_ids! candidates

          seen = {}
          rounds = []
          candidates.each do |entry|
            next if seen.key?(entry.round_id)
            seen[entry.round_id] = true
            rounds << entry
          end

          total_microseconds = rounds.inject(0) { |sum, entry| sum + entry.microseconds.to_i }
          total_iterations = rounds.inject(0) { |sum, entry| sum + entry.iterations.to_i }
          basis_names = rounds.map { |entry| entry.stats.class.name }.uniq

          # A single valid round with no excluded rounds stays an ordinary
          # Entry, so existing single-round reports keep reading unchanged.
          if rounds.size == 1 && exclusions.empty?
            return rounds.first
          end

          stats, basis_name = merged_stats(rounds, basis_names, total_microseconds, total_iterations, strict)
          cycles = rounds.map(&:measurement_cycle).compact

          new(label, total_microseconds, total_iterations, stats, cycles,
              rounds, exclusions, basis_name)
        end

        # @param label [Object] Label of entry.
        # @param us [Integer] Total measured time in microseconds.
        # @param iters [Integer] Total iterations across valid rounds.
        # @param stats [Object] Statistics of the merged measurement.
        # @param cycles [Array<Integer>] per-round cycle counts.
        # @param rounds [Array<Entry>] valid rounds kept in the merge.
        # @param exclusions [Array<Hash>] excluded rounds with reasons.
        # @param stats_basis [String] statistical basis used.
        def initialize(label, us, iters, stats, cycles, rounds, exclusions, stats_basis)
          super(label, us, iters, stats, cycles)
          @rounds = rounds
          @exclusions = exclusions
          @stats_basis = stats_basis
        end

        def merged?
          true
        end

        # Number of valid rounds actually contributing to the totals.
        # @return [Integer]
        def valid_round_count
          @rounds.size
        end

        # Human readable explanation of how the merge was built, including
        # each valid round's original values and every excluded round.
        # @return [String]
        def summary
          lines = []
          lines << "#{header} merged from #{valid_round_count} " \
                   "measurement#{'s' unless valid_round_count == 1}"
          lines << "  statistical basis: #{@stats_basis}"

          @rounds.each do |entry|
            lines << "  #{entry.round_id}: #{entry.iterations} iterations in " \
                     "#{entry.microseconds} us (#{rate(entry)})#{error_part(entry)}"
          end

          @exclusions.each do |exclusion|
            identifier = exclusion[:round_id] || "unidentified round"
            lines << "  excluded #{identifier}: #{exclusion[:reason]} " \
                     "(#{exclusion[:iterations]} iterations, " \
                     "#{exclusion[:microseconds]} us)"
          end

          lines.join("\n")
        end

        def self.excluded_round(entry, reason)
          {
            :round_id => entry.round_id,
            :label => entry.label,
            :microseconds => entry.microseconds,
            :iterations => entry.iterations,
            :reason => reason,
          }
        end
        private_class_method :excluded_round

        def self.assign_round_ids!(entries)
          used = {}
          entries.each { |entry| used[entry.round_id] = true unless entry.round_id.nil? }

          counter = 0
          entries.each do |entry|
            next unless entry.round_id.nil?
            loop do
              counter += 1
              candidate = "round-#{counter}"
              unless used.key?(candidate)
                entry.round_id = candidate
                used[candidate] = true
                break
              end
            end
          end
        end
        private_class_method :assign_round_ids!

        def self.merged_stats(rounds, basis_names, microseconds, iterations, strict)
          samples = rounds.inject([]) { |all, entry| all.concat(entry.samples || []) }

          if basis_names.size == 1 && basis_names.first == Stats::SD.name
            return Stats::SD.new(samples, microseconds, iterations),
                   "standard deviation (samples pooled across rounds)"
          end

          if basis_names.size > 1 && strict
            labels = basis_names.map { |name| basis_label(name) }.join(", ")
            raise IncompatibleStatsError,
              "cannot merge #{rounds.first.label.inspect}: measurements use different " \
              "sampling definitions (#{labels}); pass strict: false to synthesize only " \
              "the rate explainable from total iterations and total measured time"
          end

          basis =
            if basis_names.size == 1
              "#{basis_label(basis_names.first)} (totals pooled; no interval across rounds)"
            else
              "mixed sampling definitions (#{basis_names.map { |name| basis_label(name) }.join(', ')}); " \
              "totals pooled only, no interval"
            end

          return Stats::Pooled.new(samples, microseconds, iterations), basis
        end
        private_class_method :merged_stats

        def self.basis_label(class_name)
          case class_name
          when Stats::SD.name then "standard deviation"
          when Stats::Bootstrap.name then "bootstrap confidence interval"
          when Stats::Pooled.name then "pooled totals without an error interval"
          else class_name || "unknown sampling definition"
          end
        end
        private_class_method :basis_label

        private

        def rate(entry)
          value = Timing::MICROSECONDS_PER_SECOND *
                  (entry.iterations.to_f / entry.microseconds.to_f)
          "%.1f i/s" % value
        end

        def error_part(entry)
          percentage = entry.stats && entry.stats.error_percentage
          percentage.nil? ? "" : " (±%.1f%%)" % percentage
        end
      end # End of MergedEntry

      # class Report

      # Entry to represent each benchmarked code in Report.
      # @return [Array<Report::Entry>] Entries in Report.
      attr_reader :entries

      # Instantiate the Report.
      def initialize
        @entries = []
        @data = nil
      end

      # Add entry to report.
      # @param label [String] Entry label.
      # @param microseconds [Integer] Measured time in microsecond.
      # @param iters [Integer] Iterations.
      # @param stats [Object] Statistical results.
      # @param measurement_cycle [Integer] Number of cycles.
      # @return [Report::Entry] Last added entry.
      def add_entry label, microseconds, iters, stats, measurement_cycle
        entry = Entry.new(label, microseconds, iters, stats, measurement_cycle)
        add_entry_object entry
      end

      # Add an already built entry to the report. Ordinary reports keep the
      # historical behavior: when a label is reused, the last result wins.
      # @param entry [Report::Entry] entry to add.
      # @param retain [Boolean] when true, keep earlier entries sharing the
      #   label so they can later be merged explicitly with #merge_entries!.
      # @return [Report::Entry] the added entry.
      def add_entry_object(entry, retain: false)
        @entries.delete_if { |e| e.label == entry.label } unless retain
        @entries << entry
        entry
      end

      # Keep all measurements, including repeated labels, instead of keeping
      # only the last result. Call #merge_entries! afterwards to turn rounds
      # sharing a label into Report::MergedEntry objects.
      # @param entry [Report::Entry] entry to retain.
      # @return [Report::Entry] the retained entry.
      def retain_entry(entry)
        add_entry_object(entry, retain: true)
      end

      # Merge entries sharing a label in place. Labels measured only once keep
      # their ordinary Report::Entry, including all of their original fields.
      # @param strict [Boolean] when true, refuse to merge measurements whose
      #   stats use different sampling definitions (the default). Pass false
      #   to synthesize only the rate explainable from the totals.
      # @return [Report] self, with reused labels merged.
      def merge_entries!(strict: true)
        grouped = @entries.group_by(&:label)
        merged_entries = grouped.map do |label, group|
          MergedEntry.combine(label, group, strict: strict)
        end
        @entries = merged_entries
        @data = nil
        self
      end

      # Explicitly merge all entries sharing a label instead of dropping the
      # older measurements. The ordinary Report behavior of keeping only the
      # last result for a label is left untouched; this method returns a new
      # Report whose reused labels became Report::MergedEntry objects.
      # @param strict [Boolean] when true, refuse to merge measurements whose
      #   stats use different sampling definitions (the default). Pass false
      #   to synthesize only the rate explainable from the totals.
      # @return [Report] new report containing merged and untouched entries.
      def merge_entries(strict: true)
        merged = Report.new

        grouped = @entries.group_by(&:label)

        @entries.each do |entry|
          next unless entry.equal?(grouped[entry.label].first)

          group = grouped[entry.label]
          merged.add_entry_object(MergedEntry.combine(entry.label, group, strict: strict))
        end

        merged
      end

      # Explain which statistical basis applies to each entry, including the
      # valid rounds, excluded rounds and per-round original values of merged
      # entries.
      # @return [String]
      def merge_summary
        @entries.map do |entry|
          if entry.merged?
            entry.summary
          else
            "#{entry.header} single measurement, statistical basis: " \
            "#{entry.stats.class.name}"
          end
        end.join("\n")
      end

      # Entries data in array for generate json.
      # An ordinary entry is a hash, consists of:
      #   name:   Entry#label
      #   ips:    Entry#ips
      #   stddev: Entry#ips_sd
      #   microseconds: Entry#microseconds
      #   iterations:   Entry#iterations
      #   cycles:       Entry#measurement_cycles
      # @return [Array<Hash<Symbol,String|Float|Integer>] Array of hashes
      def data
        @data ||= @entries.collect do |entry|
          if entry.merged?
            {
              :name => entry.label,
              :merged => true,
              :central_tendency => entry.stats.central_tendency,
              :ips => entry.stats.central_tendency, # for backwards compatibility
              :error => entry.stats.error,
              :stddev => entry.stats.error, # for backwards compatibility
              :microseconds => entry.microseconds,
              :iterations => entry.iterations,
              :cycles => entry.measurement_cycle,
              :stats_basis => entry.stats_basis,
              :samples => entry.samples,
              :rounds => entry.rounds.map { |round| round_data(round) },
              :exclusions => entry.exclusions,
            }
          else
            {
            :name => entry.label,
            :central_tendency =>  entry.stats.central_tendency,
            :ips =>  entry.stats.central_tendency, # for backwards compatibility
            :error => entry.stats.error,
            :stddev => entry.stats.error, # for backwards compatibility
            :microseconds => entry.microseconds,
            :iterations => entry.iterations,
            :cycles => entry.measurement_cycle,
            }.merge(entry.round_id.nil? ? {} : { :round_id => entry.round_id })
          end
        end
      end

      # Reconstruct a Report from data previously produced by #data (or the
      # JSON generated by #generate_json). Merged entries keep their rounds
      # and exclusions, so the totals stay checkable after an export/import.
      # @param hashes [Array<Hash>] serialized report entries.
      # @return [Report]
      def self.from_data(hashes)
        report = Report.new
        @import_sequence = (@import_sequence || 0) + 1
        import_token = "imported-#{Process.pid}-#{@import_sequence}"
        round_counter = 0

        hashes.each do |raw|
          hash = symbolize_keys(raw)
          label = hash[:name]

          if hash.key?(:item) # format written by Job#save_held_results
            label = hash[:item]
            stats = build_imported_stats(Stats::SD.name, hash[:samples],
                                         hash[:measured_us], hash[:iter])
            entry = Entry.new(label, hash[:measured_us], hash[:iter],
                              stats, hash[:cycles])
            entry.round_id = hash[:round_id] || "#{import_token}-#{round_counter += 1}"
            report.add_entry_object(entry)
          elsif hash[:merged]
            rounds = (hash[:rounds] || []).map do |round_hash|
              build_round_entry(label, round_hash)
            end
            exclusions = (hash[:exclusions] || []).map { |ex| symbolize_keys(ex) }
            stats = build_imported_stats(hash[:stats_basis], hash[:samples],
                                         hash[:microseconds], hash[:iterations])
            entry = MergedEntry.new(label, hash[:microseconds], hash[:iterations],
                                    stats, hash[:cycles], rounds, exclusions,
                                    hash[:stats_basis])
            report.add_entry_object(entry)
          else
            stats = build_imported_stats(hash[:stats_basis], hash[:samples],
                                         hash[:microseconds], hash[:iterations])
            entry = Entry.new(label, hash[:microseconds], hash[:iterations],
                              stats, hash[:cycles])
            entry.round_id = hash[:round_id] || "#{import_token}-#{round_counter += 1}"
            report.add_entry_object(entry)
          end
        end

        report
      end

      # Reconstruct a Report from a JSON document generated by #generate_json.
      # @param json [String, IO] JSON text or an object responding to #read.
      # @return [Report]
      def self.from_json(json)
        require "json"
        text = json.respond_to?(:read) ? json.read : json
        from_data(JSON.parse(text))
      end

      # Run comparison of entries.
      def run_comparison(order)
        Benchmark.compare(*@entries, order: order)
      end

      # Generate json from Report#data to given path.
      # @param path [String] path to generate json.
      def generate_json(path)
        require "json"
        if path.respond_to?(:write) # STDOUT
          path.write JSON.pretty_generate(data)
        else
          File.open path, "w" do |f|
            f.write JSON.pretty_generate(data)
          end
        end
      end

      private

      def round_data(entry)
        {
          :round_id => entry.round_id,
          :name => entry.label,
          :central_tendency => entry.stats ? entry.stats.central_tendency : nil,
          :ips => entry.stats ? entry.stats.central_tendency : nil,
          :error => entry.stats ? entry.stats.error : nil,
          :stddev => entry.stats ? entry.stats.error : nil,
          :samples => entry.samples,
          :microseconds => entry.microseconds,
          :iterations => entry.iterations,
          :cycles => entry.measurement_cycle,
          :stats_basis => entry.stats ? entry.stats.class.name : nil,
        }
      end

      def self.build_round_entry(label, raw)
        hash = symbolize_keys(raw)
        stats = build_imported_stats(hash[:stats_basis], hash[:samples],
                                     hash[:microseconds], hash[:iterations])
        entry = Entry.new(label, hash[:microseconds], hash[:iterations],
                          stats, hash[:cycles])
        entry.round_id = hash[:round_id]
        entry
      end
      private_class_method :build_round_entry

      def self.build_imported_stats(basis, samples, measured_us, iterations)
        samples ||= []

        if basis == Stats::SD.name
          Stats::SD.new(samples, measured_us, iterations)
        elsif basis == Stats::Pooled.name
          Stats::Pooled.new(samples, measured_us, iterations)
        elsif basis && basis.start_with?("standard deviation")
          Stats::SD.new(samples, measured_us, iterations)
        else
          Stats::Pooled.new(samples, measured_us, iterations)
        end
      end
      private_class_method :build_imported_stats

      def self.symbolize_keys(hash)
        result = {}
        hash.each do |key, value|
          result[key.to_sym] = value.is_a?(Hash) ? symbolize_keys(value) : value
        end
        result
      end
      private_class_method :symbolize_keys
    end
  end
end
