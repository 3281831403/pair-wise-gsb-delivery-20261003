# frozen_string_literal: true
#--
# typed: true
require "date"
require "set"
module GraphQL
  class Subscriptions
    # Serialization helpers for passing subscription data around.
    module Serialize # :nodoc:
      GLOBALID_KEY = "__gid__"
      SYMBOL_KEY = "__sym__"
      SYMBOL_KEYS_KEY = "__sym_keys__"
      TIMESTAMP_KEY = "__timestamp__"
      TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S.%N%z" # eg '2020-01-01 23:59:59.123456789+05:00'
      TIMESTAMP_CLASS_NAMES = ["Date", "DateTime", "Time"].freeze
      OPEN_STRUCT_KEY = "__ostruct__"
      HASH_KEY = "__graphql_hash__"
      # A type-tagged representation of a custom scalar input value.
      # The pair keeps the scalar's GraphQL type name next to its textual value
      # so that two different scalars sharing the same text don't become
      # indistinguishable once a subscription is persisted.
      SCALAR_TYPE_KEY = "__scalar_type__"
      SCALAR_VALUE_KEY = "__scalar_value__"
      RESERVED_KEYS = [
        GLOBALID_KEY, SYMBOL_KEY, SYMBOL_KEYS_KEY, TIMESTAMP_KEY,
        OPEN_STRUCT_KEY, HASH_KEY, SCALAR_TYPE_KEY, SCALAR_VALUE_KEY,
      ].freeze

      # Raised when a serialized subscription record carries a scalar type tag
      # that doesn't correspond to any scalar visible in the current schema.
      class UnknownScalarTypeError < GraphQL::Error
      end

      # Wrap a custom scalar input value together with the GraphQL type it
      # belongs to. The resulting marker is an atomic, JSON-safe value that may
      # be embedded in topic strings and serialized subscription records.
      #
      # **Parameters**
      #
      # - `type_name` (`String`) — the GraphQL name of the scalar type
      # - `value` (`Object`) — the (already stringified) scalar input value
      #
      # **Returns**
      #
      # - `Hash{String => String}`
      #
      # :call-seq:
      #   encode_scalar(String type_name, Object value) -> Hash
      def self.encode_scalar(type_name, value)
        { SCALAR_TYPE_KEY => type_name.to_s, SCALAR_VALUE_KEY => value.to_s }
      end

      # Whether `value` is a marker produced by [.encode_scalar](rdoc-ref:.encode_scalar).
      #
      # :call-seq:
      #   scalar_marker?(Object value) -> bool
      def self.scalar_marker?(value)
        value.is_a?(Hash) &&
          value.size == 2 &&
          value.key?(SCALAR_TYPE_KEY) &&
          value.key?(SCALAR_VALUE_KEY)
      end

      # Resolve a type-tagged scalar marker against `context`'s schema and
      # coerce its stored text back into the scalar's application value.
      #
      # Records written without a type tag keep their plain value and never go
      # through this method, preserving the legacy reading path. When a marker
      # names a type that the current schema doesn't expose, an
      # {UnknownScalarTypeError} is raised rather than silently dropping the
      # type, so a mismatched record can never be mistaken for another
      # subscription.
      #
      # **Parameters**
      #
      # - `marker` (`Hash`) — a marker built by [.encode_scalar](rdoc-ref:.encode_scalar)
      # - `context` (`GraphQL::Query::Context, GraphQL::Query::NullContext, nil`)
      #
      # **Returns**
      #
      # - `Object` — the coerced scalar value
      #
      # :call-seq:
      #   decode_scalar(Hash marker, Context context) -> Object
      def self.decode_scalar(marker, context)
        type_name = marker[SCALAR_TYPE_KEY]
        scalar_type = context&.schema&.get_type(type_name, context)
        if scalar_type.nil? || !scalar_type.kind.scalar?
          raise(
            UnknownScalarTypeError,
            "No scalar type named #{type_name.inspect} is available in this schema; " \
              "unable to read serialized subscription value #{marker[SCALAR_VALUE_KEY].inspect}",
          )
        end
        scalar_type.coerce_input(marker[SCALAR_VALUE_KEY], context)
      end

      # **Parameters**
      #
      # - `str` (`String`) — A serialized object from [.dump](rdoc-ref:.dump)
      # - `context` (`GraphQL::Query::Context`, `GraphQL::Query::NullContext`, `nil`)
      #   — Optional context used to resolve type-tagged scalar values
      #
      # **Returns**
      #
      # - `Object` — An object equivalent to the one passed to [.dump](rdoc-ref:.dump)
      #
      # :call-seq:
      #   load(String str, Context? context) -> Object
      def self.load(str, context = nil)
        parsed_obj = JSON.parse(str)
        load_value(parsed_obj, context)
      end

      # **Parameters**
      #
      # - `obj` (`Object`) — Some subscription-related data to dump
      #
      # **Returns**
      #
      # - `String` — The stringified object
      #
      # :call-seq:
      #   dump(Object obj) -> String
      def self.dump(obj)
        JSON.generate(dump_value(obj))
      end

      # This is for turning objects into subscription scopes.
      # It's a one-way transformation, can't reload this :'(
      #
      # **Parameters**
      #
      # - `obj` (`Object`)
      #
      # **Returns**
      #
      # - `String`
      #
      # :call-seq:
      #   dump_recursive(Object obj) -> String
      def self.dump_recursive(obj)
        case
        when scalar_marker?(obj)
          # Keep the (type, text) pair together so topic strings built on
          # another process still carry the scalar's type identity.
          "#{obj[SCALAR_TYPE_KEY]}:#{obj[SCALAR_VALUE_KEY]}"
        when obj.is_a?(Array)
          obj.map { |i| dump_recursive(i) }.join(':')
        when obj.is_a?(Hash)
          obj.map { |k, v| "#{dump_recursive(k)}:#{dump_recursive(v)}" }.join(":")
        when obj.is_a?(GraphQL::Schema::InputObject)
          dump_recursive(obj.to_h)
        when obj.respond_to?(:to_gid_param)
          obj.to_gid_param
        when obj.respond_to?(:to_param)
          obj.to_param
        else
          obj.to_s
        end
      end

      class << self
        private

        # **Parameters**
        #
        # - `value` (`Object`) — A parsed JSON object
        # - `context` (`GraphQL::Query::Context, GraphQL::Query::NullContext, nil`)
        #
        # **Returns**
        #
        # - `Object` — An object that load Global::Identification recursive
        #
        # :call-seq:
        #   load_value(Object value, Context? context) -> Object
        def load_value(value, context = nil)
          if value.is_a?(Array)
            is_gids = !value.empty? && value.all? { |v| v.is_a?(Hash) && v.size == 1 && v[GLOBALID_KEY] }
            if is_gids
              # Assume it's an array of global IDs
              ids = value.map { |v| v[GLOBALID_KEY] }
              GlobalID::Locator.locate_many(ids)
            else
              value.map { |item| load_value(item, context) }
            end
          elsif value.is_a?(Hash)
            if scalar_marker?(value)
              decode_scalar(value, context)
            elsif value.size == 1
              case value.keys.first # there's only 1 key
              when GLOBALID_KEY
                GlobalID::Locator.locate(value[GLOBALID_KEY])
              when SYMBOL_KEY
                value[SYMBOL_KEY].to_sym
              when TIMESTAMP_KEY
                timestamp_class_name, *timestamp_args = value[TIMESTAMP_KEY]
                timestamp_class = if TIMESTAMP_CLASS_NAMES.include?(timestamp_class_name)
                  Object.const_get(timestamp_class_name, false)
                end
                if defined?(ActiveSupport::TimeWithZone) && timestamp_class_name == ActiveSupport::TimeWithZone.name
                  zone_name, timestamp_s = timestamp_args
                  zone = ActiveSupport::TimeZone[zone_name]
                  raise "Zone #{zone_name} not found, unable to deserialize" unless zone
                  zone.strptime(timestamp_s, TIMESTAMP_FORMAT)
                elsif timestamp_class
                  timestamp_s = timestamp_args.first
                  timestamp_class.strptime(timestamp_s, TIMESTAMP_FORMAT)
                else
                  raise ArgumentError, "Unsupported timestamp class: #{timestamp_class_name.inspect}"
                end
              when OPEN_STRUCT_KEY
                ostruct_values = load_value(value[OPEN_STRUCT_KEY], context)
                OpenStruct.new(ostruct_values)
              when HASH_KEY
                value[HASH_KEY].each_with_object({}) do |(k, v), loaded_h|
                  loaded_h[load_value(k, context)] = load_value(v, context)
                end
              else
                key = value.keys.first
                { key => load_value(value[key], context) }
              end
            else
              loaded_h = {}
              sym_keys = value.fetch(SYMBOL_KEYS_KEY, [])
              symbol_key_values = sym_keys.is_a?(Hash) ? sym_keys : nil
              value.each do |k, v|
                if k == SYMBOL_KEYS_KEY
                  next
                end
                if !symbol_key_values && sym_keys.include?(k)
                  k = k.to_sym
                end
                loaded_h[k] = load_value(v, context)
              end
              if symbol_key_values
                symbol_key_values.each do |k, v|
                  loaded_h[k.to_sym] = load_value(v, context)
                end
              end
              loaded_h
            end
          else
            value
          end
        end

        # **Parameters**
        #
        # - `obj` (`Object`) — Some subscription-related data to dump
        #
        # **Returns**
        #
        # - `Object` — The object that converted Global::Identification
        #
        # :call-seq:
        #   dump_value(Object obj) -> Object
        def dump_value(obj)
          if obj.is_a?(Array)
            obj.map{|item| dump_value(item)}
          elsif scalar_marker?(obj)
            # A type-tagged scalar is an atomic value; preserve its exact shape
            # so `load` can resolve the type again.
            obj
          elsif obj.is_a?(Hash)
            has_colliding_symbol_key = obj.any? { |k, _v| k.is_a?(Symbol) && obj.key?(k.to_s) }
            if obj.any? { |k, _v| RESERVED_KEYS.include?(k.to_s) }
              return {
                HASH_KEY => obj.map { |k, v| [dump_value(k.is_a?(Symbol) ? k : k.to_s), dump_value(v)] },
              }
            end
            symbol_keys = nil #: Set[String]?
            symbol_key_values = nil #: Hash[String, untyped]?
            dumped_h = {}
            obj.each do |k, v|
              dumped_v = dump_value(v)
              if has_colliding_symbol_key && k.is_a?(Symbol)
                symbol_key_values ||= {}
                symbol_key_values[k.to_s] = dumped_v
              else
                dumped_h[k.to_s] = dumped_v
              end
              if !has_colliding_symbol_key && k.is_a?(Symbol)
                symbol_keys ||= Set.new
                symbol_keys << k.to_s
              end
            end
            if symbol_key_values
              dumped_h[SYMBOL_KEYS_KEY] = symbol_key_values
            elsif symbol_keys
              dumped_h[SYMBOL_KEYS_KEY] = symbol_keys.to_a
            end
            dumped_h
          elsif obj.is_a?(Symbol)
            { SYMBOL_KEY => obj.to_s }
          elsif obj.respond_to?(:to_gid_param)
            {GLOBALID_KEY => obj.to_gid_param}
          elsif defined?(ActiveSupport::TimeWithZone) && obj.is_a?(ActiveSupport::TimeWithZone) && obj.class.name != Time.name
            # This handles a case where Rails prior to 7 would
            # make the class ActiveSupport::TimeWithZone return "Time" for
            # its name. In Rails 7, it will now return "ActiveSupport::TimeWithZone",
            # which happens to be incompatible with expectations we have
            # with what a Time class supports ( notably, strptime in `load_value` ).
            #
            # This now passes along the name of the zone, such that a future deserialization
            # of this string will use the correct time zone from the ActiveSupport TimeZone
            # list to produce the time.
            #
            { TIMESTAMP_KEY => [obj.class.name, obj.time_zone.name, obj.strftime(TIMESTAMP_FORMAT)] }
          elsif obj.is_a?(Date) || obj.is_a?(Time)
            # DateTime extends Date; for TimeWithZone, call `.utc` first.
            { TIMESTAMP_KEY => [obj.class.name, obj.strftime(TIMESTAMP_FORMAT)] }
          elsif defined?(OpenStruct) && obj.is_a?(OpenStruct)
            { OPEN_STRUCT_KEY => dump_value(obj.to_h) }
          elsif defined?(ActiveRecord::Relation) && obj.is_a?(ActiveRecord::Relation)
            dump_value(obj.to_a)
          else
            obj
          end
        end
      end
    end
  end
end
