module StrongMigrations
  class SafetyScope
    attr_reader :owner

    def initialize(owner)
      @owner = owner
      @active = true
    end

    def active?
      @active
    end

    def deactivate
      @active = false
    end
  end

  class Checker
    include Checks
    include SafeMethods

    attr_accessor :direction, :transaction_disabled, :timeouts_set

    class << self
      attr_writer :safe

      def safe
        class_safety_assured? || @safe
      end

      def safety_assured
        scope = class_safety_scope
        scope[:depth] += 1
        begin
          yield
        ensure
          scope[:depth] -= 1
          remove_class_safety_scope if scope[:depth].zero?
        end
      end

      def with_propagated_scope(scope)
        stack = propagation_stack
        stack.push(scope)
        yield
      ensure
        stack.pop
        remove_propagation_stack if stack.empty?
      end

      def propagated_scope
        propagation_stack&.last
      end

      private

      def class_safety_assured?
        scope = Thread.current[:strong_migrations_class_safety_scopes]&.[](Fiber.current)
        (scope && scope[:depth]&.positive?) || false
      end

      def class_safety_scope
        scopes = Thread.current[:strong_migrations_class_safety_scopes] ||= {}
        scopes[Fiber.current] ||= { depth: 0 }
      end

      def remove_class_safety_scope
        scopes = Thread.current[:strong_migrations_class_safety_scopes]
        return unless scopes

        scopes.delete(Fiber.current)
        Thread.current[:strong_migrations_class_safety_scopes] = nil if scopes.empty?
      end

      def propagation_stack
        scopes = Thread.current[:strong_migrations_propagation_scopes] ||= {}
        scopes[Fiber.current] ||= []
      end

      def remove_propagation_stack
        scopes = Thread.current[:strong_migrations_propagation_scopes]
        return unless scopes

        scopes.delete(Fiber.current)
        Thread.current[:strong_migrations_propagation_scopes] = nil if scopes.empty?
      end
    end

    def initialize(migration)
      @migration = migration
      reset
      @inherited_safety_scope = self.class.propagated_scope
    end

    def reset
      @new_tables = []
      @new_columns = []
      @timeouts_set = false
      @committed = false
      @transaction_disabled = false
      @skip_retries = false
      @safety_assured_depth = 0
      @safety_scopes = []
      @inherited_safety_scope = nil
    end

    def safety_assured
      scope = SafetyScope.new(self)
      @safety_scopes << scope
      @safety_assured_depth += 1
      begin
        yield
      ensure
        @safety_assured_depth -= 1
        scope.deactivate
        @safety_scopes.delete(scope)
      end
    end

    def safety_assured?
      return true if @safety_assured_depth.positive?

      @inherited_safety_scope&.active? || false
    end

    def active_safety_scope
      @safety_scopes.last || @inherited_safety_scope
    end

    def perform(method, *args, &block)
      return yield if skip?

      check_adapter
      check_version_supported
      set_timeouts
      check_lock_timeout

      if !safe? || safe_by_default_method?(method)
        # TODO better pattern
        # see checks.rb for methods
        case method
        when :add_check_constraint
          check_add_check_constraint(*args)
        when :add_column
          check_add_column(*args)
        when :add_exclusion_constraint
          check_add_exclusion_constraint(*args)
        when :add_foreign_key
          check_add_foreign_key(*args)
        when :add_index
          check_add_index(*args)
        when :add_reference, :add_belongs_to
          check_add_reference(method, *args)
        when :add_unique_constraint
          check_add_unique_constraint(*args)
        when :change_column
          check_change_column(*args)
        when :change_column_default
          check_change_column_default(*args)
        when :change_column_null
          check_change_column_null(*args)
        when :change_table
          check_change_table
        when :create_join_table
          check_create_join_table(*args)
        when :create_table
          check_create_table(*args)
        when :execute
          check_execute
        when :remove_column, :remove_columns, :remove_timestamps, :remove_reference, :remove_belongs_to
          check_remove_column(method, *args)
        when :remove_index
          check_remove_index(*args)
        when :rename_column
          check_rename_column
        when :rename_enum_value
          check_rename_enum_value(*args)
        when :rename_schema
          check_rename_schema
        when :rename_table
          check_rename_table
        when :validate_check_constraint
          check_validate_check_constraint
        when :validate_foreign_key
          check_validate_foreign_key
        when :commit_db_transaction
          # if committed, likely no longer in DDL transaction
          # and no longer eligible to be retried at migration level
          # okay to have false positives
          @committed = true
        end

        if !safe?
          # custom checks
          StrongMigrations.checks.each do |check|
            @migration.instance_exec(method, args, &check)
          end
        end
      end

      result =
        if retry_lock_timeouts?(method)
          # TODO figure out how to handle methods that generate multiple statements
          # like add_reference(table, ref, index: {algorithm: :concurrently})
          # lock timeout after first statement will cause retry to fail
          retry_lock_timeouts { perform_method(method, *args, &block) }
        else
          perform_method(method, *args, &block)
        end

      # outdated statistics + a new index can hurt performance of existing queries
      if StrongMigrations.auto_analyze && direction == :up && adds_index?(method, *args)
        adapter.analyze_table(args[0])
      end

      result
    end

    def perform_method(method, *args)
      if StrongMigrations.remove_invalid_indexes && direction == :up && method == :add_index && postgresql?
        remove_invalid_index_if_needed(*args)
      end
      yield
    end

    def retry_lock_timeouts(check_committed: false)
      retries = 0
      begin
        yield
      rescue ActiveRecord::LockWaitTimeout => e
        if retries < StrongMigrations.lock_timeout_retries && !(check_committed && @committed)
          retries += 1
          delay = StrongMigrations.lock_timeout_retry_delay
          @migration.say("Lock timeout. Retrying in #{delay} seconds...")
          sleep(delay)
          retry
        end
        raise e
      end
    end

    def version_safe?
      version && version <= StrongMigrations.start_after
    end

    def skip?
      StrongMigrations.skipped_databases.map(&:to_s).include?(db_config_name)
    end

    def set_transaction_timeout
      return if defined?(@transaction_timeout_set)

      if StrongMigrations.transaction_timeout
        adapter.set_transaction_timeout(StrongMigrations.transaction_timeout)
      end

      @transaction_timeout_set = true
    end

    private

    def check_adapter
      return if defined?(@adapter_checked)

      if adapter.instance_of?(Adapters::AbstractAdapter)
        warn "[strong_migrations] Unsupported adapter: #{connection.adapter_name}. Use StrongMigrations.skip_database(#{db_config_name.to_sym.inspect}) to silence this warning."
      end

      @adapter_checked = true
    end

    def check_version_supported
      return if defined?(@version_checked)

      min_version = adapter.min_version
      if min_version
        version = adapter.server_version
        if version < Gem::Version.new(min_version)
          raise UnsupportedVersion, "#{adapter.name} version (#{version}) not supported in this version of Strong Migrations (#{StrongMigrations::VERSION})"
        end
      end

      @version_checked = true
    end

    def set_timeouts
      return if @timeouts_set

      if StrongMigrations.statement_timeout
        adapter.set_statement_timeout(StrongMigrations.statement_timeout)
      end
      if StrongMigrations.lock_timeout
        adapter.set_lock_timeout(StrongMigrations.lock_timeout)
      end

      @timeouts_set = true
    end

    def check_lock_timeout
      return if defined?(@lock_timeout_checked)

      if StrongMigrations.lock_timeout_limit
        adapter.check_lock_timeout(StrongMigrations.lock_timeout_limit)
      end

      @lock_timeout_checked = true
    end

    def safe?
      return true if safety_assured?

      self.class.safe ||
        ENV["SAFETY_ASSURED"] ||
        (direction == :down && !StrongMigrations.check_down) ||
        version_safe? ||
        @migration.reverting?
    end

    def version
      @migration.version
    end

    def adapter
      @adapter ||= begin
        cls =
          case connection.adapter_name
          when /postg/i # PostgreSQL, PostGIS
            Adapters::PostgreSQLAdapter
          when /mysql|trilogy/i
            if connection.try(:mariadb?)
              Adapters::MariaDBAdapter
            else
              Adapters::MySQLAdapter
            end
          else
            Adapters::AbstractAdapter
          end

        cls.new(self)
      end
    end

    def connection
      @migration.connection
    end

    def db_config_name
      connection.pool.db_config.name
    end

    def retry_lock_timeouts?(method)
      (
        StrongMigrations.lock_timeout_retries > 0 &&
        !in_transaction? &&
        method != :transaction &&
        !@skip_retries
      )
    end

    def without_retries
      previous_value = @skip_retries
      begin
        @skip_retries = true
        yield
      ensure
        @skip_retries = previous_value
      end
    end

    def adds_index?(method, *args)
      case method
      when :add_index
        true
      when :add_reference, :add_belongs_to
        options = args.extract_options!
        !!options.fetch(:index, true)
      else
        false
      end
    end

    # REINDEX INDEX CONCURRENTLY leaves a new invalid index if it fails, so use remove_index instead
    def remove_invalid_index_if_needed(*args)
      options = args.extract_options!

      # ensures has same options as existing index
      # check args to avoid errors with index_exists?
      return unless args.size == 2 && connection.index_exists?(*args, **options.merge(valid: false))

      table, columns = args
      index_name = options.fetch(:name, connection.index_name(table, columns))

      @migration.say("Attempting to remove invalid index")
      without_retries do
        # TODO pass index schema for extra safety?
        @migration.remove_index(table, **{name: index_name}.merge(options.slice(:algorithm)))
      end
    end
  end
end
