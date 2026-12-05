# frozen_string_literal: true

module HTTP
  class Session
    # Pool of persistent {Client} instances keyed by origin, with
    # request-level borrow tracking.
    #
    # The pool is shared by every session branched off the same persistent
    # session. A block-form request borrows the clients it uses for the
    # duration of its block (see {Pool::Lease}); when the block ends, each
    # borrowed client is either returned to the pool (its response was
    # fully consumed) or retired (its response still has unread data).
    #
    # Retiring removes the client from the pool so future requests open a
    # fresh connection, but the actual close is deferred while other
    # borrows of the same client are still active, so in-flight response
    # streams are not disturbed. Once the last borrow ends, the client is
    # closed exactly once, with the reason it was retired.
    #
    # @api private
    class Pool
      # Retired because a block-form request ended while its response
      # still had unread body data.
      RETIRE_RESPONSE_INCOMPLETE = :response_incomplete

      # Retired by an explicit Session#close.
      RETIRE_SESSION_CLOSE = :session_close

      def initialize
        @entries = {} # Client => Entry (every live client, idle or borrowed)
        @idle    = {} # origin String => Client (available for reuse)
        @mutex   = Mutex.new
      end

      # @!group Hash-like read access to the reusable clients

      # The reusable client for the given origin, if any
      #
      # @param origin [String] the URI origin
      # @return [HTTP::Client, nil]
      def [](origin)
        @idle[origin]
      end

      # Number of reusable clients
      #
      # @return [Integer]
      def size
        @idle.size
      end

      # Origins with a reusable client
      #
      # @return [Array<String>]
      def keys
        @idle.keys
      end

      # Whether no reusable clients remain
      #
      # @return [Boolean]
      def empty?
        @idle.empty?
      end

      # Iterate over the reusable clients
      #
      # @yieldparam client [HTTP::Client]
      # @return [void]
      def each_value(&)
        @idle.each_value(&)
      end

      # @!endgroup

      # Fetch the reusable client for the given origin, creating and
      # registering one (via the block) when none is available
      #
      # @param origin [String] the URI origin
      # @yieldreturn [HTTP::Client] a new client for the origin
      # @return [HTTP::Client]
      def fetch(origin)
        @mutex.synchronize do
          @idle[origin] ||= begin
            client = yield
            @entries[client] = Entry.new(origin, client)
            client
          end
        end
      end

      # Open a request-level borrow scope
      #
      # @return [Pool::Lease]
      def lease
        Lease.new(self)
      end

      # Mark the client as borrowed by a request-level scope
      #
      # @param client [HTTP::Client] the client being borrowed
      # @return [void]
      def borrow(client)
        @mutex.synchronize { @entries[client]&.borrow }
      end

      # Release one borrow on the client
      #
      # When the response still has unread body data, the client is
      # retired: it leaves the pool immediately and is closed (once, with
      # the retirement reason) as soon as no borrows remain.
      #
      # @param client [HTTP::Client] the borrowed client
      # @param response [HTTP::Response, nil] the response the client produced
      # @return [void]
      def release(client, response)
        @mutex.synchronize do
          entry = @entries[client]

          if entry
            entry.release
            retire(entry, RETIRE_RESPONSE_INCOMPLETE) if response && unread?(response)
            close_entry(entry)
          end
        end
      end

      # Retire every pooled client with the given reason
      #
      # Clients without active borrows are closed immediately; clients
      # still borrowed by in-flight requests are closed once their last
      # borrow is released.
      #
      # @param reason [Symbol] why the clients are being retired
      # @return [void]
      def retire_all(reason = RETIRE_SESSION_CLOSE)
        @mutex.synchronize do
          entries = @entries.values
          entries.each { |entry| retire(entry, reason) }
          entries.each { |entry| close_entry(entry) }
        end
      end

      private

      # Remove the entry's client from the reusable pool and record why
      #
      # @param entry [Pool::Entry] the entry to retire
      # @param reason [Symbol] why the client is being retired
      # @return [void]
      def retire(entry, reason)
        @idle.delete(entry.origin) if @idle[entry.origin].equal?(entry.client)
        entry.retire(reason)
      end

      # Close the entry's client if it is retired and fully released
      #
      # @param entry [Pool::Entry] the entry to close
      # @return [void]
      def close_entry(entry)
        return unless entry.close_if_idle

        @entries.delete(entry.client)
      end

      # Whether the response still has unread body data on its connection
      #
      # @param response [HTTP::Response] the response to check
      # @return [Boolean]
      def unread?(response)
        body = response.body
        return false unless body.respond_to?(:connection)

        connection = body.connection
        return false unless connection.respond_to?(:finished_request?)

        !connection.finished_request?
      end

      # Bookkeeping for a single pooled client: how many request-level
      # borrows are still active, and whether (and why) the client was
      # retired from the pool.
      #
      # @api private
      class Entry
        # The origin this client is pooled under
        #
        # @return [String]
        attr_reader :origin

        # The pooled client
        #
        # @return [HTTP::Client]
        attr_reader :client

        # Why the client was retired, if it was
        #
        # @return [Symbol, nil]
        attr_reader :retired_reason

        def initialize(origin, client)
          @origin         = origin
          @client         = client
          @borrows        = 0
          @retired_reason = nil
          @closed         = false
        end

        # Whether any request-level borrow is still active
        #
        # @return [Boolean]
        def active?
          @borrows.positive?
        end

        # Whether the client was retired from the pool
        #
        # @return [Boolean]
        def retired?
          !@retired_reason.nil?
        end

        # @return [void]
        def borrow
          @borrows += 1
        end

        # @return [void]
        def release
          @borrows -= 1 if @borrows.positive?
        end

        # Record why the client was retired (first reason wins)
        #
        # @param reason [Symbol] why the client is being retired
        # @return [void]
        def retire(reason)
          @retired_reason ||= reason
        end

        # Close the client once it is retired and no borrows remain
        #
        # @return [Boolean] whether the client was closed by this call
        def close_if_idle
          return false if @closed || active? || !retired?

          @closed = true
          @client.close(@retired_reason)
          true
        end
      end

      # A request-level borrow scope.
      #
      # Tracks the clients a single block-form request checked out, along
      # with the latest response each of them produced, so the scope can
      # release exactly its own borrows when the block ends.
      #
      # @api private
      class Lease
        def initialize(pool)
          @pool      = pool
          @responses = {} # borrowed Client => latest Response it produced
        end

        # Borrow the client for the duration of this scope
        #
        # @param client [HTTP::Client] the client to borrow
        # @return [HTTP::Client] the borrowed client
        def borrow(client)
          @responses[client] = nil unless @responses.key?(client)
          @pool.borrow(client)
          client
        end

        # Record the latest response produced by a borrowed client
        #
        # @param client [HTTP::Client] the borrowed client
        # @param response [HTTP::Response] the response it produced
        # @return [void]
        def record(client, response)
          @responses[client] = response if @responses.key?(client)
        end

        # End the scope, releasing every borrowed client exactly once
        #
        # Never raises: borrow cleanup must not mask an exception that is
        # already propagating from the request block.
        #
        # @return [void]
        def release
          @responses.each do |client, response|
            release_safely(client, response)
          end
          @responses.clear
        end

        private

        # Release one borrow, swallowing cleanup failures
        #
        # @param client [HTTP::Client] the borrowed client
        # @param response [HTTP::Response, nil] the response it produced
        # @return [void]
        def release_safely(client, response)
          @pool.release(client, response)
        rescue
          nil
        end
      end
    end
  end
end
