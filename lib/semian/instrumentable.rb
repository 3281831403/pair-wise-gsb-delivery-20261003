# frozen_string_literal: true

require "concurrent-ruby"

module Semian
  module Instrumentable
    # Raised by a state-change subscriber while the platform is already committed to the
    # new breaker state. The originating request keeps its original outcome; the failure is
    # reported separately through this event without reaching the other subscribers.
    class SubscriberError < StandardError
      attr_reader :cause, :subscriber

      def initialize(error, subscriber)
        @cause = error
        @subscriber = subscriber
        super("Semian subscriber #{subscriber.inspect} failed: #{error.class}: #{error.message}")
      end
    end

    SUBSCRIBERS = Concurrent::Map.new

    def subscribe(name = rand, &block)
      SUBSCRIBERS[name] = block
      name
    end

    def unsubscribe(name)
      SUBSCRIBERS.delete(name)
    end

    def subscribers
      SUBSCRIBERS
    end

    # Calls every subscriber registered at dispatch time with the same arguments.
    #
    # The subscriber set is snapshotted once, so a subscriber that updates its own
    # registration while handling an event cannot change who else receives that event;
    # the next event uses the new set.
    #
    # Subscriber failures are isolated: one raising does not stop the remaining
    # subscribers and never propagates to the caller that triggered the event. Each
    # failure is reported as a separate :subscriber_error event to the subscribers that
    # were registered for the original event.
    # Args:
    #   event (string)
    #   resource (Object)
    #   scope (string)
    #   adapter (string)
    #   payload (optional)
    def notify(*args)
      notify_subscribers(SUBSCRIBERS.values, args.freeze)
    end

    private

    def notify_subscribers(subscribers, args)
      subscribers.each do |subscriber|
        begin
          subscriber.call(*args)
        rescue Exception => error # rubocop:disable Lint/RescueException -- instrumentation must never alter the protected request
          report_subscriber_error(subscribers, subscriber, error, args)
        end
      end

      nil
    end

    # The diagnostic event reuses the original resource, scope and adapter, replacing only
    # the event name and payload. It is delivered to the same snapshot that received the
    # original event, including the failing subscriber itself, so the observation failure is
    # visible in the same place the state change would have been.
    def report_subscriber_error(subscribers, failed_subscriber, error, original_args)
      wrapped = error.is_a?(SubscriberError) ? error : SubscriberError.new(error, failed_subscriber)
      payload = original_args.last
      diagnostic_args = if payload.is_a?(Hash)
        [:subscriber_error, *original_args[1...-1], **payload, error: wrapped]
      else
        [:subscriber_error, *original_args[1..], error: wrapped]
      end

      subscribers.each do |subscriber|
        subscriber.call(*diagnostic_args)
      rescue Exception
        # Reporting a diagnostic failure must not produce further failures.
        nil
      end
    end
  end
end
