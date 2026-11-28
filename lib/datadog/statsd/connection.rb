# frozen_string_literal: true

module Datadog
  class Statsd
    class Connection
      def initialize(telemetry: nil, logger: nil)
        @telemetry = telemetry
        @logger = logger
      end

      def reset_telemetry
        telemetry.reset if telemetry
      end

      # not thread safe: `Sender` instances that use this are required to properly synchronize or sequence calls to this method
      def write(payload)
        logger.debug { "Statsd: #{payload}" } if logger

        send_message(payload)

        telemetry.sent(packets: 1, bytes: payload.length) if telemetry

        true
      rescue StandardError => boom
        # Try once to reconnect if the socket has been closed
        retries ||= 1
        if retries <= 1 &&
          (boom.is_a?(Errno::ENOTCONN) or
           boom.is_a?(Errno::ECONNREFUSED) or
           boom.is_a?(IOError) && boom.message =~ /closed stream/i)
          retries += 1
          begin
            close
            connect
            retry
          rescue StandardError => e
            boom = e
          end
        end

        telemetry.dropped_writer(packets: 1, bytes: payload.length) if telemetry
        logger.error { "Statsd: #{boom.class} #{boom}" } if logger
        nil
      end

      # Writes a payload containing a telemetry report.
      #
      # The delivery outcome of the report is accounted apart from the business
      # counters:
      #
      # * on success it counts like any other write (long-standing behavior:
      #   the report's own size is a constant part of the next report);
      # * on failure it is NOT counted as a business drop. Doing so would make
      #   the next report advertise a drop count, whose own report could fail
      #   again and grow the count further. The more telemetry fails, the
      #   bigger the same telemetry would become, forever. Telemetry failures go
      #   to telemetry-only counters and {Telemetry#last_send_status} instead,
      #   and the undelivered counters stay pending for the next report.
      #
      # +business_payload+ holds the business metrics that shared the payload.
      # They are re-sent alone when the report is rejected, so an endpoint
      # refusing telemetry never costs real business data.
      #
      # not thread safe: same constraints as {#write}.
      def write_telemetry(payload, business_payload: nil)
        logger.debug { "Statsd: #{payload}" } if logger

        send_message(payload)

        telemetry.report_sent(packets: 1, bytes: payload.length) if telemetry

        true
      rescue StandardError => boom
        # Try once to reconnect if the socket has been closed
        retries ||= 1
        if retries <= 1 &&
          (boom.is_a?(Errno::ENOTCONN) or
           boom.is_a?(Errno::ECONNREFUSED) or
           boom.is_a?(IOError) && boom.message =~ /closed stream/i)
          retries += 1
          begin
            close
            connect
            retry
          rescue StandardError => e
            boom = e
          end
        end

        resend_business_payload(business_payload)

        telemetry.report_dropped(packets: 1, bytes: payload.length) if telemetry
        logger.error { "Statsd: #{boom.class} #{boom}" } if logger
        nil
      end

      private

      attr_reader :telemetry
      attr_reader :logger

      def connect
        raise 'Should be implemented by subclass'
      end

      def close
        raise 'Should be implemented by subclass'
      end

      # The business metrics that shared a rejected telemetry payload have not
      # been written. Send them alone so they are neither lost nor accounted as
      # dropped because of a telemetry-specific failure.
      #
      # The resend is NOT counted as new business volume: those metrics were
      # already counted when the caller submitted them. Counting the resend
      # again would make a telemetry failure generate new reportable data, and
      # that data would in turn trigger another telemetry report: the exact
      # recursion this change is meant to avoid.
      def resend_business_payload(business_payload)
        return if business_payload.nil? || business_payload.empty?

        send_message(business_payload)
      rescue StandardError => boom
        telemetry.dropped_writer(packets: 1, bytes: business_payload.length) if telemetry
        logger.error { "Statsd: #{boom.class} #{boom}" } if logger
      end
    end
  end
end