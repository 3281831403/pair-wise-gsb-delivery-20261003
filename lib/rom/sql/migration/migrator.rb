# frozen_string_literal: true

require 'pathname'

require 'rom/types'
require 'rom/initializer'

require 'rom/sql/migration/runner'
require 'rom/sql/migration/inline_runner'
require 'rom/sql/migration/writer'
require 'rom/sql/migration/runtime'
require 'rom/sql/migration/step_recorder'
require 'rom/sql/migration/scoped_migration'

Sequel.extension :sql_migrations

module ROM
  module SQL
    module Migration
      # @api private
      class Migrator
        extend Initializer

        DEFAULT_PATH = 'db/migrate'
        VERSION_FORMAT = '%Y%m%d%H%M%S'
        DEFAULT_INFERRER = Schema::Inferrer.new.suppress_errors.freeze

        # Minimal stand-in for a gateway while migration files are loaded.
        # Migration files call `ROM::SQL.migration` without arguments, which
        # forwards to the current gateway; when the migrator is used directly
        # (without a ROM container) this trap supplies the DSL entry point.
        #
        # @api private
        class GatewayTrap
          # @api private
          def initialize(migrator)
            @migrator = migrator
          end

          # @api private
          def migration(&block)
            @migrator.migration(&block)
          end
        end

        param :connection

        option :path, type: ROM::Types.Nominal(Pathname), default: -> { DEFAULT_PATH }

        option :inferrer, default: -> { DEFAULT_INFERRER }

        # Selection switches consulted by gated dialect steps. The hash is
        # captured per migrator; per-run overrides may be passed to {#run}.
        #
        # @api private
        option :gates, type: ROM::Types.Nominal(Hash), default: -> { EMPTY_HASH }

        # @api private
        def run(options = {})
          sequel_options, runtime_gates = split_options(options)

          with_runtime(runtime_gates) do
            Sequel::Migrator.run(connection, path.to_s, sequel_options)
          end
        end

        # The scoped steps the migrator would apply, without touching the
        # database schema. The returned entries match exactly what {#run}
        # would execute for the same options, including direction, so a plan
        # can be compared against a subsequent run.
        #
        # @param options [Hash] same options as {#run}
        #
        # @return [Array<ROM::SQL::Migration::ScopedMigration::PlanEntry>]
        #
        # @api private
        def plan(options = {})
          sequel_options, runtime_gates = split_options(options)

          with_runtime(runtime_gates) do
            migrator = Sequel::Migrator
              .migrator_class(path.to_s)
              .new(connection, path.to_s, sequel_options)

            migrator.plan
          end
        end

        # @api private
        def pending?
          ROM::SQL.with_gateway(GatewayTrap.new(self)) do
            !Sequel::Migrator.is_current?(connection, path.to_s)
          end
        end

        # @api private
        def migration(&)
          ScopedMigration.create(&)
        end

        # @api private
        def create_file(name, version = generate_version, **options)
          sequence = options[:sequence] ? '%03d' % options[:sequence] : nil
          filename = "#{version}#{sequence}_#{name}.rb"
          content = options[:content] || migration_file_content
          path = options[:path] || self.path
          dirname = Pathname(path)
          fullpath = dirname.join(filename)

          FileUtils.mkdir_p(dirname)
          File.write(fullpath, content)

          fullpath
        end

        # @api private
        def generate_version
          Time.now.utc.strftime(VERSION_FORMAT)
        end

        # @api private
        def migration_file_content
          File.read(Pathname(__FILE__).dirname.join('template.rb').realpath)
        end

        # @api private
        def auto_migrate!(gateway, schemas, options = EMPTY_HASH)
          diff_finder = SchemaDiff.new(gateway.database_type)

          changes = schemas.map { |target|
            empty = SQL::Schema.define(target.name)
            current = target.with(**inferrer.(empty, gateway))

            diff_finder.(current, target)
          }.reject(&:empty?)

          runner = migration_runner(options)
          runner.(changes)
        end

        # @api private
        def migration_runner(options)
          if options[:inline]
            Runner.new(InlineRunner.new(connection))
          else
            counter = 0
            writer = Writer.new do |name, content|
              create_file(name, **options, content: content, sequence: counter)
              counter += 1
            end

            Runner.new(writer)
          end
        end

        # Separate ROM-specific options from the options Sequel's migrator
        # understands. `gates` is ROM-only and must not leak into Sequel.
        #
        # @api private
        def split_options(options)
          sequel_options = options.dup
          runtime_gates = sequel_options.delete(:gates) || gates

          [sequel_options, runtime_gates]
        end

        # Install a per-connection runtime for the duration of a run or a plan
        # computation. Per-call `gates` take precedence over the migrator's
        # configured gates.
        #
        # @api private
        def with_runtime(runtime_gates)
          recorder = StepRecorder.new(connection)
          # Create the bookkeeping table up front, outside any per-migration
          # transaction, so it survives a later rolled-back migration and the
          # recorded state stays queryable after failures.
          recorder.ensure_table

          Runtime.install(connection, gates: runtime_gates, recorder: recorder)

          ROM::SQL.with_gateway(GatewayTrap.new(self)) do
            yield
          end
        ensure
          connection.remove_instance_variable(:@rom_sql_migration_runtime) if
            connection.instance_variable_defined?(:@rom_sql_migration_runtime)
        end
      end
    end
  end
end
