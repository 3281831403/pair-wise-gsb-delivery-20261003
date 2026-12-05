module Benchmark
  module IPS
    class Job
      # Tracks paired measurement rounds.
      #
      # In paired mode every item is measured once per round and the
      # execution order of the items rotates from round to round, so
      # samples taken in the same round saw the same background load.
      # Only complete rounds (every item measured) form pairs.
      class PairedRun
        # A single measurement round: every item measured once, in a
        # deterministic order derived from the round number.
        class Round
          # Round number, assigned when the round starts and never
          # renumbered, even if the round stays incomplete.
          attr_reader :number

          # Labels in execution order for this round.
          attr_reader :order

          def initialize(number, order)
            @number = number
            @order = order
            @results = {}
            order.each { |label| @results[label] = { :status => :pending } }
          end

          # Record a successful measurement of +label+ in this round.
          def record(label, ips, microseconds, cycles)
            @results[label] = {
              :status => :measured,
              :ips => ips,
              :microseconds => microseconds,
              :cycles => cycles,
            }
          end

          # Record that measuring +label+ raised +error+.
          def record_error(label, error)
            @results[label] = { :status => :error, :error => error }
          end

          # Status of +label+ in this round: :pending, :measured or :error.
          def status(label)
            @results.fetch(label) { { :status => :unknown } }[:status]
          end

          def ips(label)
            @results[label][:ips]
          end

          def microseconds(label)
            @results[label][:microseconds]
          end

          def cycles(label)
            @results[label][:cycles]
          end

          def error(label)
            @results[label][:error]
          end

          # True when every item was measured in this round.
          def complete?
            @results.values.all? { |result| result[:status] == :measured }
          end
        end

        # Labels of the measured items, in declared order.
        attr_reader :labels

        # Rotation strategy, :alternate or :fixed.
        attr_reader :order_strategy

        def initialize(labels, order_strategy=:alternate)
          unless [:alternate, :fixed].include?(order_strategy)
            raise ArgumentError, "unknown paired order strategy: #{order_strategy.inspect}"
          end

          @labels = labels
          @order_strategy = order_strategy
          @rounds = {}
        end

        # Deterministic execution order for round +number+.
        # :alternate rotates the declared order by one per round,
        # :fixed keeps the declared order for every round.
        def order_for(number)
          return [] if @labels.empty?

          case @order_strategy
          when :fixed
            @labels.dup
          else
            @labels.rotate(number % @labels.size)
          end
        end

        # Start a round. Starting an already used number resets that
        # round in place instead of appending a new one, so a
        # re-executed round is never mistaken for a new pair.
        def start_round(number)
          round = Round.new(number, order_for(number))
          @rounds[number] = round
          round
        end

        def round(number)
          @rounds[number]
        end

        # All started rounds, including incomplete ones, ordered by
        # round number. Incomplete rounds are never dropped or
        # renumbered.
        def rounds
          @rounds.keys.sort.map { |number| @rounds[number] }
        end

        # Rounds where every item was measured; only these form pairs.
        def complete_rounds
          rounds.select(&:complete?)
        end

        # Exportable list of measured samples for +label+, each tagged
        # with its round number and whether the round formed a pair.
        def samples_for(label)
          rounds.each_with_object([]) do |round, samples|
            next unless round.status(label) == :measured
            samples << {
              :round => round.number,
              :ips => round.ips(label),
              :paired => round.complete?,
            }
          end
        end
      end
    end
  end
end
