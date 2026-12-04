# frozen_string_literal: true

require 'spec_helper'

using Bullet::Ext::Object

module Bullet
  module Registry
    describe PreloadBatch do
      def entity(id)
        Object.new.tap do |object|
          object.bullet_primary_key_value = id
          object.bullet_key = "Entity:#{id}"
        end
      end

      let(:first) { entity(1) }
      let(:second) { entity(2) }
      let(:other) { entity(3) }

      subject { PreloadBatch.new }

      context '#add_batch' do
        it 'records each object against the same batch id' do
          subject.add_batch(:batch_one, [first, second], :tags)

          expect(subject.batch_ids_for(first)).to eq([:batch_one])
          expect(subject.batch_ids_for(second)).to eq([:batch_one])
          expect(subject.sources_for(first)).to eq([[:batch_one, :tags]])
        end

        it 'keeps separate batches apart even for identical bullet keys' do
          reloaded = entity(2)
          subject.add_batch(:batch_one, [second], :tags)
          subject.add_batch(:batch_two, [reloaded], :tags)

          expect(second.bullet_key).to eq(reloaded.bullet_key)
          expect(second.object_id).not_to eq(reloaded.object_id)
          expect(subject.batch_ids_for(second)).to eq([:batch_one])
          expect(subject.batch_ids_for(reloaded)).to eq([:batch_two])
        end
      end

      context '#shared_batches' do
        it 'returns the common batch when two objects share a source' do
          subject.add_batch(:shared, [first, second], :tags)

          expect(subject.shared_batches(first, second)).to eq([:shared])
        end

        it 'is empty when the objects never came from the same load' do
          subject.add_batch(:batch_one, [first], :tags)
          subject.add_batch(:batch_two, [other], :tags)

          expect(subject.shared_batches(first, other)).to eq([])
        end
      end

      context '#add_access' do
        it 'records reads in order' do
          subject.add_batch(:batch_one, [first], :tags)
          subject.add_access(first, :tags)
          subject.add_access(other, :comments)

          expect(subject.accesses).to eq(
            [
              { object_id: first.object_id, key: 'Entity:1', association: :tags },
              { object_id: other.object_id, key: 'Entity:3', association: :comments }
            ]
          )
        end
      end

      context '#reset' do
        it 'clears batches and accesses' do
          subject.add_batch(:batch_one, [first], :tags)
          subject.add_access(first, :tags)

          subject.reset

          expect(subject.registry).to eq({})
          expect(subject.accesses).to eq([])
        end
      end
    end
  end
end
