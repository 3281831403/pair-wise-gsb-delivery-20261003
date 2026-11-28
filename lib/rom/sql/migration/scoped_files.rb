# frozen_string_literal: true

require_relative "runtime"
require_relative "step_recorder"
require_relative "scoped_migration"

module ROM
  module SQL
    module Migration
      # Shared behavior prepended into Sequel's migrators to make
      # dialect-scoped migrations gate-aware and to persist applied steps.
      #
      # The module deliberately leaves Sequel's file discovery, ordering and
      # `schema_migrations` bookkeeping untouched. It only:
      #
      # 1. exposes {#plan}, the exact entries that {#run} will apply;
      # 2. tells the connection {Runtime} which migration file is in flight;
      # 3. lets {ScopedMigration} record/forget its individual steps.
      #
      # @api private
      module ScopedFiles
        # Plain Sequel migrations are represented as a single shared plan
        # entry so plans look the same shape regardless of migration kind.
        #
        # @api private
        def plain_entry(filename, direction)
          ScopedMigration::PlanEntry.new(
            filename,
            direction,
            ScopedMigration::Step.new(
              ScopedMigration::SHARED_SCOPE,
              [],
              nil,
              0,
              nil,
              nil
            )
          )
        end

        # Resolve the entries a migration contributes in the given direction,
        # setting the runtime filename for scoped migrations.
        #
        # @api private
        def planned_entries(migration, filename, direction)
          if migration.is_a?(ScopedMigration)
            runtime = Runtime.fetch(db)
            return [plain_entry(filename, direction)] if runtime.nil?

            previous = runtime.current_filename
            runtime.current_filename = filename
            begin
              migration.plan(db, direction)
            ensure
              runtime.current_filename = previous
            end
          else
            [plain_entry(filename, direction)]
          end
        end

        # Run a block with the runtime pointed at `filename`. When no runtime
        # is installed (e.g. a bare `Sequel::Migrator` call) the block runs
        # untouched and scoped migrations simply behave like standalone
        # migrations.
        #
        # @api private
        def with_runtime(filename)
          runtime = Runtime.fetch(db)
          return yield if runtime.nil?

          previous = runtime.current_filename
          runtime.current_filename = filename
          begin
            yield
          ensure
            runtime.current_filename = previous
          end
        end

        # Prepended into `Sequel::TimestampMigrator`, which applies one
        # (migration, filename, direction) tuple at a time.
        #
        # @api private
        module Timestamp
          include ScopedFiles

          # @return [Array<ScopedMigration::PlanEntry>] entries that would run
          #
          # @api private
          def plan
            migration_tuples.flat_map do |migration, filename, direction|
              planned_entries(migration, filename, direction)
            end
          end

          # @return [Array<ScopedMigration::PlanEntry>] the executed entries
          #
          # @api private
          def run
            executed = []

            migration_tuples.each do |migration, filename, direction|
              entries = planned_entries(migration, filename, direction)

              apply_migration(migration, filename, direction)

              executed.concat(entries)
            end

            executed
          end

          private

          # @api private
          def apply_migration(migration, file_name, direction)
            if migration.is_a?(ScopedMigration)
              with_runtime(file_name) { super }
            else
              super
            end
          end
        end

        # Prepended into `Sequel::IntegerMigrator`, which zips migrations with
        # integer version numbers.
        #
        # @api private
        module Integer
          include ScopedFiles

          # @return [Array<ScopedMigration::PlanEntry>] entries that would run
          #
          # @api private
          def plan
            migrations.zip(version_numbers).flat_map do |migration, version|
              planned_entries(migration, File.basename(files[version]), direction)
            end
          end

          # Mirror Sequel's IntegerMigrator#run while setting the runtime
          # filename around scoped migrations and returning the executed plan.
          #
          # @return [Array<ScopedMigration::PlanEntry>] the executed entries
          #
          # @api private
          def run
            executed = []

            migrations.zip(version_numbers).each do |migration, version|
              filename = File.basename(files[version])
              entries = planned_entries(migration, filename, direction)

              checked_transaction(migration) do
                if migration.is_a?(ScopedMigration)
                  with_runtime(filename) { migration.apply(db, direction) }
                else
                  migration.apply(db, direction)
                end
                set_migration_version(up? ? version : version - 1)
              end

              executed.concat(entries)
            end

            executed
          end
        end
      end
    end
  end
end
