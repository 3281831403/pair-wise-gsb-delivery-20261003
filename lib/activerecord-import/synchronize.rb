# frozen_string_literal: true

module ActiveRecord # :nodoc:
  class Base # :nodoc:
    # Synchronizes the passed in ActiveRecord instances with data
    # from the database. This is like calling reload on an individual
    # ActiveRecord instance but it is intended for use on multiple instances.
    #
    # This uses one query for all instance updates and then updates existing
    # instances rather sending one query for each instance
    #
    # == Examples
    # # Synchronizing existing models by matching on the primary key field
    # posts = Post.where(author: "Zach").first
    # <.. out of system changes occur to change author name from Zach to Zachary..>
    # Post.synchronize posts
    # posts.first.author # => "Zachary" instead of Zach
    #
    # # Synchronizing using custom key fields
    # posts = Post.where(author: "Zach").first
    # <.. out of system changes occur to change the address of author 'Zach' to 1245 Foo Ln ..>
    # Post.synchronize posts, [:name] # queries on the :name column and not the :id column
    # posts.first.address # => "1245 Foo Ln" instead of whatever it was
    #
    def self.synchronize(instances, keys = [primary_key])
      return if instances.empty?

      synchronize_instances(instances, keys) do |instance, fresh_attributes|
        instance.instance_variable_set :@attributes, fresh_attributes
        instance.clear_changes_information
      end
      instances
    end

    # Finds the records matching the passed in +instances+ on +keys+ and
    # yields each instance that has one together with the attributes of
    # its record, for the block to update the instance with. Returns the
    # instances that had a matching record.
    #
    # The records are looked up with a condition over the full key
    # combinations rather than one condition per key column, so rows whose
    # columns merely cross-product into a requested combination are never
    # returned. +nil+ values are matched with +IS NULL+, and combinations are
    # batched into separate queries when a single query would exceed the
    # connection's bind parameter limit instead of issuing a query per
    # instance. A scope the caller built the query with (e.g.
    # +Model.where(...).synchronize(...)+) is preserved, while the model's
    # default scope is still bypassed when +synchronize+ is called on the
    # class itself.
    def self.synchronize_instances(instances, keys) # :nodoc:
      return [] if instances.empty?

      klass = instances.first.class

      # Capture the persisted value of each key up front, before any instance
      # is refreshed. The in-memory value may have been changed (or set to
      # nil), but the lookup has to match the value the record was stored with.
      keys_by_instance = instances.map do |instance|
        keys.map { |key| instance.attribute_in_database(key) }
      end
      key_combinations = keys_by_instance.uniq
      batches = key_combination_batches(klass, keys, key_combinations)

      # When synchronize is called through a relation (e.g.
      # Model.where(...).synchronize(...)) the relation is registered as the
      # current scope, so it carries the caller's conditions, including the
      # default scope. Called on the class there is no current scope, and the
      # default scope is intentionally skipped, as synchronize used to do.
      scope_relation = klass.current_scope || klass.unscoped
      order = keys.map { |key| "#{key} ASC" }.join(",")
      table = klass.arel_table
      predicate_builder = klass.predicate_builder

      fresh_instances_by_key = batches.each_with_object({}) do |combinations, records_by_key|
        condition = key_combination_condition(table, predicate_builder, keys, combinations)
        # Build the key condition on an unscoped relation and merge it into the
        # caller's scope, so the default scope already embedded in the current
        # scope isn't applied a second time by chaining another #where onto it.
        lookup_relation = klass.unscoped.where(condition).merge(scope_relation)
        lookup_relation.order(order).each do |fresh_instance|
          key = keys.map { |key_column| fresh_instance.send(key_column) }
          records_by_key[key] ||= fresh_instance
        end
      end

      instances.each_with_index.select do |instance, index|
        matched_instance = fresh_instances_by_key[keys_by_instance[index]]

        next false unless matched_instance

        instance.instance_variable_set :@association_cache, {}
        # Aggregations is only included in models that call composed_of
        instance.send :clear_aggregation_cache if instance.respond_to?(:clear_aggregation_cache, true)
        yield instance, matched_instance.instance_variable_get(:@attributes)

        # Since the instance now accurately reflects the record in
        # the database, ensure that instance.persisted? is true.
        instance.instance_variable_set '@new_record', false
        instance.instance_variable_set '@destroyed', false
        true
      end.map(&:first)
    end
    private_class_method :synchronize_instances

    # Splits +key_combinations+ into groups whose lookup conditions stay
    # within the connection's bind parameter limit. A +nil+ value is queried
    # with +IS NULL+, so it does not consume a bind parameter. The budget is
    # measured against the key conditions alone: every batch must leave room
    # for the bind parameters contributed by the caller's scope, which is
    # merged onto each lookup, and a single key condition must always fit so a
    # combination with more non-NULL values than the limit can't wedge the
    # batcher into an infinite loop.
    def self.key_combination_batches(klass, keys, key_combinations)
      bind_limit = klass.connection.synchronize_bind_limit
      batches = []
      current_batch = []
      current_bind_count = 0

      key_combinations.each do |combination|
        bind_count = keys.zip(combination).count { |_key, value| !value.nil? }
        bind_count = bind_limit if bind_count > bind_limit

        if current_batch.any? && current_bind_count + bind_count > bind_limit
          batches << current_batch
          current_batch = []
          current_bind_count = 0
        end

        current_batch << combination
        current_bind_count += bind_count
      end

      batches << current_batch if current_batch.any?
      batches
    end
    private_class_method :key_combination_batches

    # Builds an OR of AND conditions matching exactly the passed in full key
    # +combinations+, using bind parameters and +IS NULL+ for +nil+ values.
    def self.key_combination_condition(table, predicate_builder, keys, combinations)
      combinations.map do |combination|
        keys.zip(combination).map do |key, value|
          predicate_builder.build(table[key], value)
        end.inject(&:and)
      end.inject(&:or)
    end
    private_class_method :key_combination_condition

    # See ActiveRecord::ConnectionAdapters::AbstractAdapter.synchronize
    def synchronize(instances, key = [ActiveRecord::Base.primary_key])
      self.class.synchronize(instances, key)
    end
  end
end
