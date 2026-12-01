# frozen_string_literal: true

require 'set'

module RuboCop
  # Handles caching of configurations and association of inspected
  # ruby files to configurations.
  class ConfigStore
    # The outcome of refreshing one project configuration. `:stale` means the
    # configuration from the previous successful parse is still in effect.
    RefreshEntry = Struct.new(:path, :config, :status, :error, :dependencies) do
      def fresh?
        status == :fresh
      end

      def stale?
        status == :stale
      end

      alias updated? fresh?
      alias complete? fresh?
      alias fallback? stale?

      def source
        config&.loaded_path
      end
    end

    # The per-project result of a refresh. The configuration itself is still
    # read through the regular `for_file`/`for_dir`/`for` entry points.
    class RefreshResult
      include Enumerable

      attr_reader :entries

      def initialize(entries)
        @entries = entries.freeze
      end

      def each(&block)
        entries.each(&block)
      end

      def size
        entries.size
      end

      alias length size

      def empty?
        entries.empty?
      end

      def updated
        entries.select(&:fresh?)
      end

      def stale
        entries.select(&:stale?)
      end

      def updated_paths
        updated.map(&:path)
      end

      def stale_paths
        stale.map(&:path)
      end

      def success?
        stale.empty?
      end

      alias complete? success?

      def failure?
        !success?
      end

      def for_path(path)
        expanded_path = File.expand_path(path)
        entries.find { |entry| entry.path == expanded_path }
      end

      def to_h
        entries.to_h { |entry| [entry.path, entry] }
      end
    end

    attr_reader :validated
    alias validated? validated

    def initialize
      # @options_config stores a config that is specified in the command line.
      # This takes precedence over configs located in any directories
      @options_config = nil

      # @path_cache maps directories to configuration paths. We search
      # for .rubocop.yml only if we haven't already found it for the
      # given directory.
      @path_cache = {}

      # @object_cache maps configuration file paths to refresh entries, which
      # retain the configuration, its dependencies, and whether it is stale.
      @object_cache = {}

      # By default the config is validated before it can be used.
      @validated = true
    end

    def apply_options!(options)
      self.options_config = options[:config] if options[:config]
      force_default_config! if options[:force_default_config]
    end

    def options_config=(options_config)
      loaded_config = ConfigLoader.load_file(options_config)
      @options_config = ConfigLoader.merge_with_default(loaded_config, options_config)
    end

    def force_default_config!
      @options_config = ConfigLoader.apply_default_overrides(ConfigLoader.default_configuration)
    end

    def unvalidated
      @validated = false
      self
    end

    def for_file(file)
      for_dir(File.dirname(file))
    end

    def for_pwd
      for_dir(PathUtil.pwd)
    end

    # If type (file/dir) is known beforehand,
    # prefer using #for_file or #for_dir for improved performance
    def for(file_or_dir)
      dir = if File.directory?(file_or_dir)
              file_or_dir
            else
              File.dirname(file_or_dir)
            end
      for_dir(dir)
    end

    def for_dir(dir)
      return @options_config if @options_config

      @path_cache[dir] ||= ConfigLoader.configuration_file_for(dir)
      path = @path_cache[dir]
      entry = entry_for(path) || load_entry(path, dir)
      entry.config
    end

    # Refreshes the configurations affected by the given files. Pass one or more
    # changed paths, an array of paths, or nothing to refresh every cached
    # configuration. A configuration is affected when one of the files it was
    # resolved from changed, or when a newly created/deleted config file changes
    # which project config a cached directory resolves to. Unaffected projects
    # are not parsed again.
    #
    # If a project can no longer be parsed, its previous configuration remains
    # active and the result reports that project as stale. Other projects are
    # refreshed independently.
    def refresh(*changed_paths)
      return RefreshResult.new([]) if @options_config

      changed_paths = if changed_paths.empty? || changed_paths.compact.empty?
                        known_dependencies
                      else
                        normalize_changed_paths(changed_paths)
                      end
      fallback_entries = refresh_config_paths(changed_paths)
      affected = affected_config_paths(changed_paths, fallback_entries)
      entries = affected.map do |path|
        refresh_entry(path, fallback_entries[path] || entry_for(path))
      end

      RefreshResult.new(entries)
    end

    def status_for_file(file)
      status_for_dir(File.dirname(file))
    end

    # Returns `:fresh` when the latest parse succeeded, `:stale` when the
    # previous usable configuration is still in effect, or `nil` if the
    # directory has not been read yet.
    def status_for_dir(dir)
      return :fresh if @options_config

      path = @path_cache[dir]
      entry_for(path)&.status
    end

    def status_for(file_or_dir)
      status_for_dir(directory_for(file_or_dir))
    end

    def dependencies_for_file(file)
      dependencies_for_dir(File.dirname(file))
    end

    # Returns every configuration file read while resolving the directory,
    # including inherited files and higher-level exclusion configs.
    def dependencies_for_dir(dir)
      path = @path_cache[dir]
      entry_for(path)&.dependencies&.to_a
    end

    private

    def load_entry(path, dir = File.dirname(path))
      print "For #{dir}: " if ConfigLoader.debug?
      dependencies = Set.new
      config = ConfigLoader.collect_dependencies(dependencies) do
        ConfigLoader.configuration_from_file(path, check: validated?)
      end
      @object_cache[path] = RefreshEntry.new(path, config, :fresh, nil, dependencies.freeze)
    end

    def entry_for(path)
      @object_cache[path]
    end

    def normalize_changed_paths(changed_paths)
      Array(changed_paths).flatten.compact.map { |path| File.expand_path(path) }.uniq
    end

    def known_dependencies
      @object_cache.each_with_object(Set.new) do |(_path, entry), dependencies|
        dependencies.merge(entry.dependencies)
      end
    end

    def refresh_config_paths(changed_paths)
      return {} unless config_path_may_change?(changed_paths)

      fallback_entries = {}
      @path_cache.keys.each do |dir|
        old_path = @path_cache[dir]
        new_path = ConfigLoader.configuration_file_for(dir)
        next if new_path == old_path

        @path_cache[dir] = new_path
        fallback_entries[new_path] ||= entry_for(new_path) || entry_for(old_path)
      end
      fallback_entries
    end

    def config_path_may_change?(changed_paths)
      changed_paths.any? do |path|
        File.basename(path) == ConfigFinder::DOTFILE ||
          File.basename(path) == ConfigFinder::XDG_CONFIG
      end
    end

    def affected_config_paths(changed_paths, fallback_entries)
      affected = @object_cache.each_with_object(Set.new) do |(path, entry), paths|
        paths << path if (entry.dependencies & changed_paths).any?
      end
      affected.merge(fallback_entries.keys)
      active_paths = @path_cache.values.to_set
      affected.select { |path| active_paths.include?(path) }
    end

    def directory_for(file_or_dir)
      File.directory?(file_or_dir) ? file_or_dir : File.dirname(file_or_dir)
    end

    def refresh_entry(path, previous)
      dependencies = Set.new
      config = ConfigLoader.collect_dependencies(dependencies) do
        ConfigLoader.configuration_from_file(path, check: validated?)
      end
      @object_cache[path] = RefreshEntry.new(path, config, :fresh, nil, dependencies.freeze)
    rescue StandardError, ScriptError => error
      dependencies << path
      stale_entry(path, previous, dependencies, error)
    end

    def stale_entry(path, previous, dependencies, error)
      entry = RefreshEntry.new(path, previous&.config, :stale, error, dependencies.freeze)
      previous ? @object_cache[path] = entry : @object_cache.delete(path)
      entry
    end
  end
end
