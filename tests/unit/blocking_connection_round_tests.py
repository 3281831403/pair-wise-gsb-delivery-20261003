"""Round-boundary tests for BlockingConnection ready-event dispatch.

One dispatch round must cover only the events that already had a place in
``_ready_events`` when the round started, identified by the event objects
themselves. A callback that cancels a later ready timer and makes a newly
registered zero-delay timer ready must not let the new event occupy the freed
slot in the same round.
"""

import unittest
import warnings
from unittest import mock

import pika.frame
import pika.spec
from pika.adapters import blocking_connection


class _ManualTimer:
    """A timer handle held by :class:`ManualIOLoop`."""

    __slots__ = ('timer_id', 'deadline', 'callback', 'cancelled')

    def __init__(self, timer_id, deadline, callback):
        self.timer_id = timer_id
        self.deadline = deadline
        self.callback = callback
        self.cancelled = False


class ManualIOLoop:
    """Timer and I/O loop double driven explicitly by the test.

    Timers stay pending until the test advances the clock or calls
    :meth:`process_timeouts`; ``poll`` runs the hooks the test installs to
    simulate network input arriving during an I/O pump.
    """

    def __init__(self):
        self.now = 0.0
        self._timers = {}
        self._next_timer_id = 1
        self.poll_calls = 0
        self.process_timeouts_calls = 0
        self.poll_hooks = []

    def call_later(self, delay, callback):
        timer_id = self._next_timer_id
        self._next_timer_id += 1
        self._timers[timer_id] = _ManualTimer(
            timer_id, self.now + delay, callback)
        return timer_id

    def remove_timeout(self, timer_id):
        timer = self._timers.get(timer_id)
        if timer is not None:
            timer.cancelled = True
            timer.callback = None

    def advance(self, seconds):
        self.now += seconds

    def process_timeouts(self):
        self.process_timeouts_calls += 1
        due = [
            timer for timer in self._timers.values()
            if not timer.cancelled and timer.deadline <= self.now
        ]
        for timer in sorted(
                due, key=lambda item: (item.deadline, item.timer_id)):
            if timer.cancelled or timer.callback is None:
                continue
            timer.cancelled = True
            callback = timer.callback
            timer.callback = None
            callback()

    def poll(self):
        self.poll_calls += 1
        for hook in list(self.poll_hooks):
            hook()

    def close(self):
        pass


class ManualConnection:
    """Stub connection exposing the surface BlockingConnection drives."""

    is_closed = False
    is_open = True

    def __init__(self):
        self.ioloop = ManualIOLoop()
        self._transport = None
        self.close_callbacks = []
        self.blocked_callbacks = []
        self.unblocked_callbacks = []
        self.threadsafe_callbacks = []

    def add_on_close_callback(self, callback):
        self.close_callbacks.append(callback)

    def add_on_connection_blocked_callback(self, callback):
        self.blocked_callbacks.append(callback)

    def add_on_connection_unblocked_callback(self, callback):
        self.unblocked_callbacks.append(callback)

    def _adapter_call_later(self, delay, callback):
        return self.ioloop.call_later(delay, callback)

    def _adapter_remove_timeout(self, timeout_id):
        self.ioloop.remove_timeout(timeout_id)

    def _adapter_add_callback_threadsafe(self, callback):
        self.threadsafe_callbacks.append(callback)


def make_blocking_connection():
    """Build a BlockingConnection wired to a :class:`ManualConnection`."""
    impl = ManualConnection()
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', DeprecationWarning)
        with mock.patch.object(blocking_connection.BlockingConnection,
                               '_create_connection',
                               return_value=impl):
            connection = blocking_connection.BlockingConnection(None)
    return connection, impl


def blocked_frame(reason='manual'):
    return pika.frame.Method(0, pika.spec.Connection.Blocked(reason=reason))


