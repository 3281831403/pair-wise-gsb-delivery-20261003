# frozen_string_literal: true

module Que
  class Listener
    # A single PostgreSQL notification consumed during one read operation. Each
    # notification may carry one message or an array of them, so it records the
    # global range of items it contributed to the batch, preserving the source
    # boundary even when a payload failed to parse.
    class NotificationRecord
      attr_reader :index, :channel, :pid, :payload, :item_range, :error

      def initialize(index:, channel:, pid:, payload:, item_range:, error: nil)
        @index      = index
        @channel    = channel
        @pid        = pid
        @payload    = payload
        @item_range = item_range
        @error      = error
        freeze
      end

      def malformed?
        !error.nil?
      end

      def item_positions
        item_range.to_a
      end
    end

    # One candidate message extracted from a notification, along with enough
    # provenance to locate it again and the conclusion of format validation.
    class ItemRecord
      attr_reader :position, :notification_index, :position_in_notification,
                  :message, :message_type, :valid, :error

      def initialize(
        position:,
        notification_index:,
        position_in_notification:,
        message:,
        message_type:,
        valid:,
        error: nil
      )
        @position                   = position
        @notification_index         = notification_index
        @position_in_notification   = position_in_notification
        @message                    = message
        @message_type               = message_type
        @valid                      = valid
        @error                      = error
        freeze
      end

      alias valid? valid

      def malformed?
        !valid
      end
    end

    # Immutable, re-readable snapshot of everything a single read operation
    # consumed from the listening connection. All accessors derive their output
    # from this one confirmed dataset, so auditing the batch repeatedly never
    # advances the connection a second time.
    class MessageBatch
      def initialize(notifications: [], items: [], error: nil)
        @notifications = notifications
        @items         = items
        @error         = error

        # The records are individually frozen, so the batch is effectively
        # immutable. Don't freeze the batch object itself so that the lazily
        # memoized grouping can be computed on first (and every subsequent)
        # audit read without advancing the connection again.
      end

      attr_reader :notifications, :items, :error

      def complete?
        error.nil?
      end

      def partial?
        !complete?
      end

      def valid_items
        items.select(&:valid?)
      end

      def malformed_items
        items.reject(&:valid?)
      end

      # Valid, frozen business messages in delivery order, mirroring the output
      # the listener handed to callers before this class existed.
      def messages
        valid_items.map(&:message)
      end

      # Grouping of the confirmed valid messages by type, built from the same
      # validated dataset rather than a second pass over the connection.
      def grouped_messages
        @grouped_messages ||=
          valid_items.each_with_object({}) do |item, output|
            message = item.message.dup
            message.delete(:message_type)
            (output[item.message_type.to_sym] ||= []) << message.freeze
          end
      end

      # Number of notifications fully consumed and confirmed by this read.
      def consumed_notifications
        notifications.length
      end
    end
  end
end
