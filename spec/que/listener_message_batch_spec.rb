# frozen_string_literal: true

# Self-contained spec: it exercises the listener with an in-memory connection
# double rather than a real PostgreSQL connection, so it does not require the
# database-backed spec_helper.

$VERBOSE = nil

require 'que'
require 'minitest/autorun'

describe Que::Listener do
  # A connection double that replays a scripted series of read outcomes. Each
  # entry is either a [channel, pid, payload] notification, an Exception to
  # raise mid-read, or nil for a clean timeout. It records every interaction so
  # the specs can assert exactly how the connection was advanced.
  class ScriptedConnection
    attr_reader :backend_pid, :wait_for_notify_timeouts, :notifications,
                :executed_commands, :block_calls

    def initialize(script, backend_pid: 99_999)
      @script                     = script.dup
      @backend_pid                = backend_pid
      @wait_for_notify_timeouts   = []
      @notifications              = []
      @executed_commands          = []
      @block_calls                = 0
    end

    def wait_for_notify(timeout)
      @wait_for_notify_timeouts << timeout

      step = @script.shift
      return nil if step.nil?
      raise step if step.is_a?(Exception)

      channel, pid, payload = step
      @notifications << step
      @block_calls += 1
      yield(channel, pid, payload)
      true
    end

    def execute(command)
      @executed_commands << command
    end

    def drain_notifications
      @drained = true
    end

    def drained?
      @drained == true
    end
  end

  before do
    Que::Listener::MESSAGE_FORMATS[:a] = { value: Integer }
    Que::Listener::MESSAGE_FORMATS[:b] = { value: Integer }
    @previous_notifier = Que.error_notifier
    Que.error_notifier = nil
  end

  after do
    Que::Listener::MESSAGE_FORMATS.delete(:a)
    Que::Listener::MESSAGE_FORMATS.delete(:b)
    Que.error_notifier = @previous_notifier
  end

  # Default connection; individual specs build their own scripted connection
  # and pass it straight to a listener where needed.
  let(:connection) { ScriptedConnection.new([nil]) }
  let(:listener) { Que::Listener.new(connection: connection, channel: 'test_channel') }

  def payload(messages)
    JSON.dump(messages)
  end

  def notification(messages, channel: 'test_channel', pid: 1234)
    [channel, pid, payload(messages)]
  end

  def a(value)
    { message_type: 'a', value: value }
  end

  def b(value)
    { message_type: 'b', value: value }
  end

  describe "wait_for_message_batch" do
    it "records notification boundaries, item positions and validation in one read" do
      first  = [a(1), b(2), a(3)]
      second = [b(4), { message_type: 'a', value: 'not-an-integer' }, b(6)]

      connection =
        ScriptedConnection.new(
          [
            notification(first),
            notification(second),
            nil, # clean timeout once the buffered notifications are drained.
          ],
        )

      batch = Que::Listener.new(connection: connection, channel: 'test_channel').
        wait_for_message_batch(5)

      # The connection advanced exactly once for this read round: an initial
      # blocking wait followed by zero-timeout drains until the timeout.
      assert_equal [5, 0, 0], connection.wait_for_notify_timeouts
      assert_equal 2, connection.block_calls

      assert batch.complete?
      refute batch.partial?
      assert_nil batch.error

      # Valid events are delivered in order A, B, A, B, B.
      assert_equal %w[a b a b b], batch.messages.map { |m| m.fetch(:message_type) }
      assert batch.messages.all?(&:frozen?)

      # The legacy grouping is derived from the same validated dataset.
      assert_equal(
        {
          a: [{ value: 1 }, { value: 3 }],
          b: [{ value: 2 }, { value: 4 }, { value: 6 }],
        },
        batch.grouped_messages,
      )

      # The legacy entry point produces the same grouping from the confirmed
      # data of its own single read.
      legacy_connection =
        ScriptedConnection.new(
          [
            notification(first),
            notification(second),
            nil,
          ],
        )

      legacy_grouping =
        Que::Listener.
          new(connection: legacy_connection, channel: 'test_channel').
          wait_for_grouped_messages(5)

      assert_equal batch.grouped_messages, legacy_grouping
      assert_equal [5, 0, 0], legacy_connection.wait_for_notify_timeouts

      # Every candidate (valid or not) keeps its global position and provenance.
      assert_equal [0, 1, 2, 3, 4, 5], batch.items.map(&:position)
      assert_equal [0, 0, 0, 1, 1, 1], batch.items.map(&:notification_index)
      assert_equal [0, 1, 2, 0, 1, 2], batch.items.map(&:position_in_notification)
      assert_equal [true, true, true, true, false, true], batch.items.map(&:valid?)

      # The malformed entry is located at the second notification's middle slot.
      malformed = batch.malformed_items.first
      assert_equal 4, malformed.position
      assert_equal 1, malformed.notification_index
      assert_equal 1, malformed.position_in_notification
      assert_kind_of Que::Error, malformed.error
      assert_match(/doesn't match format!/, malformed.error.message)

      # Notification boundaries are preserved, including the contributed range.
      assert_equal 2, batch.notifications.length
      assert_equal [0, 1], batch.notifications.map(&:index)
      assert_equal [(0...3), (3...6)], batch.notifications.map(&:item_range)
      assert_equal [[0, 1, 2], [3, 4, 5]], batch.notifications.map(&:item_positions)
      refute batch.notifications.any?(&:malformed?)

      # Re-reading the auditable result never touches the connection again.
      batch.messages
      batch.valid_items
      batch.malformed_items
      batch.grouped_messages
      batch.notifications
      assert_equal [5, 0, 0], connection.wait_for_notify_timeouts
      assert_equal 2, connection.block_calls
    end

    it "returns an empty, complete batch on a clean timeout" do
      connection = ScriptedConnection.new([nil])
      batch = Que::Listener.new(connection: connection, channel: 'test_channel').
        wait_for_message_batch(1)

      assert batch.complete?
      assert_empty batch.items
      assert_empty batch.notifications
      assert_equal({}, batch.grouped_messages)
      assert_equal [], batch.messages
      assert_equal [1], connection.wait_for_notify_timeouts
    end

    it "keeps a malformed-JSON notification boundary while recording its error" do
      good = [a(1)]
      connection =
        ScriptedConnection.new(
          [
            notification(good),
            ['test_channel', 1234, 'this is not json'],
            nil,
          ],
        )

      reported = []
      Que.error_notifier = proc { |error| reported << error }

      batch = Que::Listener.new(connection: connection, channel: 'test_channel').
        wait_for_message_batch(5)

      assert batch.complete?
      assert_equal 2, batch.consumed_notifications

      malformed_notification = batch.notifications.last
      assert malformed_notification.malformed?
      assert_kind_of JSON::ParserError, malformed_notification.error
      assert_equal (1...1), malformed_notification.item_range
      assert_equal [], malformed_notification.item_positions

      assert_equal [a(1)], batch.messages
      assert_kind_of JSON::ParserError, reported.first
    end

    it "supports a single hash payload as well as an array payload" do
      connection =
        ScriptedConnection.new(
          [
            notification(a(7)),
            notification([b(8), b(9)]),
            nil,
          ],
        )

      batch = Que::Listener.new(connection: connection, channel: 'test_channel').
        wait_for_message_batch(5)

      assert_equal [a(7), b(8), b(9)], batch.messages
      assert_equal(
        { a: [{ value: 7 }], b: [{ value: 8 }, { value: 9 }] },
        batch.grouped_messages,
      )
    end

    describe "when the connection fails after notifications were consumed" do
      it "distinguishes confirmed notifications from the undelivered one" do
        first = [a(1), b(2), a(3)]
        connection_failure = RuntimeError.new("connection reset by peer")

        # The next notification is never fully delivered: instead of invoking
        # the block, the connection raises during the read. It remains queued in
        # the script and is therefore observable on recovery below.
        connection =
          ScriptedConnection.new(
            [
              notification(first),
              connection_failure,
            ],
          )

        batch =
          Que::Listener.new(connection: connection, channel: 'test_channel').
            wait_for_message_batch(5)

        refute batch.complete?
        assert batch.partial?
        assert_same connection_failure, batch.error

        # Only the first notification was consumed and validated.
        assert_equal 1, batch.consumed_notifications
        assert_equal [a(1), b(2), a(3)], batch.messages
        assert_equal(
          { a: [{ value: 1 }, { value: 3 }], b: [{ value: 2 }] },
          batch.grouped_messages,
        )

        # The read stopped as soon as the failure surfaced.
        assert_equal [5, 0], connection.wait_for_notify_timeouts
        assert_equal 1, connection.block_calls

        # The partial result stays independently re-readable.
        batch.messages
        batch.grouped_messages
        batch.notifications
        assert_equal [5, 0], connection.wait_for_notify_timeouts

        # Recovery on a fresh connection resumes with valid notifications, whose
        # delivery order and diagnostic positions line up within the new batch.
        recovered_connection =
          ScriptedConnection.new(
            [
              notification([b(10), a(11)]),
              nil,
            ],
          )

        recovered =
          Que::Listener.
            new(connection: recovered_connection, channel: 'test_channel').
            wait_for_message_batch(5)

        assert recovered.complete?
        assert_equal [b(10), a(11)], recovered.messages
        assert_equal [0, 1], recovered.items.map(&:position)
        assert_equal [0, 0], recovered.items.map(&:notification_index)
        assert_equal [0, 1], recovered.items.map(&:position_in_notification)

        # The earlier partial batch is untouched and still independently usable.
        assert batch.partial?
        assert_equal [a(1), b(2), a(3)], batch.messages
        assert_equal 1, batch.consumed_notifications
      end

      it "treats a clean timeout after confirmed work as a complete batch" do
        connection =
          ScriptedConnection.new(
            [
              notification([a(1)]),
              nil,
            ],
          )

        batch =
          Que::Listener.
            new(connection: connection, channel: 'test_channel').
            wait_for_message_batch(5)

        assert batch.complete?
        refute batch.partial?
        assert_nil batch.error
        assert_equal [a(1)], batch.messages
        assert_equal [5, 0], connection.wait_for_notify_timeouts
      end
    end

    describe "when the failure callback itself raises" do
      it "still identifies the processed range and continues business rounds" do
        second = [b(4), { message_type: 'a', value: 'bad' }, b(6)]
        boom   = Class.new(RuntimeError)

        Que.error_notifier = proc { |_error| raise boom, "notifier exploded" }

        connection =
          ScriptedConnection.new(
            [
              notification([a(1), b(2), a(3)]),
              notification(second),
              nil,
            ],
          )

        batch = nil

        assert_silent do
          batch =
            Que::Listener.
              new(connection: connection, channel: 'test_channel').
              wait_for_message_batch(5)
        end

        # The raising callback did not interrupt the read or lose data.
        assert batch.complete?
        assert_equal 2, batch.consumed_notifications
        assert_equal [5, 0, 0], connection.wait_for_notify_timeouts

        # The malformed item is still tracked at its original position.
        malformed = batch.malformed_items.first
        assert_equal 4, malformed.position
        assert_equal 1, malformed.notification_index
        assert_equal 1, malformed.position_in_notification

        # Valid events are delivered in order, and the next business round sees
        # a fresh, correctly-positioned batch rather than a poisoned state.
        assert_equal %w[a b a b b], batch.messages.map { |m| m.fetch(:message_type) }

        next_connection =
          ScriptedConnection.new(
            [
              notification([a(20)]),
              nil,
            ],
          )

        next_batch =
          Que::Listener.
            new(connection: next_connection, channel: 'test_channel').
            wait_for_message_batch(5)

        assert next_batch.complete?
        assert_equal [a(20)], next_batch.messages
        assert_equal 0, next_batch.items.first.position
        assert_equal 0, next_batch.items.first.notification_index
      end
    end
  end

  describe "legacy wait_for_messages" do
    it "returns full valid messages including the message type" do
      connection =
        ScriptedConnection.new(
          [
            notification([a(1), b(2)]),
            nil,
          ],
        )

      messages =
        Que::Listener.
          new(connection: connection, channel: 'test_channel').
          wait_for_messages(5)

      assert_equal [a(1), b(2)], messages
      assert messages.all?(&:frozen?)
    end

    it "rejects a non-numeric timeout to avoid hanging the thread" do
      connection = ScriptedConnection.new([])
      listener = Que::Listener.new(connection: connection, channel: 'test_channel')

      assert_raises(Que::Utils::Assertions::AssertionFailed) do
        listener.wait_for_message_batch(nil)
      end
    end
  end

  describe "unlisten" do
    it "unlistens and drains the underlying connection" do
      connection = ScriptedConnection.new([])
      listener = Que::Listener.new(connection: connection, channel: 'test_channel')

      listener.listen
      listener.unlisten

      assert_includes connection.executed_commands, "LISTEN test_channel"
      assert_includes connection.executed_commands, "UNLISTEN *"
      assert connection.drained?
    end
  end
end
