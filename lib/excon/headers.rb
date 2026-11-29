# frozen_string_literal: true
module Excon
  class Headers < Hash

    SENTINEL = {}

    alias_method :raw_writer, :[]=
    alias_method :raw_reader, :[]
    if SENTINEL.respond_to?(:assoc)
      alias_method :raw_assoc, :assoc
    end
    alias_method :raw_clear, :clear
    alias_method :raw_compact!, :compact!
    alias_method :raw_delete, :delete
    alias_method :raw_fetch, :fetch
    alias_method :raw_has_key?, :has_key?
    alias_method :raw_include?, :include?
    alias_method :raw_key?, :key?
    alias_method :raw_member?, :member?
    alias_method :raw_merge, :merge
    alias_method :raw_merge!, :merge!
    alias_method :raw_rehash, :rehash
    alias_method :raw_shift, :shift
    alias_method :raw_store, :store
    alias_method :raw_transform_keys!, :transform_keys!
    alias_method :raw_values_at, :values_at

    def initialize
      super
      # downcased name => the key as it was written. The hash itself holds the
      # values, so lookups and enumeration can't drift apart.
      @keys = {}
    end

    # A copy gets its own index, so writing to it does not change the original.
    def initialize_copy(other)
      super
      @keys = @keys.dup
    end

    def [](key)
      downcased = key.to_s.downcase
      @keys.key?(downcased) ? raw_reader(@keys[downcased]) : nil
    end

    def []=(key, value)
      downcased = key.to_s.downcase
      if (existing = @keys[downcased]) && !existing.eql?(key)
        raw_delete(existing)
      end

      raw_writer(key, value)
      @keys[downcased] = key
    end
    alias_method :store, :[]=

    if SENTINEL.respond_to? :assoc
      def assoc(obj)
        # returns the downcased name, as it always has
        key = @keys[obj.to_s.downcase]
        key.nil? ? nil : [obj.to_s.downcase, raw_reader(key)]
      end
    end

    def clear
      raw_clear
      @keys.clear
      self
    end

    # These rebuild the index from whatever is left, so a hash they edit
    # directly cannot leave a name that enumeration does not show.
    def compact!
      result = raw_compact!
      reindex
      result
    end

    def transform_keys!
      return enum_for(:transform_keys!) unless block_given?

      raw_transform_keys! { |key| yield(key) }
      reindex
      self
    end

    def delete(key, &proc)
      downcased = key.to_s.downcase

      if (existing = @keys.delete(downcased))
        raw_delete(existing)
      elsif raw_key?(key)
        # as before, a key the hash holds outside the index can still be deleted
        raw_delete(key)
      elsif proc
        # as before, the block gets the downcased name
        proc.call(downcased)
      end
    end

    # Deletes the entries the block returns true for, by their actual casing so
    # that the index stays in step with what is enumerated.
    def delete_if(&block)
      return enum_for(:delete_if) unless block

      each_pair.to_a.each do |key, value|
        delete(key) if block.call(key, value)
      end
      self
    end

    def keep_if(&block)
      return enum_for(:keep_if) unless block

      each_pair.to_a.each do |key, value|
        delete(key) unless block.call(key, value)
      end
      self
    end

    def reject!(&block)
      return enum_for(:reject!) unless block

      removed = false
      each_pair.to_a.each do |key, value|
        next unless block.call(key, value)
        delete(key)
        removed = true
      end
      removed ? self : nil
    end

    def select!(&block)
      return enum_for(:select!) unless block

      removed = false
      each_pair.to_a.each do |key, value|
        next if block.call(key, value)
        delete(key)
        removed = true
      end
      removed ? self : nil
    end
    alias_method :filter!, :select!

    def shift
      pair = raw_shift
      return nil unless pair

      @keys.delete(pair[0].to_s.downcase)
      pair
    end

    def fetch(key, default = nil, &proc)
      downcased = key.to_s.downcase

      if @keys.key?(downcased)
        raw_reader(@keys[downcased])
      elsif proc
        proc.call(downcased)
      else
        default
      end
    end

    def has_key?(key)
      raw_key?(key) || @keys.has_key?(key.to_s.downcase)
    end
    alias_method :key?, :has_key?
    alias_method :member?, :has_key?
    alias_method :include?, :has_key?

    def merge(other_hash)
      self.dup.merge!(other_hash)
    end

    def merge!(other_hash)
      other_hash.each do |key, value|
        self[key] = value
      end
      self
    end
    alias_method :update, :merge!

    def replace(other_hash)
      raw_clear
      @keys.clear
      merge!(other_hash)
    end

    def rehash
      @keys.rehash
      raw_rehash
    end

    def values_at(*keys)
      keys.map { |key| self[key] }
    end

    private

    # Rebuilds the index from the hash, for the methods that edit its keys
    # directly. One entry per name, so a name in another casing wins over the
    # earlier one, as a write would.
    def reindex
      @keys.clear
      each_key { |key| @keys[key.to_s.downcase] = key }
      self
    end

  end
end
