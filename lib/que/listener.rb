# frozen_string_literal: true

require_relative 'utils/freeze'

module Que
  class Listener
    MESSAGE_FORMATS = {}

    include Utils::Freeze

    attr_reader :connection, :channel

    def initialize(connection:, channel: nil)
      @connection = connection
      @channel    = channel || "que_listener_#{connection.backend_pid}"

      Que.internal_log :listener_instantiate, self do
        {
          backend_pid: connection.backend_pid,
        }
      end
    end

    def listen
      connection.execute "LISTEN #{channel}"
    end

    # Performs the single read operation against the listening connection for
    # this round and returns an auditable snapshot of everything it consumed.
    # The connection is only advanced here: every accessor on the returned
    # MessageBatch derives from that one confirmed dataset, so the batch can be
    # inspected repeatedly without touching the connection again.
    def wait_for_message_batch(timeout)
      # Make sure we never pass nil to this method, so we don't hang the thread.
      Que.assert(Numeric, timeout)

      Que.internal_log :listener_waiting, self do
        {
          backend_pid: connection.backend_pid,
          channel:     channel,
          timeout:     timeout,
        }
      end

      notifications = []
      items         = []
      read_error    = nil

      # Notifications often come in batches (especially when a transaction that
      # inserted many jobs commits), so we want to loop and pick up all the
      # received notifications before continuing.
      loop do
        notification_received = false

        begin
          connection.wait_for_notify(timeout) do |notify_channel, pid, payload|
            notification_received = true

            # We've received a notification, so zero out the timeout before we
            # loop again to check for another message. This ensures that we
            # don't wait an additional `timeout` seconds after processing the
            # final message before this method returns.
            timeout = 0

            Que.internal_log(:listener_received_notification, self) do
              {
                channel:     notify_channel,
                backend_pid: connection.backend_pid,
                source_pid:  pid,
                payload:     payload,
              }
            end

            record_notification(
              notifications,
              items,
              channel: notify_channel,
              pid:     pid,
              payload: payload,
            )
          end
        rescue => error
          # The connection timed out or raised while a notification was in
          # flight. Everything already recorded was fully consumed and
          # validated, so keep it rather than discarding the round, and flag
          # that the read did not finish cleanly.
          read_error = error

          Que.internal_log(:listener_read_interrupted, self) do
            {
              backend_pid:             connection.backend_pid,
              channel:                 channel,
              error_class:             error.class.name,
              error_message:           error.message,
              consumed_items:          items.length,
              consumed_notifications:  notifications.length,
            }
          end
        end

        break unless notification_received
        break if read_error
      end

      if items.any?
        Que.internal_log(:listener_received_messages, self) do
          {
            backend_pid: connection.backend_pid,
            channel:     channel,
            messages:    items.map(&:message),
          }
        end

        Que.internal_log(:listener_filtered_messages, self) do
          {
            backend_pid: connection.backend_pid,
            channel:     channel,
            messages:    items.select(&:valid?).map(&:message),
          }
        end
      end

      MessageBatch.new(
        notifications: notifications,
        items:         items,
        error:         read_error,
      )
    end

    def wait_for_grouped_messages(timeout)
      wait_for_message_batch(timeout).grouped_messages
    end

    def wait_for_messages(timeout)
      wait_for_message_batch(timeout).messages
    end

    def unlisten
      # Be sure to drain all notifications so that any code that uses this
      # connection later doesn't receive any nasty surprises.
      connection.execute "UNLISTEN *"
      connection.drain_notifications

      Que.internal_log :listener_unlisten, self do
        {
          backend_pid: connection.backend_pid,
          channel:     channel,
        }
      end
    end

    private

    def record_notification(notifications, items, channel:, pid:, payload:)
      notification_index = notifications.length
      start_position     = items.length

      messages, parse_error = extract_messages(payload)

      if parse_error
        report_error(parse_error)

        notifications << NotificationRecord.new(
          index:      notification_index,
          channel:    channel,
          pid:        pid,
          payload:    payload,
          item_range: (start_position...start_position),
          error:      parse_error,
        )
        return
      end

      messages.each_with_index do |message, position_in_notification|
        items << build_item(
          position:                 start_position + position_in_notification,
          notification_index:       notification_index,
          position_in_notification: position_in_notification,
          message:                  message,
        )
      end

      notifications << NotificationRecord.new(
        index:      notification_index,
        channel:    channel,
        pid:        pid,
        payload:    payload,
        item_range: (start_position...items.length),
      )
    end

    # Be very defensive about the payload we receive - it may not be valid
    # JSON or have the structure we expect. Returns [messages, error].
    def extract_messages(payload)
      parsed = Que.deserialize_json(payload)

      case parsed
      when Array then [parsed, nil]
      when Hash  then [[parsed], nil]
      else
        [nil, Error.new("Unexpected parse_payload output: #{parsed.class}")]
      end
    rescue JSON::ParserError => error
      [nil, error]
    end

    def build_item(position:, notification_index:, position_in_notification:, message:)
      type =
        if message.is_a?(Hash) && message[:message_type].is_a?(String)
          message[:message_type]
        end

      format = type && MESSAGE_FORMATS[type.to_sym]

      valid =
        message.is_a?(Hash) &&
        type &&
        format &&
        message_matches_format?(message, format)

      error = nil

      unless valid
        error = validation_error(message, type, format)
        report_error(error)
      end

      ItemRecord.new(
        position:                 position,
        notification_index:       notification_index,
        position_in_notification: position_in_notification,
        message:                  freeze_message(message),
        message_type:             type,
        valid:                    valid,
        error:                    error,
      )
    end

    def freeze_message(message)
      case message
      when Hash then recursively_freeze(message.dup)
      else message.freeze
      end
    end

    def validation_error(message, type, format)
      return Error.new("Message is not a Hash: #{message.inspect}") unless message.is_a?(Hash)
      return Error.new("Message has no valid message_type: #{message.inspect}") unless type
      return Error.new("No message format registered for type '#{type}'!") unless format

      error_message = [
        "Message of type '#{type}' doesn't match format!",
        # Massage message and format a bit to make these errors more readable.
        "Message: #{Hash[message.reject{|k,v| k == :message_type}.sort_by{|k,v| k}].inspect}",
        "Format: #{Hash[format.sort_by{|k,v| k}].inspect}",
      ].join("\n")

      Error.new(error_message)
    end

    def report_error(error)
      # Use the synchronous, self-rescuing reporter so that a failure callback
      # which itself raises can never interrupt the read or cost us the
      # already-confirmed notifications.
      Que.notify_error(error)
    rescue => reporting_error
      # A failure in the error reporting path must never interrupt reading,
      # since it would cost us the already-confirmed notifications.
      Que.internal_log(:listener_error_notification_failed, self) do
        {
          error_class:   reporting_error.class.name,
          error_message: reporting_error.message,
        }
      end
    end

    def message_matches_format?(message, format)
      message_has_all_keys?(message, format) &&
        message_has_no_excess_keys?(message, format) &&
        message_keys_all_valid?(message, format)
    end

    def message_has_all_keys?(message, format)
      format.all? { |k,v| message.has_key?(k) }
    end

    def message_has_no_excess_keys?(message, format)
      message.all? { |k,v| format.has_key?(k) || k == :message_type }
    end

    def message_keys_all_valid?(message, format)
      message.all? do |key, value|
        if type = format[key]
          Que.assert?(type, value)
        else
          true
        end
      end
    end
  end
end

require_relative 'listener/message_batch'
