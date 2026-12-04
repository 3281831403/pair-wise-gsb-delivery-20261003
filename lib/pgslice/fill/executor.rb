module PgSlice
  module Fill
    # Thin adapter around the CLI helpers so plans only depend on a small
    # interface and can be driven by local doubles in tests.
    class Executor
      def initialize(runner)
        @runner = runner
      end

      def write(statement)
        runner.send(:log_sql, statement.render(method(:escape_literal)))
        unless runner.send(:dry_run?)
          begin
            runner.send(:execute, statement.sql, statement.binds)
          rescue PG::ServerError => e
            runner.send(:abort, "#{e.class.name}: #{e.message}")
          end
        end
      end

      def quote_ident(value)
        runner.send(:quote_ident, value)
      end

      def sql_date(time, cast)
        runner.send(:sql_date, time, cast)
      end

      def escape_literal(value)
        runner.send(:quote, value)
      end

      def dry_run?
        runner.dry_run?
      end

      def sleep(seconds)
        ::Kernel.sleep(seconds)
      end

      private

      attr_reader :runner
    end
  end
end
