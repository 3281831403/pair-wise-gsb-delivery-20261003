# frozen_string_literal: true

require 'spec_helper'
require 'active_support/core_ext/array/wrap'
require 'active_support/core_ext/object/try'

using Bullet::Ext::Object

module Bullet
  module Detector
    ShardPoolDouble = Struct.new(:shard)
    ConnectionDouble = Struct.new(:pool)

    describe CounterCache, 'sharded databases' do
      let(:shard_a_pool) { ShardPoolDouble.new(:shard_a) }
      let(:shard_b_pool) { ShardPoolDouble.new(:shard_b) }

      let(:order_class) do
        Class.new do
          def self.to_s
            'Order'
          end

          def self.primary_key
            :id
          end

          def initialize(id, pool)
            @id = id
            @pool = pool
          end

          def persisted?
            true
          end

          def read_attribute(attribute)
            @id if attribute == :id
          end

          def connection
            ConnectionDouble.new(@pool)
          end
        end
      end

      let(:composite_order_class) do
        Class.new do
          def self.to_s
            'CompositeOrder'
          end

          def self.primary_keys
            %i[shop_id id]
          end

          def initialize(shop_id, id, pool)
            @shop_id = shop_id
            @id = id
            @pool = pool
          end

          def persisted?
            true
          end

          def read_attribute(attribute)
            { shop_id: @shop_id, id: @id }[attribute]
          end

          def connection
            ConnectionDouble.new(@pool)
          end
        end
      end

      before do
        Bullet.enable = true
        Bullet.counter_cache_enable = true
        Bullet.start_request
      end

      after { Bullet.end_request }

      it 'keeps same-shard reloaded records on one registration apart from another shard' do
        registered_order = order_class.new(9, shard_a_pool)
        reloaded_order = order_class.new(9, shard_a_pool)
        other_shard_order = order_class.new(9, shard_b_pool)

        CounterCache.add_possible_objects(registered_order)

        expect(CounterCache.conditions_met?(reloaded_order, :comments)).to eq(true)
        expect(CounterCache.conditions_met?(other_shard_order, :comments)).to eq(false)
      end

      it 'does not let an impossible record from another shard cancel the original evidence' do
        shard_a_order = order_class.new(9, shard_a_pool)
        shard_b_order = order_class.new(9, shard_b_pool)

        CounterCache.add_possible_objects(shard_a_order)
        CounterCache.add_impossible_object(shard_b_order)

        expect(CounterCache.conditions_met?(shard_a_order, :comments)).to eq(true)
        expect(CounterCache.conditions_met?(shard_b_order, :comments)).to eq(false)
      end

      it 'includes the source shard and the full composite primary key in the registration key' do
        composite_order = composite_order_class.new(3, 9, shard_a_pool)

        expect(composite_order.bullet_primary_key_value).to eq('3,9')
        expect(composite_order.bullet_counter_key).to eq('CompositeOrder:3,9:shard_a')

        CounterCache.add_possible_objects(composite_order)

        expect(CounterCache.possible_objects).to be_include(composite_order.bullet_counter_key)
        expect(CounterCache.conditions_met?(composite_order, :comments)).to eq(true)
      end

      it 'still ignores records without a primary key value' do
        keyless_order = order_class.new(nil, shard_a_pool)

        CounterCache.add_possible_objects(keyless_order)
        CounterCache.add_impossible_object(keyless_order)

        expect(CounterCache.possible_objects.registry.values).to all(be_empty)
        expect(CounterCache.impossible_objects.registry.values).to all(be_empty)
        expect(CounterCache.conditions_met?(keyless_order, :comments)).to eq(false)
      end

      it 'derives the source from the object even after the current shard switches' do
        shard_a_order = order_class.new(9, shard_a_pool)
        shard_a_order.bullet_counter_key

        switched_connection = ConnectionDouble.new(shard_b_pool)
        shard_a_order.define_singleton_method(:connection) { switched_connection }

        expect(shard_a_order.bullet_counter_key).to eq('Order:9:shard_a')
      end

      it 'leaves non-sharded records on the original class and primary key identity' do
        plain_model = Class.new do
          def self.to_s
            'PlainOrder'
          end

          def self.primary_key
            :id
          end

          def persisted?
            true
          end

          def read_attribute(attribute)
            9 if attribute == :id
          end
        end.new

        expect(plain_model).not_to respond_to(:connection)
        expect(plain_model.bullet_counter_key).to eq('PlainOrder:9')

        CounterCache.add_possible_objects(plain_model)

        expect(CounterCache.possible_objects).to be_include(plain_model.bullet_key)
        expect(CounterCache.conditions_met?(plain_model, :comments)).to eq(true)
      end

      it 'treats the default shard as having no shard suffix' do
        default_pool = ShardPoolDouble.new(:default)
        default_order = order_class.new(9, default_pool)

        expect(default_order.bullet_shard_name).to be_nil
        expect(default_order.bullet_counter_key).to eq('Order:9')
      end
    end
  end
end
