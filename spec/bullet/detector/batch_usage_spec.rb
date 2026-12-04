# frozen_string_literal: true

require 'spec_helper'

using Bullet::Ext::Object

module Bullet
  module Detector
    describe BatchUsage do
      before { Bullet.start_request }
      after { Bullet.end_request }

      # Plain stand-ins for Active Record objects. They only need the bullet
      # extension methods and a stable identity, so no database is involved.
      let(:entity_a) { build_entity('Entity', 1) }
      let(:entity_b_one) { build_entity('Entity', 2) }
      let(:entity_b_two) { build_entity('Entity', 2) }
      let(:entity_c) { build_entity('Entity', 3) }

      def build_entity(klass_name, id)
        klass = Class.new do
          attr_reader :id

          def initialize(id)
            @id = id
          end

          def self.name
            'Entity'
          end

          def self.primary_key
            :id
          end
        end
        klass.new(id).tap { |entity| entity.bullet_primary_key_value = id }
          .tap { |entity| entity.bullet_key = "#{klass_name}:#{id}" }
      end

      context 'overlapping batches' do
        before do
          BatchUsage.record_preload(:batch_one, [entity_a, entity_b_one], :tags)
          BatchUsage.record_preload(:batch_two, [entity_b_two, entity_c], :tags)
        end

        it 'keeps the two loads of the same logical entity separable' do
          expect(BatchUsage.send(:preload_batches).batch_ids_for(entity_b_one)).to eq([:batch_one])
          expect(BatchUsage.send(:preload_batches).batch_ids_for(entity_b_two)).to eq([:batch_two])
        end

        it 'attributes the read on the second B instance to the second batch only' do
          attribution = BatchUsage.record_access(entity_b_two, :tags)

          expect(attribution).to include(status: :used, batch_id: :batch_two)
        end

        it 'exposes the read source through the query view without double charging' do
          BatchUsage.record_access(entity_b_two, :tags)

          access = BatchUsage.accesses.last
          expect(access).to include(
            key: 'Entity:2',
            association: :tags,
            status: :used,
            batch_id: :batch_two
          )

          summaries = BatchUsage.batch_summaries
          expect(summaries[:batch_one][:associations][:tags][:status]).to eq(:unused)
          expect(summaries[:batch_two][:associations][:tags][:status]).to eq(:used)
        end

        it 'still locates the first batch preload as unused even though B was read' do
          BatchUsage.record_access(entity_b_two, :tags)

          expect(BatchUsage.batch_status(:batch_one, :tags)).to eq(:unused)
          expect(BatchUsage.batch_status(:batch_two, :tags)).to eq(:used)
        end

        it 'marks the source ambiguous when the same instance was supplied by two batches' do
          BatchUsage.record_preload(:batch_one, [entity_b_two], :tags)

          attribution = BatchUsage.record_access(entity_b_two, :tags)

          expect(attribution[:status]).to eq(:ambiguous)
          expect(attribution[:candidate_batch_ids]).to contain_exactly(:batch_one, :batch_two)
          expect(BatchUsage.ambiguous_accesses.map { |access| access[:object_id] })
            .to include(entity_b_two.object_id)
        end

        it 'does not count an ambiguous read as usage for either candidate batch' do
          BatchUsage.record_preload(:batch_one, [entity_b_two], :tags)
          BatchUsage.record_access(entity_b_two, :tags)

          expect(BatchUsage.batch_status(:batch_one, :tags)).to eq(:unused)
          expect(BatchUsage.batch_status(:batch_two, :tags)).to eq(:unused)
        end
      end

      context 'objects returned by the same load' do
        it 'merges two related objects onto their shared source batch' do
          BatchUsage.record_preload(:shared_batch, [entity_a, entity_b_one], :tags)

          expect(BatchUsage.shared_batches(entity_a, entity_b_one)).to eq([:shared_batch])
          expect(BatchUsage.shared_batches(entity_a, entity_c)).to eq([])
        end

        it 'counts the shared association once per batch regardless of how many objects read it' do
          BatchUsage.record_preload(:shared_batch, [entity_a, entity_b_one], :tags)
          BatchUsage.record_access(entity_a, :tags)
          BatchUsage.record_access(entity_b_one, :tags)

          record = BatchUsage.batch_summaries[:shared_batch][:associations][:tags]
          expect(record[:status]).to eq(:used)
          expect(record[:object_ids]).to contain_exactly(entity_a.object_id, entity_b_one.object_id)
          expect(BatchUsage.batch_status(:shared_batch, :tags)).to eq(:used)
        end
      end

      context 'non overlapping batches with a missing source' do
        before do
          BatchUsage.record_preload(:batch_one, [entity_a], :tags)
          BatchUsage.record_preload(:batch_two, [entity_c], :tags)
        end

        it 'reports reads on never preloaded instances as unknown instead of guessing' do
          attribution = BatchUsage.record_access(entity_b_one, :tags)

          expect(attribution).to include(status: :unknown, batch_id: nil)
          expect(BatchUsage.unattributed_accesses.map { |access| access[:key] }).to include('Entity:2')
        end

        it 'leaves the clearly attributable preload statuses untouched' do
          BatchUsage.record_access(entity_b_one, :tags)

          expect(BatchUsage.batch_status(:batch_one, :tags)).to eq(:unused)
          expect(BatchUsage.batch_status(:batch_two, :tags)).to eq(:unused)

          BatchUsage.record_access(entity_c, :tags)
          expect(BatchUsage.batch_status(:batch_two, :tags)).to eq(:used)
          expect(BatchUsage.batch_status(:batch_one, :tags)).to eq(:unused)
        end
      end

      context 'existing entity based interfaces' do
        it 'does not touch the eager loading registry used by current detectors' do
          UnusedEagerLoading.add_eager_loadings([entity_a, entity_b_one], :tags)
          BatchUsage.record_preload(:batch_one, [entity_a, entity_b_one], :tags)
          BatchUsage.record_access(entity_a, :tags)

          eager_loadings = UnusedEagerLoading.send(:eager_loadings)
          expect(eager_loadings).to be_include([entity_a.bullet_key, entity_b_one.bullet_key], :tags)
        end

        it 'is reset between requests' do
          BatchUsage.record_preload(:batch_one, [entity_a], :tags)

          Bullet.end_request
          Bullet.start_request

          expect(BatchUsage.accesses).to eq([])
          expect(BatchUsage.batch_summaries).to eq({})
        end
      end
    end
  end
end
