module StrongMigrations
  module Migration
    def migrate(direction)
      strong_migrations_checker.direction = direction
      super
      connection.begin_db_transaction if strong_migrations_checker.transaction_disabled
    end

    def method_missing(method, *args)
      return super if is_a?(ActiveRecord::Schema) || is_a?(ActiveRecord::Schema::Definition)

      catch(:safe) do
        strong_migrations_checker.perform(method, *args) do
          super
        end
      end
    end
    # same as ActiveRecord::Migration
    ruby2_keywords(:method_missing)

    def revert(*)
      if strong_migrations_checker.version_safe?
        safety_assured { super }
      else
        super
      end
    end

    def safety_assured
      strong_migrations_checker.class.safety_assured do
        yield
      end
    end

    def warn(*messages, **options)
      checker = strong_migrations_checker
      if checker.current_check
        messages = messages.map { |message| strong_migrations_attribute(message, checker.current_check, checker.migration_source) }
      end
      super(*messages, **options)
    end

    def stop!(message, header: nil, check_name: nil, check_type: nil)
      checker = strong_migrations_checker
      check = checker.current_check
      check_name ||= check&.name
      check_type ||= "custom" if check
      header ||= check ? "Custom check" : "Dangerous operation detected"

      details = []
      if check
        details << "rule: #{check.qualified_name}"
      elsif check_name
        details << "rule: #{check_type}:#{check_name}"
      end
      details << "migration: #{checker.migration_source}"
      header = "#{header} [#{details.join(", ")}]" unless details.empty?

      error = StrongMigrations::UnsafeMigration.new(
        "\n=== #{header} #strong_migrations ===\n\n#{message}\n",
        check: check || check_name,
        check_name: check_name,
        check_type: check_type,
        migration: checker.migration_source,
        migration_version: checker.migration_version
      )
      raise error
    end

    private

    def strong_migrations_checker
      @strong_migrations_checker ||= StrongMigrations::Checker.new(self)
    end

    def strong_migrations_attribute(message, check, source)
      "#{message} [strong_migrations rule: #{check.qualified_name}, migration: #{source}]"
    end
  end
end
