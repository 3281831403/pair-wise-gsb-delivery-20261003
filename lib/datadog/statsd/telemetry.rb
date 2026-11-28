# frozen_string_literal: true
require 'time'

module Datadog
  class Statsd
    class Telemetry
      # Counters describing the data produced by the client. They are the ones
      # serialized in the telemetry report.
      BUSINESS_COUNTERS = [
        :metrics,
        :events,
        :service_checks,
        :bytes_sent,
        :bytes_dropped,
        :bytes_dropped_queue,
        :bytes_dropped_writer,
        :packets_sent,
        :packets_dropped,
        :packets_dropped_queue,
        :packets_dropped_writer,
      ].freeze

      # Same counters as instance variables, precomputed so the report path
      # does not build symbols.
      BUSINESS_IVARS = BUSINESS_COUNTERS.map { |counter| :"@#{counter}" }.freeze

      # Telemetry-only delivery counters. They are deliberately NOT serialized
      # inside the telemetry report. Counting the telemetry reports' own
      # failures in the regular dropped_* counters would make a failed report
      # advertise a failure count that the next report carries; if that one
      # failed too the count would grow again, and so on. The more telemetry
      # fails, the bigger the same telemetry becomes: a self-sustaining
      # recursion. Keeping these in their own namespace lets telemetry delivery
      # be observed separately, without that feedback loop.
      attr_reader :telemetry_packets_sent
      attr_reader :telemetry_bytes_sent
      attr_reader :telemetry_packets_dropped
      attr_reader :telemetry_bytes_dropped

      # Delivery status of the last telemetry report itself.
      #
      #   :unknown - no telemetry report has been attempted yet
      #   :sent    - the last telemetry report was written successfully
      #   :dropped - the last telemetry report could not be written
      attr_reader :last_send_status

      # Rough estimation of maximum telemetry message size without tags
      MAX_TELEMETRY_MESSAGE_SIZE_WT_TAGS = 50 # bytes

      def initialize(flush_interval, container_id, external_data, cardinality, global_tags: [], transport_type: :udp)
        @flush_interval = flush_interval
        @global_tags = global_tags
        @transport_type = transport_type

        # Data from reports that could not be delivered. Kept until a report is
        # actually written, so the next successful report restores the real
        # business volume observed during the outage. Reused array: the report
        # path stays allocation-free.
        @undelivered_snapshot = Array.new(BUSINESS_COUNTERS.size, 0)
        # Whether new business data was recorded since the last report was
        # produced. Prevents re-emitting the same telemetry while the previous
        # attempt failed and nothing new happened.
        @recorded_since_report = false
        @last_report_failed = false
        # True between producing a report and learning its outcome. Prevents
        # enqueueing the very same report twice (e.g. a periodic tick flush
        # followed by an explicit flush) while the first one is still on its
        # way.
        @report_in_flight = false

        @telemetry_packets_sent = 0
        @telemetry_bytes_sent = 0
        @telemetry_packets_dropped = 0
        @telemetry_bytes_dropped = 0
        @last_send_status = :unknown

        reset

        # TODO: Karim: I don't know why but telemetry tags are serialized
        # before global tags so by refactoring this, I am keeping the same behavior
        @serialized_tags = Serialization::TagSerializer.new(
          client: 'ruby',
          client_version: VERSION,
          client_transport: transport_type,
        ).format(global_tags)

        @serialized_fields = Serialization::FieldSerializer.new(
          container_id,
          external_data
        ).format(cardinality)
      end

      def would_fit_in?(max_buffer_payload_size)
        MAX_TELEMETRY_MESSAGE_SIZE_WT_TAGS + serialized_tags.size + serialized_fields.size < max_buffer_payload_size
      end

      # A counter reads as "current live data + data whose report was not
      # delivered yet". While telemetry cannot be sent, the volume it carries
      # stays observable instead of looking like it disappeared.
      BUSINESS_COUNTERS.each_with_index do |counter, index|
        define_method(counter) do
          instance_variable_get(BUSINESS_IVARS[index]) + @undelivered_snapshot[index]
        end
      end

      # Whether a produced report is still waiting for its delivery outcome.
      def report_in_flight?
        @report_in_flight
      end

      def reset
        @metrics = 0
        @events = 0
        @service_checks = 0
        @bytes_sent = 0
        @bytes_dropped = 0
        @bytes_dropped_queue = 0
        @bytes_dropped_writer = 0
        @packets_sent = 0
        @packets_dropped = 0
        @packets_dropped_queue = 0
        @packets_dropped_writer = 0

        # Data waiting to be re-reported no longer describes this stream (fresh
        # start, fork, ...): drop it.
        @undelivered_snapshot.fill(0)
        @recorded_since_report = false
        @last_report_failed = false
        @report_in_flight = false

        @next_flush_time = now_in_s + @flush_interval
      end

      # Re-arms the flush timer without touching any counter or undelivered
      # data. Used after producing a report so a failed report is retried at
      # the next flush time, not for every following business message.
      def reschedule_flush
        @next_flush_time = now_in_s + @flush_interval
      end

      # Serializes the telemetry report for the current state. Reading is
      # side-effect free: it reports the live counters plus the data still
      # waiting for delivery, and can be called repeatedly.
      def flush
        serialize_report
      end

      # Produces the report to enqueue, or nil when nothing should be sent
      # right now.
      #
      # Guards handled here:
      #
      # * a report already in flight is not produced again (a periodic tick
      #   flush followed by an explicit flush would otherwise enqueue the same
      #   report twice);
      # * if the previous report failed and no new data was recorded since,
      #   nothing is produced: re-emitting the same telemetry on every attempt
      #   would make it grow with the number of failures.
      #
      # The live counters are folded into the undelivered snapshot, so data
      # arriving after this point is not part of the report and is not lost
      # when the report is acknowledged. The snapshot is only cleared once the
      # report has actually been written.
      def prepare_report
        return nil if @report_in_flight
        return nil if @last_report_failed && !@recorded_since_report

        merge_live_into_undelivered
        @recorded_since_report = false
        @report_in_flight = true

        serialize_report
      end

      # Confirms the last report was written successfully.
      #
      # The reported data is released so it is not reported twice; the report's
      # own size is then counted like any other write, meaning it becomes part
      # of the next report (long-standing behavior: a constant amount, not a
      # growing one).
      def report_sent(bytes: 0, packets: 0)
        @telemetry_packets_sent += packets
        @telemetry_bytes_sent += bytes
        @last_send_status = :sent
        @last_report_failed = false
        @report_in_flight = false

        # Only the data that was in the report is released. Anything recorded
        # after the report was produced is still in the live counters and
        # belongs to the next report.
        @undelivered_snapshot.fill(0)

        @bytes_sent += bytes
        @packets_sent += packets
      end

      # Called when the last report could not be written.
      #
      # The reported data is kept in the undelivered snapshot so the next
      # successful report still restores the real volume. Only telemetry-only
      # counters are bumped: the business counters are left untouched, so
      # telemetry failures never feed back into the report and never lose real
      # business counts. The flush timer is re-armed so the report is retried
      # later rather than regenerated for every following business message.
      def report_dropped(bytes: 0, packets: 0)
        @telemetry_packets_dropped += packets
        @telemetry_bytes_dropped += bytes
        @last_send_status = :dropped
        @last_report_failed = true
        @recorded_since_report = false
        @report_in_flight = false

        reschedule_flush
      end

      def sent(metrics: 0, events: 0, service_checks: 0, bytes: 0, packets: 0)
        @metrics += metrics
        @events += events
        @service_checks += service_checks

        @bytes_sent += bytes
        @packets_sent += packets
        @recorded_since_report = true
      end

      def dropped_queue(bytes: 0, packets: 0)
        @bytes_dropped += bytes
        @bytes_dropped_queue += bytes
        @packets_dropped += packets
        @packets_dropped_queue += packets
        @recorded_since_report = true
      end

      def dropped_writer(bytes: 0, packets: 0)
        @bytes_dropped += bytes
        @bytes_dropped_writer += bytes
        @packets_dropped += packets
        @packets_dropped_writer += packets
        @recorded_since_report = true
      end

      def should_flush?
        @next_flush_time < now_in_s
      end

      private
      attr_reader :serialized_tags
      attr_reader :serialized_fields

      # Serializes live + undelivered counters. The order matches
      # BUSINESS_COUNTERS.
      def serialize_report
        undelivered = @undelivered_snapshot
        [
          sprintf(pattern, 'metrics', @metrics + undelivered[0]),
          sprintf(pattern, 'events', @events + undelivered[1]),
          sprintf(pattern, 'service_checks', @service_checks + undelivered[2]),
          sprintf(pattern, 'bytes_sent', @bytes_sent + undelivered[3]),
          sprintf(pattern, 'bytes_dropped', @bytes_dropped + undelivered[4]),
          sprintf(pattern, 'bytes_dropped_queue', @bytes_dropped_queue + undelivered[5]),
          sprintf(pattern, 'bytes_dropped_writer', @bytes_dropped_writer + undelivered[6]),
          sprintf(pattern, 'packets_sent', @packets_sent + undelivered[7]),
          sprintf(pattern, 'packets_dropped', @packets_dropped + undelivered[8]),
          sprintf(pattern, 'packets_dropped_queue', @packets_dropped_queue + undelivered[9]),
          sprintf(pattern, 'packets_dropped_writer', @packets_dropped_writer + undelivered[10]),
        ]
      end

      # A report is being produced: fold live counters into the undelivered
      # snapshot (the data the report will carry) and clear the live ones so
      # newer data accumulates separately.
      def merge_live_into_undelivered
        BUSINESS_IVARS.each_with_index do |ivar, index|
          value = instance_variable_get(ivar)
          next if value == 0

          @undelivered_snapshot[index] += value
          instance_variable_set(ivar, 0)
        end
      end

      def pattern
        @pattern ||= "datadog.dogstatsd.client.%s:%d|#{COUNTER_TYPE}|##{serialized_tags}#{serialized_fields}"
      end

      if Kernel.const_defined?('Process') && Process.respond_to?(:clock_gettime)
        def now_in_s
          Process.clock_gettime(Process::CLOCK_MONOTONIC, :second)
        end
      else
        def now_in_s
          Time.now.to_i
        end
      end
    end
  end
end