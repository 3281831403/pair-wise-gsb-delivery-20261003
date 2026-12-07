# frozen_string_literal: true

# These specs exercise the credential tracking of Que::ConnectionPool using
# in-memory connection providers, so they intentionally don't require
# spec_helper (and therefore don't need a database to run).

require 'que'
require 'timeout'
require 'minitest/autorun'
require 'minitest/spec'

describe Que::ConnectionPool do
  # An in-memory stand-in for a PG::Connection. Reports whatever backend PID
  # it's given, so we can simulate distinct backends (e.g. two databases
  # behind a proxy) that happen to report the same PID.
  class FakeBackend
    attr_reader :server
    attr_accessor :backend_pid

    def initialize(server:, backend_pid:)
      @server      = server
      @backend_pid = backend_pid
    end
  end

  # Yields a single connection every time, like a reentrant pool holding one
  # connection for the current thread would.
  class SingleConnectionProvider
    def initialize(connection)
      @connection = connection
    end

    def call(&block)
      block.call(@connection)
    end
  end

  # Yields the scripted connections in order, one per checkout.
  class ScriptedProvider
    def initialize(*connections)
      @connections = connections
    end

    def call(&block)
      raise "No connection scripted!" if @connections.empty?
      block.call(@connections.shift)
    end
  end

  # A minimal thread-safe pool of connections, like the real pools Que wraps.
  class InMemoryPool
    def initialize(connections)
      @connections = connections
      @mutex       = Mutex.new
      @available   = ConditionVariable.new
    end

    def call(&block)
      connection =
        @mutex.synchronize do
          @available.wait(@mutex) while @connections.empty?
          @connections.pop
        end

      begin
        block.call(connection)
      ensure
        @mutex.synchronize do
          @connections.push(connection)
          @available.signal
        end
      end
    end
  end

  def new_pool(provider)
    Que::ConnectionPool.new(&provider.method(:call))
  end

  def checked_out_credentials(pool)
    pool.instance_variable_get(:@checked_out)
  end

  describe "credential-based reentrancy" do
    it "should check out and return a connection normally" do
      connection = Que::Connection.new(FakeBackend.new(server: :a, backend_pid: 9))
      pool = new_pool(SingleConnectionProvider.new(connection))

      yielded = nil
      pool.checkout { |conn| yielded = conn }

      assert_same connection, yielded
      assert_empty checked_out_credentials(pool)
    end

    it "should accept a reentrant checkout of the same physical connection under a new wrapper" do
      backend = FakeBackend.new(server: :a, backend_pid: 9)

      # The inner checkout is handed a different Que::Connection object, but
      # it's only a new representation of the same underlying connection.
      provider = ScriptedProvider.new(
        Que::Connection.new(backend),
        Que::Connection.new(backend),
      )

      pool = new_pool(provider)
      ran  = []

      pool.checkout do |outer|
        ran << [:outer, outer]

        pool.checkout do |inner|
          ran << [:inner, inner]
        end
      end

      assert_equal [[:outer], [:inner]].flatten, ran.map(&:first)
      assert_same ran[0][1], ran[1][1]
      assert_empty checked_out_credentials(pool)
    end

    it "should reject a different database's connection that happens to report the same backend PID" do
      backend_a = FakeBackend.new(server: :a, backend_pid: 9)
      backend_b = FakeBackend.new(server: :b, backend_pid: 9)

      provider = ScriptedProvider.new(
        Que::Connection.new(backend_a),
        Que::Connection.new(backend_b),
      )

      pool = new_pool(provider)
      ran  = []

      pool.checkout do
        ran << :outer

        error = assert_raises(Que::Error) do
          pool.checkout { ran << :inner }
        end

        assert_match(/not reentrant/, error.message)
        assert_match(/backend_pid 9/, error.message)
      end

      # The mismatched checkout must not silently run its work on the
      # connection the outer checkout is holding.
      assert_equal [:outer], ran
      assert_empty checked_out_credentials(pool)
    end

    it "should reject a connection that was reestablished mid-checkout" do
      backend  = FakeBackend.new(server: :a, backend_pid: 9)
      provider = SingleConnectionProvider.new(Que::Connection.new(backend))
      pool     = new_pool(provider)
      ran      = []

      pool.checkout do
        # The connection's backend goes away and is replaced - same object,
        # but it's no longer the connection (or transaction) we checked out.
        backend.backend_pid = 10

        assert_raises(Que::Error) do
          pool.checkout { ran << :inner }
        end
      end

      assert_equal [], ran
      assert_empty checked_out_credentials(pool)
    end

    it "should not leak transaction ownership from a failed checkout into the next one" do
      backend_a = FakeBackend.new(server: :a, backend_pid: 9)
      backend_b = FakeBackend.new(server: :b, backend_pid: 9)

      provider = ScriptedProvider.new(
        Que::Connection.new(backend_a), # Outer checkout.
        Que::Connection.new(backend_b), # Failing inner checkout.
        Que::Connection.new(backend_a), # Retried inner checkout.
        Que::Connection.new(backend_b), # Top-level checkout afterwards.
      )

      pool = new_pool(provider)

      pool.checkout do |outer|
        assert_raises(Que::Error) { pool.checkout { flunk "should not run" } }

        # The next checkout resolves to the outer checkout's transaction
        # again, not to the failed branch's.
        pool.checkout do |inner|
          assert_same outer, inner
        end
      end

      # And a connection that was previously rejected can be checked out
      # cleanly on its own afterwards.
      pool.checkout do |conn|
        assert_same backend_b, conn.wrapped_connection
      end

      assert_empty checked_out_credentials(pool)
    end

    it "should keep a held checkout's credentials valid even if the configuration changes before it's returned" do
      backend  = FakeBackend.new(server: :a, backend_pid: 9)
      provider = SingleConnectionProvider.new(Que::Connection.new(backend))
      pool     = new_pool(provider)

      other_pool = new_pool(
        SingleConnectionProvider.new(
          Que::Connection.new(FakeBackend.new(server: :b, backend_pid: 9))
        )
      )

      previous_pool = Que.instance_variable_get(:@pool)
      ran = []

      begin
        Que.pool = pool

        pool.checkout do |outer|
          # The outer component is reconfigured while the checkout is held.
          Que.pool = other_pool

          # The held checkout's credentials still identify its transaction.
          pool.checkout do |inner|
            assert_same outer, inner
            ran << :inner
          end
        end
      ensure
        Que.pool = previous_pool
      end

      assert_equal [:inner], ran
      assert_empty checked_out_credentials(pool)
    end

    it "should track multiple simultaneous checkouts separately, even when they report the same backend PID" do
      backends = Array.new(2) { FakeBackend.new(server: :a, backend_pid: 9) }
      provider = InMemoryPool.new(backends.map { |b| Que::Connection.new(b) })
      pool     = new_pool(provider)

      entered = Queue.new
      release = Queue.new
      checked = Queue.new

      threads = Array.new(2) do
        Thread.new do
          pool.checkout do |conn|
            entered << true
            release.pop
            checked << conn.wrapped_connection
          end
        end
      end

      Timeout.timeout(10) do
        2.times { entered.pop }

        # Both borrows are legitimate and tracked separately.
        assert_equal 2, checked_out_credentials(pool).size

        2.times { release << true }
        threads.each(&:join)
      end

      assert_equal backends.sort_by(&:object_id), checked.size.times.map { checked.pop }.sort_by(&:object_id)
      assert_empty checked_out_credentials(pool)
    end
  end
end
