# frozen_string_literal: true

# These specs use a local, in-memory connection double instead of a real
# PostgreSQL instance, so that the exact settings and query order sent to the
# connection can be asserted deterministically.

require 'minitest/autorun'
require 'pg'
require 'que'

# Que::Connection.wrap uses `case conn when PG::Connection`, so teach the real
# class to accept the in-memory double used by these specs.
class PG::Connection
  def self.===(other)
    other.is_a?(QueSpec::FakePGConnection) || super
  end
end

module QueSpec
  class FakeResult
    def initialize(rows)
      @rows = rows
    end

    def ntuples
      @rows.length
    end

    def fields
      @rows.first&.keys || []
    end

    def ftype(_index)
      0
    end

    def to_a
      @rows
    end
  end

  class FakePGConnection
    # Every SQL string/params pair sent to the connection, in order.
    attr_reader :queries

    # When true, the next bulk insert (or any flagged statement) raises, to
    # simulate a failed batch write.
    attr_accessor :fail_bulk_insert

    def initialize
      @queries = []
      @settings = {}
      @transaction_status = ::PG::PQTRANS_IDLE
      @fail_bulk_insert = false
      @backend_pid = 1234
    end

    attr_reader :backend_pid

    def transaction_status
      @transaction_status
    end

    def async_exec(sql)
      exec(sql, [])
    end

    def async_exec_params(sql, params)
      exec(sql, params)
    end

    def exec(sql, params)
      @queries << [squash(sql), params]

      case squash(sql)
      when 'BEGIN'
        @transaction_status = ::PG::PQTRANS_INTRANS
      when 'COMMIT'
        @transaction_status = ::PG::PQTRANS_IDLE
      when /\AROLLBACK\z/
        @transaction_status = ::PG::PQTRANS_IDLE
        @settings = {}
      when /\ASAVEPOINT /
      when /\AROLLBACK TO SAVEPOINT /
        # Session-level settings survive a savepoint rollback; Que restores
        # them explicitly rather than relying on the rollback.
      when /\ARELEASE SAVEPOINT /
      when /\ASELECT set_config/
        key, value = params
        @settings[key] = value
      when /\ASELECT current_setting/
        key = params.first
        value = @settings[key]
        return FakeResult.new([{ skip_notify: value }])
      when Que::SQL[:bulk_insert_jobs]
        raise ::PG::Error, 'bulk insert failed' if @fail_bulk_insert
      end

      FakeResult.new([])
    end

    def squash(sql)
      sql.strip.gsub(/\s+/, ' ')
    end
  end

  class FakePool
    def initialize(pg_connection)
      @pg_connection = pg_connection
    end

    def checkout
      yield Que::Connection.wrap(@pg_connection)
    end

    def execute(*args)
      checkout { |connection| connection.execute(*args) }
    end

    def in_transaction?
      checkout { |connection| connection.in_transaction? }
    end
  end
end

