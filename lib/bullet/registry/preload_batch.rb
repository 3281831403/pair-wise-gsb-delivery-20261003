# frozen_string_literal: true

using Bullet::Ext::Object

module Bullet
  module Registry
    # PreloadBatch keeps the per-request, per-instance view of eager loading.
    #
    # Unlike Registry::Association which merges objects by their bullet_key
    # (class + primary key), this registry distinguishes the actual Ruby
    # instances returned by each preload. When the same logical entity is
    # preloaded twice the two loads therefore stay separable and the cost of
    # one load is never counted against the other.
    class PreloadBatch < Base
      def initialize
        super
        @accesses = []
      end

      # Records one eager loading batch.
      #
      # batch_id   - identifier of the preload query/batch.
      # objects    - concrete instances returned by the preload.
      # associations - the associations preloaded for those instances.
      def add_batch(batch_id, objects, associations)
        wrapped = wrap(associations)
        wrap(objects).each do |object|
          @registry[object.object_id] ||= { key: object.bullet_key, batches: {} }
          @registry[object.object_id][:batches][batch_id] ||= Set.new
          @registry[object.object_id][:batches][batch_id].merge(wrapped)
        end
      end

      # Records one association read on a concrete instance.
      def add_access(object, association)
        @accesses << { object_id: object.object_id, key: object.bullet_key, association: association }
      end

      def accesses
        @accesses.dup
      end

      def entry_for(object)
        @registry[object.object_id]
      end

      # Every [batch_id, association] pair that provided the given instance.
      def sources_for(object)
        entry = entry_for(object)
        return [] unless entry

        entry[:batches].flat_map do |batch_id, associations|
          associations.map { |association| [batch_id, association] }
        end
      end

      # Batch ids (in insertion order) that preloaded the instance.
      def batch_ids_for(object)
        entry = entry_for(object)
        return [] unless entry

        entry[:batches].keys
      end

      # Two instances share a source when the very same batch preloaded both
      # of them. The batch id is the shared identity, so a single batch entry
      # is returned rather than one record per instance.
      def shared_batches(object, other)
        batch_ids_for(object) & batch_ids_for(other)
      end

      def reset
        @registry = {}
        @accesses = []
      end

      private

      # Turns a single value into a one element list and leaves an existing
      # array untouched. A local helper keeps this registry independent from
      # ActiveSupport's Array.wrap load order.
      def wrap(value)
        value.is_a?(Array) ? value : [value]
      end
    end
  end
end
