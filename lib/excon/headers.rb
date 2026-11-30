# frozen_string_literal: true
module Excon
  # A case-insensitive Hash of HTTP header fields.
  #
  # Field names that only differ in casing name the same field. The first
  # spelling a field is stored with is kept, together with its position, so
  # enumeration and the request sent on the wire never list the same field
  # twice; lookups, overrides, merges and deletes accept any casing. The
  # value stored for a field (including an Array of values) is left untouched.
  class Headers < Hash

    SENTINEL = {}

    alias_method :raw_writer, :[]=
    alias_method :raw_reader, :[]
    if SENTINEL.respond_to?(:assoc)
      alias_method :raw_assoc, :assoc
    end
    alias_method :raw_delete, :delete
    alias_method :raw_fetch, :fetch
    alias_method :raw_has_key?, :has_key?
    alias_method :raw_include?, :include?
    alias_method :raw_key?, :key?
    alias_method :raw_member?, :member?
    alias_method :raw_merge, :merge
    alias_method :raw_merge!, :merge!
    alias_method :raw_rehash, :rehash
    alias_method :raw_store, :store
    alias_method :raw_values_at, :values_at

    def initialize
      super
      @downcased = {}
    end

    # Duping the Hash must give the copy its own index, otherwise two Headers
    # would share it and edits to one would corrupt the other.
    def initialize_copy(other)
      super
      @downcased = other.instance_variable_get(:@downcased).dup
    end

    def [](key)
      canonical = @downcased[key.to_s.downcase]
      raw_reader(canonical) if canonical
    end

    def []=(key, value)
      if (canonical = @downcased[key.to_s.downcase])
        # The field already exists, possibly under another casing: keep its
        # first spelling and its position, only replacing the value. Writing
        # an existing Hash key in place does not move it.
        raw_writer(canonical, value)
      else
        store_new(key, value)
      end
    end
    alias_method :store, :[]=

    if SENTINEL.respond_to? :assoc
      def assoc(obj)
        downcased_key = obj.to_s.downcase
        # returns the downcased key, together with the field's value
        [downcased_key, self[downcased_key]] if @downcased.key?(downcased_key)
      end
    end

    def delete(key, &proc)
      downcased_key = key.to_s.downcase
      if (existing_key = @downcased.delete(downcased_key))
        # The field may have been stored with a different casing.
        raw_delete(existing_key)
      else
        # nothing was indexed under this name; run the block (if any) exactly
        # once, mirroring Hash#delete for a missing key
        proc ? yield(key) : nil
      end
    end

    def fetch(key, *default, &proc)
      downcased_key = key.to_s.downcase
      stored_key = @downcased.fetch(downcased_key, *default, &proc)
      # a missing key returns the default/block value itself rather than a key
      @downcased.key?(downcased_key) ? self[stored_key] : stored_key
    end

    def has_key?(key)
      @downcased.has_key?(key.to_s.downcase)
    end
    alias_method :key?, :has_key?
    alias_method :member?, :has_key?

    def merge(other_hash, &block)
      dup.merge!(other_hash, &block)
    end

    def merge!(other_hash, &block)
      other_hash.each do |key, value|
        canonical = @downcased[key.to_s.downcase]
        # a field already stored under (possibly) another casing keeps its
        # spelling and place; the block resolves any conflict exactly once
        value = yield(key, raw_reader(canonical), value) if block && canonical
        canonical ? raw_writer(canonical, value) : store_new(key, value)
      end
      self
    end
    alias_method :update, :merge!

    def rehash
      @downcased.rehash
      raw_rehash
    end

    def values_at(*keys)
      keys.map { |key| self[key] }
    end

    def clear
      @downcased.clear
      super
    end

    def delete_if(&block)
      super
      sync_index!
      self
    end

    def keep_if(&block)
      super
      sync_index!
      self
    end
    alias_method :select!, :keep_if
    alias_method :filter!, :keep_if

    def reject!(&block)
      result = super
      sync_index!
      result
    end

    def shift
      key, value = super
      @downcased.delete(key.to_s.downcase) if key
      [key, value]
    end

    def replace(other_hash)
      super
      sync_index!
      self
    end

    def compact!
      result = super
      sync_index!
      result
    end

    def transform_keys!(&block)
      super
      sync_index!
      self
    end

    private

    # Stores a field under a name not seen yet, indexing its lowercased form.
    def store_new(key, value)
      raw_writer(key, value)
      @downcased[key.to_s.downcase] = key
    end

    # Rebuilds the lowercased-name index from the entries actually held in
    # the Hash. Hash-inherited bulk mutators (delete_if, keep_if, ...) bypass
    # #[]=, so the index would otherwise keep pointing at removed fields.
    def sync_index!
      @downcased = each_with_object({}) do |(key, _), index|
        index[key.to_s.downcase] = key
      end
    end

  end
end