describe Que::Utils::Notifications do
  before do
    @pg = QueSpec::FakePGConnection.new
    Que.pool = QueSpec::FakePool.new(@pg)
  end

  after do
    Thread.current[:que_notification_scopes] = nil
  end

  def sql_statements
    @pg.queries.map(&:first)
  end

  def setting_values
    @pg.queries
       .select { |sql, _| sql.start_with?('SELECT set_config') }
      .map { |_, params| params.fetch(1) }
  end

  describe ".notifications_enabled?" do
    it "defaults to enabled when the setting has never been touched" do
      assert Que.notifications_enabled?
      assert_includes sql_statements, 'SELECT current_setting($1, true) AS skip_notify'
    end

    it "reports disabled while the session setting is muted and enabled again afterwards" do
      Que.without_notifications do
        refute Que.notifications_enabled?
      end
      assert Que.notifications_enabled?
    end
  end

  describe ".without_notifications" do
    it "mutes for the block and restores the original enabled state outside a transaction" do
      assert Que.notifications_enabled?

      returned = Que.without_notifications do
        refute Que.notifications_enabled?
        :block_result
      end

      assert_equal :block_result, returned
      assert Que.notifications_enabled?
      assert_equal ['true', 'false'], setting_values
    end

    it "keeps notifications disabled after the block when they were already disabled" do
      Que.without_notifications do
        Que.without_notifications do
          refute Que.notifications_enabled?
        end
        refute Que.notifications_enabled?
      end

      assert Que.notifications_enabled?
      assert_equal ['true', 'true', 'true', 'false'], setting_values
    end

    it "restores the original state even when the block raises" do
      assert_raises(RuntimeError) do
        Que.without_notifications { raise RuntimeError.new('boom') }
      end

      assert Que.notifications_enabled?
      assert_equal ['true', 'false'], setting_values
    end
  end

  describe ".with_notifications_enabled" do
    it "re-enables notifications inside a muted outer scope and restores muted on exit" do
      Que.without_notifications do
        refute Que.notifications_enabled?

        Que.with_notifications_enabled do
          assert Que.notifications_enabled?
        end

        refute Que.notifications_enabled?
      end

      assert Que.notifications_enabled?
    end
  end

  describe "inside a transaction" do
    it "restores each scope to its own original state and leaves the outer transaction usable" do
      Que.execute 'BEGIN'

      Que.without_notifications do
        refute Que.notifications_enabled?

        Que.without_notifications do
          refute Que.notifications_enabled?
        end

        refute Que.notifications_enabled?
      end

      # The outer transaction is still open and accepts more work.
      assert Que.in_transaction?
      Que.execute "INSERT INTO que_jobs (job_class) VALUES ('OuterJob')"
      Que.execute 'COMMIT'

      refute Que.in_transaction?
      assert(sql_statements.any? { |s| s.start_with?('SAVEPOINT que_notifications_') })
      assert(sql_statements.any? { |s| s.start_with?('RELEASE SAVEPOINT que_notifications_') })
    end

    it "contains a failed batch write to its own savepoint so the outer transaction continues" do
      Que.execute 'BEGIN'

      error =
        assert_raises(PG::Error) do
          Que.without_notifications do
            @pg.fail_bulk_insert = true
            Que.execute(Que::SQL[:bulk_insert_jobs], [])
          end
        end

      assert_equal 'bulk insert failed', error.message

      # Same connection, still in a usable transaction.
      assert Que.in_transaction?
      # The outer scope was enabled, so after the failed muted scope it is
      # enabled again (a savepoint rollback alone wouldn't restore it).
      assert Que.notifications_enabled?
      Que.execute "INSERT INTO que_jobs (job_class) VALUES ('OuterJob')"
      Que.execute 'COMMIT'
      refute Que.in_transaction?

      statements = sql_statements
      savepoint_index = statements.index { |s| s.start_with?('SAVEPOINT ') }
      rollback_index = statements.index { |s| s.start_with?('ROLLBACK TO SAVEPOINT ') }
      refute_nil savepoint_index
      refute_nil rollback_index
      assert_operator rollback_index, :>, savepoint_index
      refute_includes statements, 'ROLLBACK'
    end

    it "keeps notifications disabled after a failed sub-batch when the outer scope disabled them" do
      Que.execute 'BEGIN'

      Que.without_notifications do
        refute Que.notifications_enabled?

        assert_raises(PG::Error) do
          Que.without_notifications do
            @pg.fail_bulk_insert = true
            Que.execute(Que::SQL[:bulk_insert_jobs], [])
          end
        end

        # Ending the failed sub-batch must not switch notifications back on.
        refute Que.notifications_enabled?
      end

      assert Que.in_transaction?
      Que.execute 'COMMIT'
    end

    it "restores the outer enabled state after a successful muted sub-batch" do
      Que.execute 'BEGIN'

      Que.without_notifications do
        refute Que.notifications_enabled?
        Que.execute(Que::SQL[:bulk_insert_jobs], [])
      end

      assert Que.notifications_enabled?
      assert Que.in_transaction?
      Que.execute 'COMMIT'
    end
  end

  describe "Que.bulk_enqueue" do
    def run_bulk_enqueue(notify:)
      Que.bulk_enqueue(notify: notify) do
        # The jobs are collected in thread state; the insert happens on exit.
        Thread.current[:que_jobs_to_bulk_insert][:jobs_attrs] << {
          queue: 'default',
          priority: 100,
          run_at: nil,
          args: [],
          kwargs: {},
          data: {},
          job_class: 'Que::Job',
        }
      end
    end

    it "mutes notifications by default while inserting and restores the outer state" do
      Que.execute 'BEGIN'

      run_bulk_enqueue(notify: false)

      assert Que.in_transaction?
      statements = sql_statements
      assert_includes setting_values, 'true'
      assert_includes statements, Que::SQL[:bulk_insert_jobs]

      Que.execute 'COMMIT'
    end

    it "keeps notifications enabled when notify: true is passed" do
      Que.execute 'BEGIN'

      run_bulk_enqueue(notify: true)

      assert_includes setting_values, 'false'
      Que.execute 'COMMIT'
    end

    it "outside a transaction distinguishes the live setting from jobs only registered for the batch" do
      refute Que.in_transaction?
      assert Que.notifications_enabled?

      registered_during_block = nil

      Que.bulk_enqueue(notify: false) do
        # The job is only staged in thread state; nothing is committed yet.
        Thread.current[:que_jobs_to_bulk_insert][:jobs_attrs] << {
          queue: 'default', priority: 100, run_at: nil,
          args: [], kwargs: {}, data: {}, job_class: 'Que::Job',
        }
        registered_during_block = Thread.current[:que_jobs_to_bulk_insert][:jobs_attrs].dup
        refute Que.notifications_enabled?
      end

      refute_nil registered_during_block
      assert_equal 1, registered_during_block.length
      # The staging state is cleared once the batch exits.
      assert_nil Thread.current[:que_jobs_to_bulk_insert]
      # And the session setting is restored for subsequent non-transactional work.
      assert Que.notifications_enabled?

      assert_includes setting_values, 'true'
      assert_includes setting_values, 'false'
    end
  end
end
