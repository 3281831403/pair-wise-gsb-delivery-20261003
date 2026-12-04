# frozen_string_literal: true

module Bullet
  module Ext
    module Object
      refine ::Object do
        attr_writer :bullet_key, :bullet_primary_key_value

        def bullet_key
          return "#{self.class}:" if respond_to?(:persisted?) && !persisted?

          @bullet_key ||= "#{self.class}:#{bullet_primary_key_value}"
        end

        def bullet_primary_key_value
          return if respond_to?(:persisted?) && !persisted?

          @bullet_primary_key_value ||=
            begin
              primary_key = self.class.try(:primary_keys) || self.class.try(:primary_key) || :id

              bullet_join_potential_composite_primary_key(primary_key)
            end
        end

        # Identifies the database the record was loaded from. The value is read
        # from the object's own connection so it never depends on the currently
        # switched global role/shard, which can change after the model is loaded.
        def bullet_shard_name
          @bullet_shard_name ||=
            if respond_to?(:connection)
              pool = connection.pool
              shard_name = pool.try(:shard)
              # The default shard is equivalent to no sharding; keep the
              # original class and primary key identity in that case.
              shard_name unless shard_name.nil? || shard_name == :default
            end
        end

        # Key used by the counter cache detector. Same models can live in
        # separate sharded databases with their primary keys restarting at 1,
        # so the record's source shard is part of the identity alongside the
        # class and primary key value.
        def bullet_counter_key
          key = bullet_key
          shard_name = bullet_shard_name
          shard_name ? "#{key}:#{shard_name}" : key
        end

        private

        def bullet_join_potential_composite_primary_key(primary_keys)
          return read_attribute(primary_keys) unless primary_keys.is_a?(Enumerable)

          primary_keys.map { |primary_key| read_attribute primary_key }
                      .compact.join(',')
        end
      end
    end
  end
end
