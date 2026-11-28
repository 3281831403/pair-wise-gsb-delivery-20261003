# frozen_string_literal: true

module Datadog
  class Statsd
    # Marker for a telemetry report travelling through the sender and the
    # message buffer.
    #
    # It behaves exactly like a String (content, size, serialization) so the
    # transport code does not need to special-case it, but it lets the message
    # buffer tell a telemetry payload apart from business metrics.
    #
    # That distinction is what allows a failed telemetry delivery to be
    # accounted against telemetry itself instead of the business counters:
    # counting it as a business drop would feed the next telemetry report,
    # which would grow on every failure (a recursive loop).
    class TelemetryMessage < String
      def telemetry_report?
        true
      end
    end
  end
end