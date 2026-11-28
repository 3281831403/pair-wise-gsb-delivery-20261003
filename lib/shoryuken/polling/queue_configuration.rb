# frozen_string_literal: true

module Shoryuken
  module Polling
    # Configuration object representing a queue and its associated options.
    #
    # This class encapsulates a queue name along with any polling-specific options or metadata. It provides a structured way
    # to pass queue information between polling strategies and the message fetching system.
    #
    # The class extends Struct to provide attribute accessors for name and options
    # while adding custom behavior for equality comparison and string representation.
    #
    # @example Creating a basic queue configuration
    #   config = QueueConfiguration.new('my_queue', {})
    #   config.name     # => 'my_queue'
    #   config.options  # => {}
    #
    # @example Creating a queue configuration with options
    #   config = QueueConfiguration.new('priority_queue', { priority: :high })
    #   config.name     # => 'priority_queue'
    #   config.options  # => { priority: :high }
    #
    # @example Comparing configurations
    #   config1 = QueueConfiguration.new('queue', {})
    #   config2 = QueueConfiguration.new('queue', {})
    #   config1 == config2  # => true
    #   config1 == 'queue'  # => true (when options are empty)
    #
    # @attr_reader [String] name The name of the queue
    # @attr_reader [Hash] options Additional options or metadata for the queue
    # @attr_reader [QueueBinding, nil] binding The stable attribution captured for a poll, or nil when the poll is not
    #   attributed (e.g. a configuration built by hand). A binding never takes part in equality: two configurations of
    #   the same queue with the same options are equal regardless of the attribution they carry.
    QueueConfiguration = Struct.new(:name, :options, :binding) do
      # Generates a hash value based on the queue name.
      #
      # This method ensures that QueueConfiguration objects can be used as hash keys and that configurations with the same
      # queue name will have the same hash value regardless of their options.
      #
      # @return [Integer] Hash value based on the queue name
      def hash
        name.hash
      end

      # Returns a copy of this configuration that carries a stable poll attribution, leaving the receiver untouched so a
      # polling strategy may reuse or freeze the configuration it returned.
      #
      # @param binding [QueueBinding, nil] the attribution captured when the poll is issued
      # @return [QueueConfiguration] the attributed configuration, or the receiver when there is no attribution
      def with_binding(binding)
        return self if binding.nil?

        self.class.new(name, options, binding)
      end

      # Returns the queue name a fetched message actually came from. The message is authoritative: a late response of a
      # fetch issued before a queue was rebound must be recorded under the queue that produced it, never under the
      # queue label of the group that owns the queue by the time the response arrives.
      #
      # @param sqs_msg [Object, Array<Object>] the fetched message or batch
      # @return [String] the origin queue name, falling back to this configuration's name
      def origin_name_for(sqs_msg)
        message = sqs_msg.is_a?(Array) ? sqs_msg.first : sqs_msg
        name = message.respond_to?(:queue_name) ? message.queue_name : nil
        name || self.name
      end

      # Compares this configuration with another object for equality.
      #
      # Two QueueConfiguration objects are equal if they have the same name and options. The poll attribution a
      # configuration may carry does not take part, so a strategy, fetcher or manager may attach or drop a binding
      # without changing what the configuration denotes. For convenience, a configuration with empty options can also be
      # compared directly with a string queue name.
      #
      # @param other [Object] The object to compare with
      # @return [Boolean] true if the objects are considered equal
      #
      # @example Comparing with another QueueConfiguration
      #   config1 = QueueConfiguration.new('queue', {})
      #   config2 = QueueConfiguration.new('queue', {})
      #   config1 == config2  # => true
      #
      # @example Comparing with a string (only when options are empty)
      #   config = QueueConfiguration.new('queue', {})
      #   config == 'queue'  # => true
      #
      #   config_with_options = QueueConfiguration.new('queue', { weight: 5 })
      #   config_with_options == 'queue'  # => false
      def ==(other)
        case other
        when String
          options.empty? && name == other
        when QueueConfiguration
          name == other.name && options == other.options
        else
          false
        end
      end

      alias_method :eql?, :==

      # Returns a string representation of the queue configuration.
      #
      # For configurations with empty options, returns just the queue name. For configurations with options, returns a
      # detailed representation showing both the name and the options hash.
      #
      # @return [String] String representation of the configuration
      #
      # @example Simple queue without options
      #   config = QueueConfiguration.new('simple_queue', {})
      #   config.to_s  # => 'simple_queue'
      #
      # @example Queue with options
      #   config = QueueConfiguration.new('complex_queue', { priority: :high })
      #   config.to_s  # => '#<QueueConfiguration complex_queue options={:priority=>:high}>'
      def to_s
        if options&.empty?
          name
        else
          "#<QueueConfiguration #{name} options=#{options.inspect}>"
        end
      end
    end
  end
end
