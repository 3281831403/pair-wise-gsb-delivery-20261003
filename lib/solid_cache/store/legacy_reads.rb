# frozen_string_literal: true

module SolidCache
  class Store
    # Reads entries written by an older cache encoding and lazily rewrites them
    # in the current encoding.
    #
    # Legacy reading is opt-in. When enabled, a read whose stored value matches
    # one of the configured {Legacy::Format} signatures is decoded with that
    # format and, once proven to decode, rewritten through a compare-and-swap so
    # the entry is migrated without ever overwriting a value written by another
    # connection in the meantime.
    module LegacyReads
      # Instrumentation payload key set to the legacy format name when a single
      # read is served from a legacy entry, and to +:current+ otherwise. For
      # multi reads it holds an array of the encodings observed, one per hit.
      ENCODING_PAYLOAD_KEY = :solid_cache_encoding

      def initialize(options = {})
        super(options)

        @legacy_read = options.fetch(:legacy_read, false)
        @legacy_formats = build_legacy_formats(options[:legacy_formats], options[:legacy_format])

        if @legacy_read && @legacy_formats.empty?
          raise ArgumentError,
            "`:legacy_read` is enabled but no legacy formats were configured. " \
            "Pass `:legacy_formats` (or a single `:legacy_format`) so legacy entries can be recognised and decoded."
        end
      end

      def legacy_read?
        @legacy_read
      end

      # @return [Array<Legacy::Format>] the formats accepted when reading
      def legacy_formats
        @legacy_formats
      end

      # Whether the currently stored value for +key+ is written in one of the
      # configured legacy formats. This lets callers confirm the origin of an
      # entry without decoding or migrating it.
      #
      # @return [Boolean] +false+ when legacy reading is disabled, the key is
      #   absent, or the entry uses the current encoding
      def legacy_entry?(key)
        return false unless legacy_read?

        key = normalize_key(key, merged_options(nil))
        payload = reading_key(key, failsafe: :read_entry, failsafe_returning: nil) do
          Entry.read(key)
        end
        !payload.nil? && legacy_format_for(payload) != nil
      end

      private
        # Read a single stored value, transparently handling legacy entries.
        #
        # Returns the (possibly re-encoded) serialized payload, or +nil+ when
        # the key is absent. Raises {Legacy::CorruptEntryError} for a legacy
        # value that cannot be decoded.
        def read_stored_entry(key, event: nil)
          payload = entry_read(key)
          return nil if payload.nil?

          format = legacy_format_for(payload)

          if format
            mark_encoding(event, format.name)
            entry = format.load(payload, key: key)
            migrate_legacy_entry(key, payload, entry)
            serialize_entry(entry)
          else
            mark_encoding(event, :current)
            payload
          end
        end

        # Read several stored values, handling legacy entries independently so
        # one corrupt value never breaks the rest of the batch.
        def read_stored_entries(keys, event: nil)
          observed_encodings = []

          # entry_read_multi returns one hash per connection/shard, so flatten
          # them before classifying the individual entries.
          entries_by_shard = entry_read_multi(keys)
          all_entries = entries_by_shard.each_with_object({}) { |shard_entries, merged| merged.merge!(shard_entries) }

          all_entries.each_with_object({}) do |(key, payload), results|
            next if payload.nil?

            format = legacy_format_for(payload)

            if format
              observed_encodings << format.name
              entry = format.load(payload, key: key)
              migrate_legacy_entry(key, payload, entry)
              results[key] = serialize_entry(entry)
            else
              observed_encodings << :current
              results[key] = payload
            end
          end.tap do
            event[ENCODING_PAYLOAD_KEY] = observed_encodings if event && observed_encodings.any?
          end
        end

        def legacy_format_for(payload)
          return nil unless legacy_read?

          @legacy_formats.find { |format| format.match?(payload) }
        end

        # Rewrite a verified legacy entry in the current encoding. The
        # compare-and-swap guarantees the rewrite only happens if the row still
        # holds exactly what we read; a concurrent newer write wins instead.
        def migrate_legacy_entry(key, expected_payload, entry)
          new_payload = serialize_entry(entry)
          return if new_payload == expected_payload

          with_connection_for(key) do
            Entry.replace_value(key, expected_payload, new_payload)
          end
        end

        def mark_encoding(event, encoding)
          event[ENCODING_PAYLOAD_KEY] = encoding if event
        end

        def build_legacy_formats(many, single)
          formats = Array(many)
          formats << single if single
          formats.map { |format| build_legacy_format(format) }.compact
        end

        def build_legacy_format(format)
          case format
          when Legacy::Format
            format
          when Hash
            Legacy::Format.new(**format)
          else
            raise ArgumentError,
              "Unsupported legacy format #{format.inspect}. Use a SolidCache::Legacy::Format or a Hash of its options."
          end
        end
    end
  end
end