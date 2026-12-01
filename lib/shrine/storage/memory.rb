# frozen_string_literal: true

require "shrine"
require "shrine/storage/prefix_cleanup"
require "stringio"

class Shrine
  module Storage
    class Memory
      include PrefixCleanup

      attr_reader :store, :generations

      def initialize(store = {})
        @store = store
        @generations = {}
        @generation_sequence = 0
      end

      def upload(io, id, **)
        store[id] = io.read
        prefix_cleanup_remember_generation(id)
      end

      def open(id, **)
        StringIO.new(store.fetch(id))
      rescue KeyError
        raise Shrine::FileNotFound, "file #{id.inspect} not found on storage"
      end

      def exists?(id)
        store.key?(id)
      end

      def url(id, *)
        "memory://#{id}"
      end

      def delete(id)
        store.delete(id)
        @generations.delete(id)
      end

      def delete_prefixed(delete_prefix)
        delete_prefix = delete_prefix.chomp("/") + "/"
        store.delete_if { |key, _value| key.start_with?(delete_prefix) }
        @generations.delete_if { |key, _value| key.start_with?(delete_prefix) }
      end

      def clear!
        store.clear
        @generations.clear
        @generation_sequence = 0
      end

      def prefix_cleanup_all_ids
        store.keys
      end

      def prefix_cleanup_generation(id)
        @generations[id]
      end

      def prefix_cleanup_remember_generation(id)
        @generation_sequence += 1
        @generations[id] = @generation_sequence
      end

      def prefix_cleanup_forget_generation(id)
        @generations.delete(id)
      end
    end
  end
end
