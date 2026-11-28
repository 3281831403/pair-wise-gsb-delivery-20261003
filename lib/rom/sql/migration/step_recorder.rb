# frozen_string_literal: true

module ROM
  module SQL
    module Migration
      # Persists the scoped steps that were actually applied to a database.
      #
      # Sequel's own `schema_migrations` table only remembers whole migration
      # files. A scoped migration may skip some of its steps depending on the
      # database dialect and the selection gates in effect at apply time. The
      # recorder keeps one row per applied step so a rollback driven by a
      # differently configured migrator still reverses exactly the branches
      # that were originally applied, and never a branch that was skipped.
      #
      # Every write happens inside Sequel's per-migration transaction, so a
      # failing step is rolled back together with its (would-be) record.
      #
      # @api private
      class StepRecorder
        # @!attribute [r] db
        #   @return [Sequel::Database]
        attr_reader :db

        # @api private
        def initialize(db)
          @db = db
          @dataset = nil
        end

        # The table holding applied step records.
        #
        # @return [Symbol]
        #
        # @api private
        def table
          :rom_schema_migration_steps
        end

        # Ensure the bookkeeping table exists. Safe to call repeatedly.
        #
        # @api private
        def ensure_table
          db.create_table?(table) do
            String :filename, null: false
            String :scope, null: false
            String :dialect, null: false
            String :gate, null: false
            Integer :position, null: false
            Time :applied_at, null: false
            primary_key %i[filename scope]
          end

          self
        end

        # Remember that a step was applied.
        #
        # @param entry [#to_h] a planned migration entry
        #
        # @api private
        def record(entry)
          ensure_table

          step = entry.step

          dataset.insert(
            filename: entry.filename,
            scope: step.scope,
            dialect: step.dialect.to_s,
            gate: step.gate.to_s,
            position: step.position,
            applied_at: Time.now.utc
          )
        end

        # Forget a previously applied step.
        #
        # @param entry [#to_h] a planned migration entry
        #
        # @api private
        def forget(entry)
          ensure_table

          dataset
            .where(filename: entry.filename, scope: entry.step.scope)
            .delete
        end

        # All recorded steps for a migration file, in the order they were
        # applied.
        #
        # @return [Array<Hash>]
        #
        # @api private
        def recorded(filename)
          ensure_table

          dataset
            .where(filename: filename)
            .order(:position)
            .map(&:dup)
        end

        # Whether any steps were recorded for the migration file.
        #
        # @api private
        def recorded?(filename)
          ensure_table

          dataset.where(filename: filename).any?
        end

        # Number of recorded steps for the migration file.
        #
        # @api private
        def recorded_count(filename)
          ensure_table

          dataset.where(filename: filename).count
        end

        private

        # @api private
        def dataset
          @dataset ||= db.from(table)
        end
      end
    end
  end
end
