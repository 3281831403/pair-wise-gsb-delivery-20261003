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
        # @param [Hash] opts Optional windowing / status metadata.
        # @option opts [Symbol] :status How measurement ended
        #   (:fixed_time, :converged, :max_windows, :interrupted).
        # @option opts [Array<Benchmark::IPS::Job::Window>] :windows Settled windows.
        # @option opts [Integer] :no_progress_windows Clock-frozen window attempts.
        # @option opts [Benchmark::IPS::Job::Window] :in_flight_window
        #   A window that was started but never settled.
        def initialize(label, us, iters, stats, cycles, opts = {})
          @label = label
          @microseconds = us
          @iterations = iters
          @stats = stats
          @measurement_cycle = cycles
          @show_total_time = false
          @status = opts[:status] || :fixed_time
          @windows = opts[:windows] || []
          @no_progress_windows = opts[:no_progress_windows] || 0
          @in_flight_window = opts[:in_flight_window]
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

        # How the measurement ended.
        # :fixed_time    - the legacy fixed-duration run finished normally.
        # :converged     - precision target reached, measurement stopped early.
        # :max_windows   - window budget exhausted without reaching precision.
        # :interrupted   - an in-flight window never settled (partial report).
        # @return [Symbol]
        attr_reader :status

        # Settled measurement windows. Each window is one precision
        # observation regardless of how many batches it contained.
        # @return [Array<Benchmark::IPS::Job::Window>]
        attr_reader :windows

        # Number of window attempts during which the clock did not advance.
        # These consume budget but are never valid precision observations.
        # @return [Integer]
        attr_accessor :no_progress_windows

        # A window that started but never settled, if the report is partial.
        # @return [Benchmark::IPS::Job::Window, nil]
        attr_accessor :in_flight_window

        # Windows whose clock advanced, i.e. the valid precision observations.
        # @return [Array<Benchmark::IPS::Job::Window>]
        def valid_windows
          @windows.select(&:progressed?)
        end

        # One rate observation per settled valid window.
        # @return [Array<Float>] iterations per second of each valid window.
        def window_rates
          valid_windows.map(&:rate)
        end

        # Total window attempts, settled or clock-frozen.
        # @return [Integer]
        def window_attempts
          @windows.size + @no_progress_windows
        end

        # Mark the entry as having an unsettled in-flight window.
        # @param window [Benchmark::IPS::Job::Window] the partial window.
        def interrupt!(window = nil)
          @in_flight_window = window
          @status = :interrupted
        end

        # Human-readable explanation of how the measurement ended.
        # @return [String, nil]
        def status_note
          case @status
          when :converged
            "precision reached after %d valid window(s)" % valid_windows.size
          when :max_windows
            "window budget (%d) exhausted without reaching precision" % window_attempts
          when :interrupted
            if @in_flight_window
              "interrupted: window %d did not finish; %d window(s) settled" %
                [@in_flight_window.index, @windows.size]
            else
              "interrupted: %d window(s) settled" % @windows.size
            end
          end
        end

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
      # @param opts [Hash] Windowing / status metadata.
      # @return [Report::Entry] Last added entry.
      def add_entry label, microseconds, iters, stats, measurement_cycle, opts = {}
        entry = Entry.new(label, microseconds, iters, stats, measurement_cycle, opts)
        @entries.delete_if { |e| e.label == label }
        @entries << entry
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
      # @return [Array<Hash<Symbol,String|Float|Integer>] Array of hashes
      def data
        @data ||= @entries.collect do |entry|
          {
            :name => entry.label,
            :central_tendency =>  entry.stats.central_tendency,
            :ips =>  entry.stats.central_tendency, # for backwards compatibility
            :error => entry.stats.error,
            :stddev => entry.stats.error, # for backwards compatibility
            :microseconds => entry.microseconds,
            :iterations => entry.iterations,
            :cycles => entry.measurement_cycle,
            :status => entry.status,
            :windows => entry.windows.map(&:to_h),
            :valid_windows => entry.valid_windows.size,
            :no_progress_windows => entry.no_progress_windows,
            :in_flight_window => entry.in_flight_window && entry.in_flight_window.to_h,
          }
        end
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
    end
  end
end
