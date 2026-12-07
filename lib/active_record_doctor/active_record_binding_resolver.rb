# frozen_string_literal: true

require "active_record_doctor/table_existence"

module ActiveRecordDoctor # :nodoc:
  module TableExistence
    # Resolves the concrete connections an Active Record model is bound to by
    # walking the connection pools established on its connection owner.
    #
    # Active Record identifies each pool by a (role, shard) pair, so a model
    # connected to several shards yields one binding per shard while a
    # single-database model yields a single, default binding. The database
    # configuration name (e.g. +:primary+ or +:archive+) is captured as the
    # human-readable role so the source of every observation can be compared
    # even when two models share a table name.
    class ActiveRecordBindingResolver
      def bindings_for(model)
        owner = model.connection_class_for_self
        pool_manager = model.connection_handler.send(:get_pool_manager, owner.name)
        pool_configs = pool_manager.nil? ? [] : pool_manager.pool_configs

        return fallback_bindings(model) if pool_configs.empty?

        pool_configs.map do |pool_config|
          Binding.new(
            role: role_name(pool_config),
            shard: shard_name(pool_config),
            connection: pool_config.pool.lease_connection
          )
        end
      end

      private

      # Defensive path for setups where the pool manager cannot be enumerated.
      # Falling back to the model's own connection preserves the historical
      # single-database behavior instead of silently skipping the model.
      def fallback_bindings(model)
        [
          Binding.new(
            role: model.connection.pool.db_config.name.to_sym,
            shard: nil,
            connection: model.connection
          )
        ]
      end

      # Prefer the database configuration name because it is stable across
      # environments and recognizable to users (primary, archive, ...). Fall
      # back to the connection role when the name is unavailable.
      def role_name(pool_config)
        db_config = pool_config.db_config
        name = db_config.respond_to?(:name) ? db_config.name : nil
        name.nil? || name.empty? ? pool_config.role : name.to_sym
      end

      # The default shard is implicit for non-sharded models; expose +nil+ so
      # reports only mention a shard when one was actually configured.
      def shard_name(pool_config)
        shard = pool_config.shard
        shard == ActiveRecord::Base.default_shard ? nil : shard
      end
    end
  end
end
