# frozen_string_literal: true

module ROM
  module SQL
    module Migration
      # Per-connection state shared between the migrator and scoped
      # migrations while a migration run is in progress.
      #
      # A runtime is installed on the Sequel database object so that
      # {ScopedMigration} instances can reach the currently configured
      # selection gates and the filename of the migration being applied
      # without changing Sequel's `apply(db, direction)` contract.
      #
      # @api private
      class Runtime
        KEY = :rom_sql_migration_runtime

        # Install a runtime on the given database, replacing any previous one.
        #
        # @return [Runtime]
        #
        # @api private
        def self.install(db, **options)
          runtime = new(**options)
          db.instance_variable_set(:"@#{KEY}", runtime)
          runtime
        end

        # @return [Runtime, nil] the runtime installed on the database, if any
        #
        # @api private
        def self.fetch(db)
          db.instance_variable_get(:"@#{KEY}")
        end

        # @!attribute [r] gates
        #   @return [Hash{Symbol => Boolean}] selection switches consulted by
        #     gated dialect steps
        attr_reader :gates

        # @!attribute [r] recorder
        #   @return [StepRecorder] persists which scoped steps were applied
        attr_reader :recorder

        # @!attribute [rw] current_filename
        #   @return [String, nil] basename of the migration being applied
        attr_accessor :current_filename

        # @api private
        def initialize(gates: EMPTY_HASH, recorder: nil)
          @gates = gates.transform_keys(&:to_sym)
          @recorder = recorder
          @current_filename = nil
        end

        # Whether a gate with the given name is switched on. Missing gates
        # default to off, which keeps opt-in steps disabled unless explicitly
        # enabled.
        #
        # @api private
        def gate_enabled?(name)
          gates.fetch(name.to_sym, false)
        end
      end
    end
  end
end
