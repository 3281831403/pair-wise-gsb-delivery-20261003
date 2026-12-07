# frozen_string_literal: true

# A wrapper around whatever connection pool we're using. Mainly just asserts
# that the source connection pool is reentrant and thread-safe.

module Que
  class ConnectionPool
    # A snapshot of the credentials that identify a checked-out connection
    # (and whatever transaction it may be holding): the underlying connection
    # object itself, and the PID of its backend at the moment of checkout.
    #
    # Comparing backend PIDs alone isn't sufficient to tell connections apart.
    # Two connections to different databases (behind a proxy, say) may report
    # the same PID, and a connection that has been reestablished may report a
    # new one. Comparing the connection objects themselves (unwrapping any
    # Que::Connection layers, so that a new wrapper around the same underlying
    # connection is still recognized) along with their PIDs lets us be sure
    # that a reentrant checkout really resolves to the same connection and
    # transaction that this thread already holds.
    class Credential
      attr_reader :connection, :backend_pid

      def initialize(conn)
        connection = conn
        connection = connection.wrapped_connection while connection.is_a?(Que::Connection)

        @connection  = connection
        @backend_pid = conn.backend_pid
      end

      def ==(other)
        other.is_a?(Credential) &&
          other.connection.equal?(connection) &&
          other.backend_pid == backend_pid
      end

      alias_method :eql?, :==

      def hash
        [connection.object_id, backend_pid].hash
      end
    end

    # What we track in the current thread while a checkout is open: the
    # connection wrapper we hand out, and the credentials that were captured
    # when it was checked out. The credentials are captured once and held
    # until the connection is actually returned, so they keep identifying the
    # held transaction even if the surrounding configuration changes or the
    # connection's backend changes underneath us in the meantime.
    Checkout = Struct.new(:connection, :credential)

    def initialize(&block)
      @connection_proc = block
      @checked_out     = Set.new
      @mutex           = Mutex.new
      @thread_key      = "que_connection_pool_#{object_id}".to_sym
    end

    def checkout
      # Do some asserting to ensure that the connection pool we're using is
      # behaving properly.
      @connection_proc.call do |conn|
        credential = Credential.new(conn)

        # Did this pool already have a connection for this thread?
        preexisting = current_checkout

        begin
          if preexisting
            # If so, check that the connection we just got is the one we expect.
            unless preexisting.credential == credential
              message = "Connection pool is not reentrant! previous: #{preexisting.credential.connection.inspect} now: #{credential.connection.inspect}"

              if preexisting.credential.backend_pid == credential.backend_pid
                message += " Note that both connections report backend_pid #{credential.backend_pid}, but they are distinct connection objects - the pool may be fronted by a proxy that masks the actual backends, or the connection may have been reestablished."
              end

              raise Error, message
            end

            wrapped = preexisting.connection
          else
            # If not, make sure that it wasn't promised to any other threads.
            sync do
              Que.assert(@checked_out.add?(credential)) do
                "Connection pool didn't synchronize access properly! (entrance: #{credential.backend_pid})"
              end
            end

            wrapped = Connection.wrap(conn)
            self.current_checkout = Checkout.new(wrapped, credential)
          end

          yield(wrapped)
        ensure
          if preexisting.nil?
            # We're at the top level (about to return this connection to the
            # pool we got it from), so mark it as no longer ours.
            self.current_checkout = nil

            sync do
              Que.assert(@checked_out.delete?(credential)) do
                "Connection pool didn't synchronize access properly! (exit: #{credential.backend_pid})"
              end
            end
          end
        end
      end
    end

    def execute(*args)
      checkout { |conn| conn.execute(*args) }
    end

    def in_transaction?
      checkout { |conn| conn.in_transaction? }
    end

    private

    def sync(&block)
      @mutex.synchronize(&block)
    end

    def current_checkout
      Thread.current[@thread_key]
    end

    def current_checkout=(c)
      Thread.current[@thread_key] = c
    end
  end
end
