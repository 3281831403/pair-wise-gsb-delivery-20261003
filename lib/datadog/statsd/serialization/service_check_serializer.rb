# frozen_string_literal: true

module Datadog
  class Statsd
    module Serialization
      class ServiceCheckSerializer
        SERVICE_CHECK_BASIC_OPTIONS = {
          timestamp: 'd:',
          hostname:  'h:',
        }.freeze

        def initialize(container_id, external_data, global_tags: [])
          @tag_serializer = TagSerializer.new(global_tags)
          @field_serializer = FieldSerializer.new(container_id, external_data)
        end

        # The source identity of a service check: its name, its hostname and
        # the actual set of tags that ends up on the wire.
        #
        # The tag set is compared as a set, so submitting the same tags in a
        # different order identifies the same source. Global tags are part of
        # the set because they are part of every emitted check.
        def identity(name, options = EMPTY_OPTIONS)
          hostname = options[:hostname]

          [
            name.to_s,
            hostname.nil? ? nil : hostname.to_s,
            tag_serializer.canonical(options[:tags]),
          ]
        end

        def format(name, status, options = EMPTY_OPTIONS)
          String.new.tap do |service_check|
            # line basics
            service_check << "_sc"
            service_check << "|"
            service_check << name.to_s
            service_check << "|"
            service_check << status.to_s

            # we are serializing the generic service check options
            # before serializing specialized options that need edge-cases
            SERVICE_CHECK_BASIC_OPTIONS.each do |option_key, shortcut|
              if value = options[option_key]
                service_check << '|'
                service_check << shortcut
                service_check << value.to_s.delete('|')
              end
            end

            if message = options[:message]
              service_check << '|m:'
              service_check << escape_message(message)
            end

            # also returns the global tags from serializer
            if tags = tag_serializer.format(options[:tags])
              service_check << '|#'
              service_check << tags
            end

            if fields = field_serializer.format(options[:cardinality])
              service_check << fields
            end
          end
        end

        protected
        attr_reader :tag_serializer
        attr_reader :field_serializer

        def escape_message(message)
          message.delete('|').tap do |m|
            m.gsub!("\n", '\n')
            m.gsub!('m:', 'm\:')
          end
        end
      end
    end
  end
end
