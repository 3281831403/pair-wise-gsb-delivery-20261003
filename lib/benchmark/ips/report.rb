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
          @stats.samples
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
              if error_percentage > 99.9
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
            left = ("%10.1f (±%.1f%%) i/s" % [@stats.central_tendency, @stats.error_percentage]).ljust(20)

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

      # A fixed, read-only view of the entries of one published version.
      # Labels, stats and comparison basis are frozen to the version that
      # was active when the snapshot was taken; later publishes never leak
      # into it. Snapshots hold no locks, so formatting and writing output
      # from a snapshot never blocks publishers.
      class Snapshot
        # Number of the published version this snapshot pins.
        # @return [Integer] version number.
        attr_reader :version

        def initialize(entries, version) # :nodoc:
          @entries = entries.dup.freeze
          @version = version
        end

        # Entries of this version, in publication order.
        # @return [Array<Report::Entry>] frozen entries.
        attr_reader :entries

        # Entries data in array for generate json.
        # A fresh array of fresh hashes is built on every call, so callers
        # mutating the result can never pollute this or any other version.
        # @return [Array<Hash<Symbol,String|Float|Integer>] Array of hashes
        def data
          @entries.collect do |entry|
            {
              :name => entry.label,
              :central_tendency =>  entry.stats.central_tendency,
              :ips =>  entry.stats.central_tendency, # for backwards compatibility
              :error => entry.stats.error,
              :stddev => entry.stats.error, # for backwards compatibility
              :microseconds => entry.microseconds,
              :iterations => entry.iterations,
              :cycles => entry.measurement_cycle,
            }
          end
        end

        # Run comparison of this version's entries.
        def run_comparison(order)
          Benchmark.compare(*@entries, order: order)
        end

        # Generate json from this snapshot's data to given path.
        # @param path [String] path to generate json.
        def generate_json(path)
          require "json"
          json = JSON.pretty_generate(data)
          if path.respond_to?(:write) # STDOUT
            path.write json
          else
            File.open path, "w" do |f|
              f.write json
            end
          end
        end
      end

      # Collects measurements for one atomic Report#publish.
      class Batch
        # A measurement whose stats are only resolved while the batch is
        # being prepared. Stats may be given as a callable, in which case it
        # is called during preparation; if it raises, the whole batch is
        # discarded and the previously active version stays valid.
        class PendingMeasurement
          def initialize(label, microseconds, iterations, stats, measurement_cycle)
            @label = label
            @microseconds = microseconds
            @iterations = iterations
            @stats = stats
            @measurement_cycle = measurement_cycle
          end

          def to_entry
            stats = @stats.respond_to?(:call) ? @stats.call : @stats
            Entry.new(@label, @microseconds, @iterations, stats, @measurement_cycle)
          end
        end

        def initialize # :nodoc:
          @pending = []
        end

        # Queue a measurement for the batch. Same arguments as
        # Report#add_entry; +stats+ may be a callable resolved lazily while
        # the batch is prepared.
        # @return [Batch] self, for chaining.
        def add(label, microseconds, iterations, stats, measurement_cycle)
          @pending << PendingMeasurement.new(label, microseconds, iterations, stats, measurement_cycle)
          self
        end

        # Queue a ready-made Report::Entry for the batch.
        # @return [Batch] self, for chaining.
        def <<(entry)
          @pending << entry
          self
        end

        # Resolve all queued measurements into entries. Raises if any
        # measurement fails to prepare.
        # @return [Array<Report::Entry>] prepared entries.
        def prepare
          @pending.map do |measurement|
            measurement.respond_to?(:to_entry) ? measurement.to_entry : measurement
          end
        end
      end

      # class Report

      # Entry to represent each benchmarked code in Report.
      # @return [Array<Report::Entry>] Entries in Report.
      attr_reader :entries

      # Instantiate the Report.
      def initialize
        @entries = []
        @version = 0
        @lock = Mutex.new
      end

      # Number of the currently active version. Bumped by every successful
      # publish (and by every legacy add_entry); left untouched when a batch
      # fails to prepare.
      # @return [Integer] version number.
      def version
        @lock.synchronize { @version }
      end

      # Pin the currently active version for consistent reads.
      # @return [Report::Snapshot] fixed view of the active version.
      def snapshot
        entries, version = @lock.synchronize { [@entries, @version] }
        Snapshot.new(entries, version)
      end

      # Publish a batch of measurements as one atomic version. Queued
      # measurements replace same-labelled entries and append new ones, in
      # the order they were added. The active version only switches once the
      # whole batch prepared successfully; if any measurement raises while
      # being prepared, the previous version and its number stay valid.
      # External formatting or writing by consumers is never part of the
      # publish transaction.
      # @yield [Batch] collector for the batch's measurements.
      # @return [Report::Snapshot] snapshot of the newly active version.
      def publish
        batch = Batch.new
        yield batch
        prepared = batch.prepare

        new_entries = @entries.dup
        prepared.each do |entry|
          new_entries.delete_if { |e| e.label == entry.label }
          new_entries << entry
        end
        swap!(new_entries)

        snapshot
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
        new_entries = @entries.dup
        new_entries.delete_if { |e| e.label == label }
        new_entries << entry
        swap!(new_entries)
        entry
      end

      # Entries data in array for generate json.
      # Each entry is a hash, consists of:
      #   name:   Entry#label
      #   ips:    Entry#ips
      #   stddev: Entry#ips_sd
      #   microseconds: Entry#microseconds
      #   iterations:   Entry#iterations
      #   cycles:       Entry#measurement_cycles
      # Reads the currently active version and returns a fresh array of
      # fresh hashes on every call, so callers mutating the result can
      # never pollute any version.
      # @return [Array<Hash<Symbol,String|Float|Integer>] Array of hashes
      def data
        snapshot.data
      end

      # Run comparison of entries.
      def run_comparison(order)
        Benchmark.compare(*@entries, order: order)
      end

      # Generate json from Report#data to given path.
      # @param path [String] path to generate json.
      def generate_json(path)
        snapshot.generate_json(path)
      end

      private

      # Atomically switch the active version. Only the reference swap and
      # the version bump happen inside the lock, so slow consumers never
      # extend the publish transaction.
      def swap!(new_entries)
        @lock.synchronize do
          @entries = new_entries
          @version += 1
        end
      end
    end
  end
end
