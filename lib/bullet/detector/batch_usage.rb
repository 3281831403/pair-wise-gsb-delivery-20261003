# frozen_string_literal: true

using Bullet::Ext::Object

module Bullet
  module Detector
    # BatchUsage tracks eager loading per preload batch instead of merging
    # every load of the same logical entity into one bullet_key bucket.
    #
    # The existing Association / UnusedEagerLoading detectors keep their
    # entity based behaviour untouched. This detector records, alongside them,
    # which concrete Ruby instance was returned by which batch and which
    # instance an association was later read on. That extra information makes
    # it possible to say whether the cost of a specific preload was actually
    # reused, even when two batches overlap on the same entity.
    class BatchUsage < Base
      class << self
        # Records that +associations+ were eager loaded for +objects+ within
        # +batch_id+. Objects returned by one call share that batch as their
        # common source.
        def record_preload(batch_id, objects, associations)
          return unless Bullet.start?

          preload_batches.add_batch(batch_id, objects, associations)
        end

        # Records an association read on a concrete instance and attributes it
        # to the batch that actually supplied the instance.
        def record_access(object, association)
          return unless Bullet.start?

          preload_batches.add_access(object, association)
          access_attribution(object, association)
        end

        # All recorded reads with their resolved source. This is the query view
        # used to explain where an association usage came from.
        def accesses
          preload_batches.accesses.map do |access|
            attribution = classify(access[:object_id], access[:association])
            access.merge(
              status: attribution[:status],
              batch_id: attribution[:batch_id],
              candidate_batch_ids: attribution[:candidate_batch_ids]
            )
          end
        end

        # Per batch summary. A preloaded association is counted as used once
        # per batch, so a read is never charged to two batches at once. Reads
        # whose source batch cannot be decided stay out of every batch's used
        # count and are exposed separately through ambiguous_accesses.
        def batch_summaries
          each_preloaded_pair.each_with_object({}) do |(batch_id, association), summary|
            summary[batch_id] ||= { batch_id: batch_id, associations: {}, accesses: [] }
            summary[batch_id][:associations][association] ||= {
              association: association,
              status: :unused,
              object_ids: Set.new,
              accesses: []
            }
          end.tap do |summary|
            accesses.each do |access|
              next unless access[:status] == :used

              credit(summary, access[:batch_id], access)
            end
          end
        end

        # Batch level status of one preloaded association.
        def batch_status(batch_id, association)
          batch_summaries.dig(batch_id, :associations, association, :status) || :unused
        end

        # Reads whose owning batch cannot be decided because more than one
        # batch preloaded the same association for the accessed instance.
        def ambiguous_accesses
          accesses.select { |access| access[:status] == :ambiguous }
        end

        # Reads on instances that were never part of any recorded preload.
        def unattributed_accesses
          accesses.select { |access| access[:status] == :unknown }
        end

        # Batch ids shared by two instances, i.e. loads whose returned objects
        # genuinely came from the same source.
        def shared_batches(object, other)
          preload_batches.shared_batches(object, other)
        end

        def reset
          preload_batches.reset
        end

        private

        def preload_batches
          Bullet.state[:bullet_preload_batches] ||= Bullet::Registry::PreloadBatch.new
        end

        def access_attribution(object, association)
          classify(object.object_id, association)
        end

        def classify(object_id, association)
          entry = preload_batches.registry[object_id]
          candidates =
            if entry
              entry[:batches].select { |_batch_id, associations| associations.include?(association) }.keys
            else
              []
            end

          if candidates.empty?
            { status: :unknown, batch_id: nil, candidate_batch_ids: [] }
          elsif candidates.one?
            { status: :used, batch_id: candidates.first, candidate_batch_ids: candidates }
          else
            { status: :ambiguous, batch_id: nil, candidate_batch_ids: candidates }
          end
        end

        def each_preloaded_pair
          return enum_for(:each_preloaded_pair) unless block_given?

          preload_batches.registry.each_value do |entry|
            entry[:batches].each do |batch_id, associations|
              associations.each { |association| yield [batch_id, association] }
            end
          end
        end

        def credit(summary, batch_id, access)
          batch = summary[batch_id]
          return unless batch

          record = batch[:associations][access[:association]]
          return unless record

          record[:object_ids] << access[:object_id]
          record[:accesses] << access
          batch[:accesses] << access
          record[:status] = :used
        end
      end
    end
  end
end
