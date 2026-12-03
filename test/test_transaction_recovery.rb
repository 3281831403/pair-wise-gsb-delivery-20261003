require_relative "helper"

module SQLite3
  # Covers transaction closing-phase failure classification, connection
  # reuse/discard boundaries, and ownership of outer transactions. Uses only
  # local in-memory SQLite databases and deterministic fault injection.
  class TestTransactionRecovery < SQLite3::TestCase
    def setup
      super
      @db = SQLite3::Database.new(":memory:")
      @db.execute("pragma foreign_keys = on")
      @db.execute("create table parent(id integer primary key)")
      @db.execute(
        "create table child(id integer primary key, " \
          "ref integer references parent(id) deferrable initially deferred)"
      )
    end

    def teardown
      @db.close unless @db.closed?
      super
    end

    def parent_count
      @db.get_first_value("select count(*) from parent")
    end

    def child_count
      @db.get_first_value("select count(*) from child")
    end

    # The deciding acceptance case: a deferred foreign key is checked at
    # COMMIT, the original commit error is reported at the commit stage, the
    # failed row is not committed, and the same connection runs a valid
    # transaction afterwards.
    def test_deferred_commit_failure_is_reported_and_connection_reused
      outcome = @db.transaction_with_result do |db|
        db.execute("insert into child(id, ref) values (1, 5)")
      end

      assert_predicate outcome, :failed?
      assert_equal SQLite3::Transaction::STAGE_COMMIT, outcome.stage
      assert_kind_of SQLite3::ConstraintException, outcome.error
      assert_match(/FOREIGN KEY constraint failed/, outcome.error.message)
      assert_equal SQLite3::Transaction::CLEANUP_ROLLED_BACK, outcome.cleanup
      assert_nil outcome.cleanup_error
      assert_equal true, outcome.owned_transaction
      assert_predicate outcome, :reusable?
      refute_predicate outcome, :discard_connection?
      assert_equal false, @db.transaction_active?

      assert_equal 0, child_count
      assert_equal 0, parent_count

      reused = @db.transaction_with_result do |db|
        db.execute("insert into parent(id) values (1)")
        db.execute("insert into child(id, ref) values (2, 1)")
      end

      assert_predicate reused, :committed?
      assert_equal 1, parent_count
      assert_equal 1, child_count
      assert_equal false, @db.transaction_active?
    end

    # Through the original block interface the caller still receives the
    # original commit error, the connection is cleaned up, and a following
    # transaction on the same connection completes.
    def test_classic_block_commit_error_then_same_connection_succeeds
      error = assert_raises(SQLite3::ConstraintException) do
        @db.transaction do |db|
          db.execute("insert into child(id, ref) values (1, 5)")
        end
      end

      assert_match(/FOREIGN KEY constraint failed/, error.message)
      assert_equal false, @db.transaction_active?
      assert_equal 0, child_count

      assert_respond_to error, :transaction_outcome
      report = error.transaction_outcome
      assert_equal SQLite3::Transaction::STAGE_COMMIT, report.stage
      assert_equal SQLite3::Transaction::CLEANUP_ROLLED_BACK, report.cleanup
      refute_predicate report, :discard_connection?

      @db.transaction do |db|
        db.execute("insert into parent(id) values (1)")
        db.execute("insert into child(id, ref) values (2, 1)")
      end

      assert_equal 1, parent_count
      assert_equal 1, child_count
      assert_equal false, @db.transaction_active?
    end

    # A commit failure after the connection already left the transaction state
    # (for example the failing commit rolled back internally) must not trigger a
    # redundant ROLLBACK whose error masks the original failure.
    def test_commit_failure_without_active_transaction_keeps_primary_error
      @db.define_singleton_method(:commit) do
        rollback
        raise SQLite3::ConstraintException, "source commit failure"
      end

      outcome = @db.transaction_with_result do |db|
        db.execute("insert into child(id, ref) values (1, 5)")
      end

      assert_predicate outcome, :failed?
      assert_equal SQLite3::Transaction::STAGE_COMMIT, outcome.stage
      assert_kind_of SQLite3::ConstraintException, outcome.error
      assert_equal "source commit failure", outcome.error.message
      assert_equal SQLite3::Transaction::CLEANUP_NOT_REQUIRED, outcome.cleanup
      assert_nil outcome.cleanup_error
      assert_predicate outcome, :reusable?
      refute_predicate outcome, :discard_connection?
      assert_equal false, @db.transaction_active?
      assert_equal 0, child_count

      @db.singleton_class.remove_method(:commit)

      recovered = @db.transaction_with_result do |db|
        db.execute("insert into parent(id) values (1)")
        db.execute("insert into child(id, ref) values (2, 1)")
      end

      assert_predicate recovered, :committed?
      assert_equal 1, child_count
    end

    # When the cleanup ROLLBACK itself fails after a commit-stage failure, the
    # commit error stays the primary failure and the fixed discard convention
    # marks the connection for eviction.
    def test_rollback_failure_after_commit_marks_discard_and_keeps_primary
      @db.define_singleton_method(:rollback) do
        raise SQLite3::IOException, "rollback failed: connection lost"
      end

      outcome = @db.transaction_with_result do |db|
        db.execute("insert into child(id, ref) values (1, 5)")
      end

      assert_equal SQLite3::Transaction::STAGE_COMMIT, outcome.stage
      assert_kind_of SQLite3::ConstraintException, outcome.error
      assert_match(/FOREIGN KEY constraint failed/, outcome.error.message)
      assert_equal SQLite3::Transaction::CLEANUP_ROLLBACK_FAILED, outcome.cleanup
      assert_kind_of SQLite3::IOException, outcome.cleanup_error
      assert_match(/rollback failed: connection lost/, outcome.cleanup_error.message)
      assert_predicate outcome, :discard_connection?
      assert_predicate outcome, :must_discard_connection?
      refute_predicate outcome, :reusable?

      # A pool applying the fixed convention evicts the connection.
      @db.close
      assert_predicate @db, :closed?
    end

    # Through the classic interface the raised error is still the original
    # commit error; the cleanup failure is reachable on its report.
    def test_classic_block_rollback_failure_still_raises_primary_error
      db = SQLite3::Database.new(":memory:")
      db.execute("pragma foreign_keys = on")
      db.execute("create table parent(id integer primary key)")
      db.execute(
        "create table child(ref integer references parent(id) " \
          "deferrable initially deferred)"
      )
      db.define_singleton_method(:rollback) do
        raise SQLite3::IOException, "rollback failed: connection lost"
      end

      begin
        error = assert_raises(SQLite3::ConstraintException) do
          db.transaction { |connection| connection.execute("insert into child values (5)") }
        end

        assert_match(/FOREIGN KEY constraint failed/, error.message)
        report = error.transaction_outcome
        assert_equal SQLite3::Transaction::STAGE_COMMIT, report.stage
        assert_equal SQLite3::Transaction::CLEANUP_ROLLBACK_FAILED, report.cleanup
        assert_predicate report, :discard_connection?
        assert_equal "rollback failed: connection lost", report.cleanup_error.message
      ensure
        db.close unless db.closed?
      end
    end

    # A failure in the block body plus a failing rollback must not replace the
    # body error with the cleanup error.
    def test_body_failure_with_rollback_error_keeps_body_primary
      @db.define_singleton_method(:rollback) do
        raise SQLite3::IOException, "rollback also failed"
      end

      outcome = @db.transaction_with_result do
        raise "work request failed"
      end

      assert_equal SQLite3::Transaction::STAGE_WORK, outcome.stage
      assert_kind_of RuntimeError, outcome.error
      assert_equal "work request failed", outcome.error.message
      assert_equal SQLite3::Transaction::CLEANUP_ROLLBACK_FAILED, outcome.cleanup
      assert_match(/rollback also failed/, outcome.cleanup_error.message)
      assert_predicate outcome, :discard_connection?
    end

    # If the wrapper's own BEGIN does not acquire the transaction because an
    # outer manual transaction is active, it must not roll back the outer work.
    def test_outer_transaction_is_left_untouched_by_wrapper
      statements = []
      @db.trace { |sql| statements << sql }

      assert_equal true, @db.transaction
      assert_predicate @db, :transaction_active?
      @db.execute("insert into parent(id) values (1)")

      outcome = @db.transaction_with_result do |db|
        db.execute("insert into child(id, ref) values (1, 1)")
      end

      assert_equal SQLite3::Transaction::STAGE_BEGIN, outcome.stage
      assert_kind_of SQLite3::Exception, outcome.error
      assert_match(/cannot start a transaction within a transaction/, outcome.error.message)
      assert_equal false, outcome.owned_transaction
      assert_equal SQLite3::Transaction::CLEANUP_LEFT_TO_OUTER, outcome.cleanup
      assert_equal SQLite3::Transaction::DISPOSITION_OUTER, outcome.disposition
      assert_predicate outcome, :outer_transaction?
      refute_predicate outcome, :discard_connection?
      assert_equal true, @db.transaction_active?

      # No ROLLBACK was issued by the wrapper, and the outer work is still
      # visible to its owner.
      refute_includes statements.map(&:downcase), "rollback transaction"
      assert_equal [[1]], @db.execute("select id from parent")

      @db.rollback
      assert_equal false, @db.transaction_active?
      assert_equal 0, parent_count

      after_outer = @db.transaction_with_result do |db|
        db.execute("insert into parent(id) values (2)")
      end
      assert_predicate after_outer, :committed?
      assert_equal 1, parent_count
    end

    # The success path must not run an extra state-check or locking SQL: the
    # traced statements are exactly BEGIN, the block's SQL, and COMMIT.
    def test_success_path_runs_only_begin_work_and_commit_sql
      db = SQLite3::Database.new(":memory:")
      db.execute("create table items(id integer primary key, label text)")
      sqls = []
      db.trace { |sql| sqls << sql }

      outcome = db.transaction_with_result do |transaction_db|
        transaction_db.execute("insert into items(id, label) values (1, 'ok')")
        :block_value
      end

      assert_predicate outcome, :committed?
      assert_equal :block_value, outcome.value
      assert_equal(
        [
          "begin deferred transaction",
          "insert into items(id, label) values (1, 'ok')",
          "commit transaction"
        ],
        sqls
      )
      assert_equal [[1, "ok"]], db.execute("select id, label from items")
      db.close
    end

    # The manual begin/commit/rollback interface keeps working unchanged.
    def test_manual_transaction_interface_is_unchanged
      assert_equal true, @db.transaction
      assert_predicate @db, :transaction_active?
      @db.execute("insert into parent(id) values (10)")
      assert_equal true, @db.commit
      assert_equal false, @db.transaction_active?
      assert_equal 1, parent_count

      assert_equal true, @db.transaction
      @db.execute("insert into parent(id) values (11)")
      assert_equal true, @db.rollback
      assert_equal false, @db.transaction_active?
      assert_equal 1, parent_count
    end

    # The block result is returned by both entry points.
    def test_block_result_passthrough
      assert_equal 42, @db.transaction { 42 }
      outcome = @db.transaction_with_result { 7 }
      assert_predicate outcome, :committed?
      assert_equal 7, outcome.value
    end
  end
end
