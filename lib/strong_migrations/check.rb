module StrongMigrations
  class Check
    attr_reader :name, :block, :databases, :start_after, :start_at, :end_before, :end_at, :versions, :options

    def initialize(name = nil, block: nil, **options, &check_block)
      scope = options.delete(:scope)
      options = scope.merge(options) if scope.is_a?(Hash)

      @name = name || options.delete(:name) || options.delete(:id) || options.delete(:identifier) ||
        options.delete(:check_name) || options.delete(:key)
      @block = block || check_block || options.delete(:block) || options.delete(:check)
      raise ArgumentError, "no check block given" unless @block

      @databases = normalize_databases(
        options.delete(:databases) ||
        options.delete(:database) ||
        options.delete(:database_name) ||
        options.delete(:db_name) ||
        options.delete(:connections) ||
        options.delete(:connection) ||
        options.delete(:db) ||
        options.delete(:db_config) ||
        options.delete(:db_config_name) ||
        (scope unless scope.is_a?(Hash))
      )
      @start_after = options.delete(:start_after) || options.delete(:after)
      @start_at = options.delete(:start_at) || options.delete(:from) || options.delete(:at_least) ||
        options.delete(:start_version) || options.delete(:migration_version)
      @end_before = options.delete(:end_before) || options.delete(:before)
      @end_at = options.delete(:end_at) || options.delete(:until) || options.delete(:at_most)
      @versions = options.delete(:versions)

      version = options.delete(:version)
      unless version.nil?
        case version
        when Range, Array, Proc
          @versions = version
        else
          @start_at ||= version
        end
      end

      @minimum_version = options.delete(:minimum_version) || options.delete(:min_version)
      @maximum_version = options.delete(:maximum_version) || options.delete(:max_version)
      @condition = options.delete(:if)
      @options = options
    end

    # Kept as an alias for integrations that prefer "identifier".
    def identifier
      name
    end
    alias_method :id, :identifier
    alias_method :check_name, :identifier

    def call(migration, method, args)
      migration.instance_exec(method, args, &block)
    end

    def applicable?(database = nil, version = nil, **context)
      database = context[:database] || context[:db_config_name] || context[:connection_name] if database.nil?
      version = context[:version] if version.nil? && context.key?(:version)

      database_matches?(database) && version_matches?(version, context)
    end
    alias_method :match?, :applicable?

    def display_name
      name.nil? ? "(unnamed)" : name.to_s
    end

    def database
      databases&.size == 1 ? databases.first : databases
    end

    def version
      versions || start_at || start_after
    end

    def qualified_name
      name.nil? ? "custom:unnamed" : "custom:#{name}"
    end

    private

    def normalize_databases(value)
      return nil if value.nil?

      value.is_a?(Array) ? value : [value]
    end

    def database_matches?(database)
      return true if databases.nil?
      return false if database.nil?

      databases.any? do |expected|
        case expected
        when Regexp
          expected.match?(database.to_s)
        when Proc
          expected.arity == 0 ? expected.call : expected.call(database)
        else
          expected.to_s == database.to_s
        end
      end
    end

    def version_matches?(version, context)
      return true if no_version_scope?
      return false if version.nil?

      version = version_number(version)
      return false unless version

      return false if @start_after && version <= version_number(@start_after)
      return false if @start_at && version < version_number(@start_at)
      return false if @minimum_version && version < version_number(@minimum_version)
      return false if @end_before && version >= version_number(@end_before)
      return false if @end_at && version > version_number(@end_at)
      return false if @maximum_version && version > version_number(@maximum_version)

      if versions
        case versions
        when Proc
          return !!versions.call(version, context)
        when Range
          return versions.cover?(version) || versions.cover?(version.to_s)
        when Array
          return versions.any? { |candidate| version_number(candidate) == version }
        else
          return version_number(versions) == version
        end
      end

      if @condition
        return !!(@condition.arity == 0 ? @condition.call : @condition.call(version, context))
      end

      true
    end

    def no_version_scope?
      @start_after.nil? && @start_at.nil? && @end_before.nil? && @end_at.nil? &&
        @minimum_version.nil? && @maximum_version.nil? && versions.nil? && @condition.nil?
    end

    def version_number(value)
      return value if value.is_a?(Numeric)

      value.to_s[/\d+(?:\.\d+)?/]&.to_f
    end
  end
end
