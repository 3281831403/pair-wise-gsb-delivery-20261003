"""Regression tests for ordered serial channel RPC completion."""

import unittest
from types import SimpleNamespace
from unittest import mock

from pika import channel, exceptions, frame, spec
from pika.callback import CallbackManager


class ChannelRpcCompletionOrderTests(unittest.TestCase):

    def setUp(self):
        self.connection = SimpleNamespace(callbacks=CallbackManager())
        self.channel = channel.Channel(self.connection, 1, None)
        self.channel._set_state(self.channel.OPEN)
        self.channel._add_callbacks()
        self.events = []
        self.failures = []
        self.attempts = []
        self.sent = []

    def tearDown(self):
        self.connection = None
        self.channel = None

    def reply_qos_ok(self):
        method_frame = frame.Method(1, spec.Basic.QosOk())
        return self.channel.callbacks.process(
            1, method_frame.method, self.connection, method_frame)

    def install_send_stub(self, fail_counts=()):
        def send(method, *_args):
            count = method.prefetch_count
            self.attempts.append(count)
            if count in fail_counts:
                raise ValueError(f'{count} not encoded')
            self.sent.append(count)

        self.channel._send_method = send

    def submit_qos(self, count, name, *, with_error_sink=True):
        def on_success(_method_frame, label=name):
            self.events.append(f'{label} ok')

        def on_error(error, label=name):
            self.failures.append((label, error))

        if with_error_sink:
            self.channel.basic_qos(prefetch_count=count,
                                   callback=on_success,
                                   on_error=on_error)
        else:
            self.channel.basic_qos(prefetch_count=count, callback=on_success)

    def assert_no_outstanding_requests(self):
        self.assertEqual(list(self.channel._blocked), [])
        self.assertIsNone(self.channel._blocking)
        self.assertIsNone(self.channel._active_rpc)
        self.assertIsNone(
            self.channel.callbacks.pending(1, spec.Basic.QosOk))

    def test_queued_encoding_failure_reports_b_and_keeps_a_c_callbacks(self):
        self.install_send_stub(fail_counts=(2,))
        self.submit_qos(1, 'A')
        self.submit_qos(2, 'B')
        self.submit_qos(3, 'C')

        self.reply_qos_ok()
        self.reply_qos_ok()

        self.assertEqual(self.attempts, [1, 2, 3])
        self.assertEqual(self.sent, [1, 3])
        self.assertEqual(self.events, ['A ok', 'C ok'])
        self.assertEqual([name for name, _error in self.failures], ['B'])
        name, error = self.failures[0]
        self.assertEqual(name, 'B')
        self.assertIsInstance(error, ValueError)
        self.assertEqual(str(error), '2 not encoded')
        self.assert_no_outstanding_requests()

    def test_queued_failure_without_error_sink_is_contained(self):
        self.install_send_stub(fail_counts=(2,))
        self.submit_qos(1, 'A', with_error_sink=False)
        self.submit_qos(2, 'B', with_error_sink=False)
        self.submit_qos(3, 'C', with_error_sink=False)

        self.reply_qos_ok()
        self.reply_qos_ok()

        self.assertEqual(self.events, ['A ok', 'C ok'])
        self.assertEqual(self.sent, [1, 3])
        self.assertEqual(self.failures, [])
        self.assert_no_outstanding_requests()

    def test_raising_error_sink_does_not_starve_success_callbacks(self):
        self.install_send_stub(fail_counts=(2,))

        def raising_error_sink(_error):
            raise RuntimeError('error sink failed')

        self.channel.basic_qos(
            prefetch_count=1,
            callback=lambda _frame: self.events.append('A ok'))
        self.channel.basic_qos(
            prefetch_count=2,
            callback=lambda _frame: self.events.append('B ok'),
            on_error=raising_error_sink)
        self.channel.basic_qos(
            prefetch_count=3,
            callback=lambda _frame: self.events.append('C ok'))

        self.reply_qos_ok()
        self.reply_qos_ok()

        self.assertEqual(self.events, ['A ok', 'C ok'])
        self.assert_no_outstanding_requests()

    def test_post_write_disconnect_distinguishes_unknown_from_not_sent(self):
        self.install_send_stub()
        close_reasons = []
        self.channel.add_on_close_callback(
            lambda _channel, reason: close_reasons.append(reason))

        self.submit_qos(1, 'A')
        self.submit_qos(2, 'B')
        self.submit_qos(3, 'C')
        self.reply_qos_ok()

        self.assertEqual(self.sent, [1, 2])
        self.assertEqual(self.channel._blocking, spec.Basic.Qos.NAME)
        self.assertEqual(
            self.channel._blocked[0][0].prefetch_count, 3)

        reason = exceptions.StreamLostError('connection lost')
        self.channel._on_close_meta(reason)

        self.assertTrue(self.channel.is_closed)
        self.assertEqual(close_reasons, [reason])
        self.assertEqual([name for name, _error in self.failures],
                         ['B', 'C'])

        b_name, b_error = self.failures[0]
        c_name, c_error = self.failures[1]
        self.assertEqual((b_name, c_name), ('B', 'C'))
        self.assertIsInstance(b_error, exceptions.RpcRequestOutcomeUnknown)
        self.assertEqual(b_error.method_name, spec.Basic.Qos.NAME)
        self.assertIs(b_error.reason, reason)
        self.assertIs(b_error.__cause__, reason)

        self.assertIsInstance(c_error, exceptions.RpcRequestNotSent)
        self.assertEqual(c_error.method_name, spec.Basic.Qos.NAME)
        self.assertIs(c_error.reason, reason)
        self.assertIs(c_error.__cause__, reason)

        self.assertEqual(self.sent, [1, 2])
        self.assertEqual(list(self.channel._blocked), [])
        self.assertIsNone(self.channel._active_rpc)

    def test_d_submitted_from_success_callback_keeps_c_position(self):
        self.install_send_stub(fail_counts=(2,))
        queue_when_d_submitted = []

        def on_a_success(_method_frame):
            self.events.append('A ok')
            self.channel.basic_qos(
                prefetch_count=4,
                callback=lambda _frame: self.events.append('D ok'),
                on_error=lambda error: self.failures.append(('D', error)))
            queue_when_d_submitted.append(
                [entry[0].prefetch_count for entry in self.channel._blocked])

        self.channel.basic_qos(prefetch_count=1, callback=on_a_success)
        self.submit_qos(2, 'B')
        self.submit_qos(3, 'C')

        self.reply_qos_ok()

        self.assertEqual(queue_when_d_submitted, [[4]])
        self.assertEqual(self.attempts, [1, 2, 3])
        self.assertEqual(self.events, ['A ok'])
        self.assertEqual([name for name, _error in self.failures], ['B'])
        self.assertEqual(self.channel._blocking, spec.Basic.Qos.NAME)
        self.assertEqual(
            self.channel._blocked[0][0].prefetch_count, 4)

        self.reply_qos_ok()
        self.assertEqual(self.attempts, [1, 2, 3, 4])
        self.assertEqual(self.sent, [1, 3, 4])
        self.assertEqual(self.events, ['A ok', 'C ok'])

        self.reply_qos_ok()
        self.assertEqual(self.events, ['A ok', 'C ok', 'D ok'])
        self.assert_no_outstanding_requests()

    def test_direct_send_error_propagates_without_error_sink_callback(self):
        error_sink = mock.Mock()
        self.channel._send_method = mock.Mock(
            side_effect=TypeError('encode failed'))

        with self.assertRaises(TypeError):
            self.channel.basic_qos(prefetch_count=1,
                                   callback=lambda _frame: None,
                                   on_error=error_sink)

        error_sink.assert_not_called()
        self.assertIsNone(self.channel._blocking)
        self.assertEqual(list(self.channel._blocked), [])
        self.assertIsNone(self.channel._active_rpc)
        self.assertIsNone(
            self.channel.callbacks.pending(1, spec.Basic.QosOk))

    def test_invalid_error_sink_is_rejected_before_send(self):
        with self.assertRaises(TypeError):
            self.channel.basic_qos(prefetch_count=1, on_error='not callable')

        self.assertEqual(self.attempts, [])

    def test_normal_closeok_is_not_reconciled_as_outcome_unknown(self):
        close_reasons = []
        sent_methods = []
        self.channel.add_on_close_callback(
            lambda _channel, reason: close_reasons.append(reason))

        def send_close(method, *_args):
            sent_methods.append(type(method))

        self.channel._send_method = send_close

        with mock.patch.object(self.channel, '_fail_rpc_entry') as fail_entry:
            self.channel.close()
            self.assertTrue(self.channel.is_closing)

            close_ok = frame.Method(1, spec.Channel.CloseOk())
            self.channel.callbacks.process(1, close_ok.method,
                                           self.connection, close_ok)

            fail_entry.assert_not_called()

        self.assertTrue(self.channel.is_closed)
        self.assertEqual(len(close_reasons), 1)
        self.assertIsInstance(close_reasons[0],
                              exceptions.ChannelClosedByClient)
        self.assertIn(spec.Channel.Close, sent_methods)

    def test_outcome_exception_types_are_distinct_channel_errors(self):
        self.assertTrue(
            issubclass(exceptions.RpcRequestNotSent,
                       exceptions.AMQPChannelError))
        self.assertTrue(
            issubclass(exceptions.RpcRequestOutcomeUnknown,
                       exceptions.AMQPChannelError))
        self.assertIsNot(exceptions.RpcRequestNotSent,
                         exceptions.RpcRequestOutcomeUnknown)


if __name__ == '__main__':
    unittest.main()