class BlockingConnectionDispatchRoundTests(unittest.TestCase):
    """The one-round ready-event boundary."""

    def test_cancel_later_timer_then_new_timer_waits_for_next_round(self):
        events = []
        connection, impl = make_blocking_connection()
        loop = impl.ioloop
        new_timer_id = []

        def callback_a():
            events.append('A')
            connection.remove_timeout(b_timer_id)
            timer_id = connection.call_later(
                0, lambda: events.append('C'))
            new_timer_id.append(timer_id)
            # The stub's zero-delay timer is due; pumping it makes C ready
            # while A's callback is still on the stack.
            loop.process_timeouts()

        def callback_b():
            events.append('B')

        a_timer_id = connection.call_later(0, callback_a)
        b_timer_id = connection.call_later(0, callback_b)
        loop.process_timeouts()
        self.assertEqual(
            [evt.timer_id for evt in connection._ready_events],
            [a_timer_id, b_timer_id])

        connection.process_data_events(time_limit=0)
        self.assertEqual(events, ['A'])

        connection.process_data_events(time_limit=0)
        self.assertEqual(events, ['A', 'C'])

        connection.process_data_events(time_limit=0)
        self.assertEqual(events, ['A', 'C'])
        self.assertNotIn('B', events)
        self.assertEqual(len(new_timer_id), 1)

    def test_callback_error_returns_to_caller_and_keeps_d_before_c(self):
        events = []
        error = RuntimeError('A failed after registering C')
        connection, impl = make_blocking_connection()
        loop = impl.ioloop
        new_timer_id = []

        def callback_a():
            events.append('A')
            connection.remove_timeout(b_timer_id)
            timer_id = connection.call_later(
                0, lambda: events.append('C'))
            new_timer_id.append(timer_id)
            loop.process_timeouts()
            raise error

        def callback_b():
            events.append('B')

        def callback_d():
            events.append('D')

        a_timer_id = connection.call_later(0, callback_a)
        b_timer_id = connection.call_later(0, callback_b)
        d_timer_id = connection.call_later(0, callback_d)
        loop.process_timeouts()
        self.assertEqual(
            [evt.timer_id for evt in connection._ready_events
             if isinstance(evt, blocking_connection._TimerEvt)],
            [a_timer_id, b_timer_id, d_timer_id])

        with self.assertRaises(RuntimeError) as caught:
            connection.process_data_events(time_limit=0)
        self.assertIs(caught.exception, error)
        self.assertEqual(events, ['A'])

        pending_timer_ids = [
            evt.timer_id for evt in connection._ready_events
            if isinstance(evt, blocking_connection._TimerEvt)
        ]
        self.assertEqual(pending_timer_ids,
                         [d_timer_id, new_timer_id[0]])

        connection.process_data_events(time_limit=0)
        self.assertEqual(events, ['A', 'D', 'C'])

    def test_timer_and_connection_notifications_dispatch_in_queue_order(self):
        events = []
        connection, impl = make_blocking_connection()
        loop = impl.ioloop
        frame = blocked_frame()

        connection.call_later(0, lambda: events.append('timer-1'))
        loop.process_timeouts()

        connection._on_connection_blocked(
            lambda method_frame: events.append('blocked-1'), impl, frame)

        connection.call_later(0, lambda: events.append('timer-2'))
        loop.process_timeouts()

        connection.process_data_events(time_limit=0)
        self.assertEqual(events, ['timer-1', 'blocked-1', 'timer-2'])

    def test_nested_process_events_pumps_io_but_keeps_outer_round(self):
        events = []
        nested_io = {}
        connection, impl = make_blocking_connection()
        loop = impl.ioloop
        frame = blocked_frame()

        def on_blocked(_method_frame):
            events.append('blocked-from-io')

        def callback_a():
            events.append('A-start')
            nested_io['poll_before'] = loop.poll_calls
            nested_io['timeouts_before'] = loop.process_timeouts_calls
            loop.poll_hooks.append(
                lambda: connection._on_connection_blocked(
                    on_blocked, impl, frame))
            connection.process_data_events(time_limit=0)
            nested_io['poll_after'] = loop.poll_calls
            nested_io['timeouts_after'] = loop.process_timeouts_calls
            events.append('A-end')

        def callback_b():
            events.append('B')

        connection.call_later(0, callback_a)
        connection.call_later(0, callback_b)
        loop.process_timeouts()

        connection.process_data_events(time_limit=0)
        self.assertEqual(events, ['A-start', 'A-end', 'B'])
        self.assertGreater(nested_io['poll_after'],
                           nested_io['poll_before'])
        self.assertGreater(nested_io['timeouts_after'],
                           nested_io['timeouts_before'])

        connection.process_data_events(time_limit=0)
        self.assertEqual(
            events,
            ['A-start', 'A-end', 'B', 'blocked-from-io'])


if __name__ == '__main__':
    unittest.main()
