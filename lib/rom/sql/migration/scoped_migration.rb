# frozen_string_literal: true

module ROM
  module SQL
    module Migration
      # A migration built from the scoped-migration DSL.
      #
      # A scoped migration is a sequence of steps:
      #
      # * plain steps (`up`/`down`/`change` at the top level) are shared by
      #   every dialect and keep Sequel's semantics;
      # * dialect steps declared with {ScopedMigrationDSL#dialect} only run on
      #   matching databases and always carry a paired up/down action.
      #
      # The class satisfies the same `apply(db, direction)` contract that
      # Sequel's runner expects and registers itself in
      # `Sequel::Migration.descendants`, so migration files do not need any
      # other loading support.
      #
      # @api private
      class ScopedMigration
        # One declarable unit inside a migration.
        #
        # @!attribute scope
        #   @return [String] stable identifier stored in the bookkeeping table
        # @!attribute dialects
        #   @return [Array<Symbol>] database types the step is restricted to;
        #     empty means the step is shared
        # @!attribute gate
        #   @return [Symbol, nil] optional selection switch
        # @!attribute position
        #   @return [Integer] declaration order, shared steps first
        #
        # @api private
        Step = Data.define(:scope, :dialects, :gate, :position, :up, :down) do
          # @return [Boolean] whether the step runs on every dialect
          #
          # @api private
          def shared?
            dialects.empty?
          end

          # @return [Symbol] dialect recorded for the step (`:any` for shared)
          #
          # @api private
          def dialect
            shared? ? :any : dialects.first
          end

          # Whether the step is selected for the given database type and
          # runtime selection gates.
          #
          # @param database_type [Symbol]
          # @param runtime [Runtime, nil]
          #
          # @api private
          def selected?(database_type, runtime)
            return false unless shared? || dialects.include?(database_type)
            return true if gate.nil?

            !runtime.nil? && runtime.gate_enabled?(gate)
          end
        end

        # One step paired with the migration file it belongs to and the
        # direction in which it will run.
        #
        # @api private
        PlanEntry = Data.define(:filename, :direction, :step) do
          # @api private
          def to_h
            { filename:, direction:, scope: step.scope }
          end
        end

        # The scope identifier used for the single shared step that plain
        # Sequel-style migrations produce.
        #
        # @api private
        SHARED_SCOPE = "shared"

        # @!attribute [r] steps
        #   @return [Array<Step>]
        attr_reader :steps

        # @api private
        def initialize(steps)
          @steps = steps
          Sequel::Migration.descendants << self
        end

        # Build a scoped migration through the DSL.
        #
        # @return [ScopedMigration]
        #
        # @api private
        def self.create(&block)
          new(ScopedMigrationDSL.new(&block).steps)
        end

        # Scoped migrations always opt into a transaction. Some adapters
        # (notably SQLite) otherwise report no transactional DDL support and
        # Sequel would run each migration without one, letting a failure in a
        # later dialect step survive together with its already-recorded
        # earlier step. Wrapping the whole migration keeps step records and
        # schema changes atomic, so a failed step never leaves a success
        # record behind and a retry resumes from the continuable position.
        #
        # @return [true]
        #
        # @api private
        def self.use_transactions
          true
        end

        # Instance-level counterpart consulted by Sequel's
        # `checked_transaction`.
        #
        # @return [true]
        #
        # @api private
        def use_transactions
          true
        end

        # Apply the selected steps in the given direction.
        #
        # When run through the ROM migrator a {Runtime} is present and each
        # executed step is recorded (up) or its record removed (down). Down
        # steps are resolved from the recorded scope rather than the current
        # selection configuration, so changing gates between apply and rollback
        # cannot resurrect a branch that was never applied.
        #
        # @param db [Sequel::Database]
        # @param direction [:up, :down]
        #
        # @api private
        def apply(db, direction)
          unless %i[up down].include?(direction)
            raise ArgumentError, "Invalid migration direction specified (#{direction.inspect})"
          end

          runtime = Runtime.fetch(db)

          selected = selected_steps(db, direction, runtime)
          selected = selected.reverse if direction == :down

          context = BlockContext.new(db)

          selected.each do |entry|
            action = entry.step.public_send(direction)
            context.instance_exec(&action) unless action.nil?

            persist(runtime, entry, direction)
          end
        end

        # The steps that would run in the given direction without executing
        # anything.
        #
        # @param db [Sequel::Database, #database_type]
        # @param direction [:up, :down]
        #
        # @return [Array<PlanEntry>]
        #
        # @api private
        def plan(db, direction = :up)
          runtime = Runtime.fetch(db)
          selected_steps(db, direction, runtime)
        end

        private

        # @api private
        def selected_steps(db, direction, runtime)
          database_type = db.database_type

          candidates =
            if direction == :up
              steps.select { |step| step.selected?(database_type, runtime) }
            else
              down_candidates(runtime)
            end

          filename = runtime && runtime.current_filename

          candidates.map { |step| PlanEntry.new(filename || "(inline)", direction, step) }
        end

        # Down candidates come from the recorded history when a runtime is
        # available; otherwise fall back to every defined step so direct
        # `migration.apply(db, :down)` calls keep working.
        #
        # @api private
        def down_candidates(runtime)
          return steps if runtime.nil? || runtime.recorder.nil?
          return steps if runtime.current_filename.nil?
          return steps unless runtime.recorder.recorded?(runtime.current_filename)

          recorded = runtime.recorder.recorded(runtime.current_filename).map { |row| row[:scope] }
          steps.select { |step| recorded.include?(step.scope) }
        end

        # @api private
        def persist(runtime, entry, direction)
          return if runtime.nil? || runtime.recorder.nil?
          return if runtime.current_filename.nil?

          case direction
          when :up then runtime.recorder.record(entry)
          when :down then runtime.recorder.forget(entry)
          end
        end
      end

      # DSL object used while evaluating a migration file.
      #
      # Plain `up`/`down`/`change` calls behave exactly like Sequel's DSL and
      # describe the shared step. `dialect` opens a {DialectScopeDSL} for a
      # dialect-exclusive paired step.
      #
      # @api private
      class ScopedMigrationDSL < BasicObject
        # BasicObject does not include Kernel, so expose `raise` explicitly.
        #
        # @api private
        def raise(...)
          ::Kernel.raise(...)
        end

        # @api private
        def initialize(&block)
          @shared_up = nil
          @shared_down = nil
          @dialect_steps = []

          instance_exec(&block)
        end

        # @return [Array<ScopedMigration::Step>]
        #
        # @api private
        def steps
          shared =
            if @shared_up.nil? && @shared_down.nil?
              []
            else
              [build_shared_step]
            end

          shared + @dialect_steps
        end

        # Define the shared up action.
        #
        # @api private
        def up(&block)
          unless @shared_up.nil?
            raise ::ROM::SQL::MigrationScopeError,
                  "the shared migration already defines an `up` block"
          end

          @shared_up = block
        end

        # Define the shared down action.
        #
        # @api private
        def down(&block)
          unless @shared_down.nil?
            raise ::ROM::SQL::MigrationScopeError,
                  "the shared migration already defines a `down` block"
          end

          @shared_down = block
        end

        # Define a reversible shared action, mirroring Sequel's `change`.
        #
        # @api private
        def change(&block)
          up(&block)
          @shared_down = ::Sequel::MigrationReverser.new.reverse(&block)
        end

        # Declare a step restricted to one or more database dialects.
        #
        # @example
        #   dialect(:postgres) do
        #     up { run "CREATE EXTENSION ..." }
        #     down { run "DROP EXTENSION ..." }
        #   end
        #
        # @param dialects [Array<Symbol>]
        # @param gate [Symbol, nil] optional selection switch
        #
        # @api private
        def dialect(*dialects, gate: nil, &block)
          if dialects.empty?
            raise ::ROM::SQL::MigrationScopeError,
                  "`dialect` requires at least one dialect"
          end

          scope_dsl = DialectScopeDSL.new(dialects, gate)
          scope_dsl.instance_exec(&block)
          scope_dsl.validate!

          @dialect_steps << scope_dsl.build_step(@dialect_steps.length)
        end

        private

        # @api private
        def build_shared_step
          ScopedMigration::Step.new(
            ScopedMigration::SHARED_SCOPE,
            [],
            nil,
            0,
            @shared_up,
            @shared_down
          )
        end
      end

      # DSL evaluated inside a `dialect` block. Both directions are mandatory,
      # keeping dialect-exclusive up and rollback actions paired.
      #
      # @api private
      class DialectScopeDSL < BasicObject
        # BasicObject does not include Kernel, so expose `raise` explicitly.
        #
        # @api private
        def raise(...)
          ::Kernel.raise(...)
        end

        # @api private
        def initialize(dialects, gate)
          @dialects = dialects.map(&:to_sym)
          @gate = gate && gate.to_sym
          @up = nil
          @down = nil
        end

        # @api private
        def up(&block)
          unless @up.nil?
            raise ::ROM::SQL::MigrationScopeError,
                  "dialect step #{identifier} already defines an `up` block"
          end

          @up = block
        end

        # @api private
        def down(&block)
          unless @down.nil?
            raise ::ROM::SQL::MigrationScopeError,
                  "dialect step #{identifier} already defines a `down` block"
          end

          @down = block
        end

        # A reversible dialect step: the block is used for up and reversed by
        # Sequel's reverser for down.
        #
        # @api private
        def change(&block)
          up(&block)
          @down = ::Sequel::MigrationReverser.new.reverse(&block)
        end

        # Raise unless both directions were declared.
        #
        # @api private
        def validate!
          if @up.nil?
            raise ::ROM::SQL::MigrationScopeError,
                  "dialect step #{identifier} is missing an `up` block"
          end
          if @down.nil?
            raise ::ROM::SQL::MigrationScopeError,
                  "dialect step #{identifier} is missing a `down` block"
          end
        end

        # @param index [Integer] zero-based index among dialect steps
        #
        # @api private
        def build_step(index)
          ScopedMigration::Step.new(
            "#{identifier}##{index + 1}",
            @dialects,
            @gate,
            index + 1,
            @up,
            @down
          )
        end

        private

        # @api private
        def identifier
          name = @dialects.join("+")
          name += ":#{@gate}" unless @gate.nil?
          name
        end
      end

      # Evaluation context for migration step blocks.
      #
      # Sequel's classic `Sequel::Migration` evaluates blocks on an object that
      # forwards every unknown method to the database, so blocks can call
      # `create_table`, `run`, `alter_table` and friends directly. This context
      # reproduces that behavior for scoped steps.
      #
      # @api private
      class BlockContext
        # @api private
        def initialize(db)
          @db = db
        end

        # Forward schema and query DSL calls to the underlying database.
        #
        # @api private
        def method_missing(method, *args, &block)
          @db.public_send(method, *args, &block)
        end
        ruby2_keywords(:method_missing) if respond_to?(:ruby2_keywords, true)

        # @api private
        def respond_to_missing?(method, include_private = false)
          @db.respond_to?(method, include_private) || super
        end
      end
    end
  end
end

