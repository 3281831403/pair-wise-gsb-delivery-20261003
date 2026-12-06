import asyncio
import json
import unittest
from types import SimpleNamespace
from urllib.parse import urlparse

from nats.aio.client import Client
from nats.protocol.parser import Parser

from tests.utils import async_test


def info_frame(server_id, **extra):
    payload = {"server_id": server_id, "version": "2.17.0", "max_payload": 1048576}
    payload.update(extra)
    return b"INFO " + json.dumps(payload, separators=(",", ":")).encode() + b"\r\n"


def msg_frame(text, subject="updates", sid=1):
    body = text.encode()
    return f"MSG {subject} {sid} 0 {len(body)}\r\n".encode() + body + b"\r\n"


class ObserverFailure(RuntimeError):
    pass


class StateRejected(RuntimeError):
    pass


class BoundaryConnection:
    """Connection double with separate state acceptance and observation phases."""

    def __init__(self, *, observer_fails_once=True, reject_server=None):
        self.info_calls = 0
        self.confirmed = []
        self.current_server_id = "initial"
        self.messages = []
        self.observer_calls = 0
        self.observer_fails_once = observer_fails_once
        self.reject_server = reject_server

    async def _process_info(self, info):
        self.info_calls += 1
        server_id = str(info["server_id"])

        if self.reject_server is not None and server_id == self.reject_server:
            raise StateRejected(f"state acceptance rejected {server_id!r}")
        self.current_server_id = server_id
        self.confirmed.append(server_id)

        self.observer_calls += 1
        if self.observer_fails_once and self.observer_calls == 1:
            raise ObserverFailure("observer callback failed on first call")

    async def _process_msg(self, sid, subject, reply, payload, headers=None):
        self.messages.append(bytes(payload).decode())


class InfoAcknowledgmentBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()

    @async_test
    async def test_info_frame_is_not_replayed_after_observer_failure(self):
        nc = BoundaryConnection()
        ps = Parser(nc)
        chunk = info_frame("srv-a") + msg_frame("ok")

        with self.assertRaises(ObserverFailure):
            await ps.parse(chunk)

        self.assertEqual(nc.info_calls, 1)
        self.assertEqual(nc.confirmed, ["srv-a"])
        self.assertNotIn(b"INFO", bytes(ps.buf))
        self.assertIn(b"MSG updates 1 0 2\r\nok\r\n", bytes(ps.buf))

        await ps.parse(b"")

        self.assertEqual(nc.messages, ["ok"])
        self.assertEqual(nc.info_calls, 1)
        self.assertEqual(ps.buf, bytearray())

    @async_test
    async def test_state_acceptance_failure_is_independent_and_later_frame_proceeds(self):
        nc = BoundaryConnection(reject_server="srv-b")
        ps = Parser(nc)

        with self.assertRaises(StateRejected) as ctx:
            await ps.parse(info_frame("srv-b") + msg_frame("after-reject"))
        self.assertIn("srv-b", str(ctx.exception))

        self.assertEqual(nc.confirmed, [])
        self.assertEqual(nc.current_server_id, "initial")

        await ps.parse(b"")
        self.assertEqual(nc.messages, ["after-reject"])
        self.assertEqual(nc.info_calls, 1)

    @async_test
    async def test_two_consecutive_infos_keep_enqueue_order(self):
        nc = BoundaryConnection(observer_fails_once=False)
        ps = Parser(nc)

        await ps.parse(info_frame("srv-1") + info_frame("srv-2"))

        self.assertEqual(nc.info_calls, 2)
        self.assertEqual(nc.confirmed, ["srv-1", "srv-2"])
        self.assertEqual(nc.current_server_id, "srv-2")
        self.assertEqual(ps.buf, bytearray())

    @async_test
    async def test_real_client_isolates_failing_info_observer_and_reports_it(self):
        client = Client()
        client._current_server = SimpleNamespace(uri=urlparse("nats://127.0.0.1:4222"), url_credentials=None)
        client.options = {"dont_randomize": True}

        reported = []

        async def recording_error_cb(exc):
            reported.append(exc)

        async def failing_discovered_cb():
            raise ObserverFailure("discovered-server observer first callback failed")

        client._error_cb = recording_error_cb
        client._discovered_server_cb = failing_discovered_cb

        await client._ps.parse(info_frame("srv-real", connect_urls=["127.0.0.1:4222"]))

        self.assertEqual(len(reported), 1)
        self.assertIsInstance(reported[0], ObserverFailure)
        self.assertIn("observer first callback failed", str(reported[0]))
        self.assertEqual(
            [(srv.uri.hostname, srv.uri.port) for srv in client._server_pool],
            [("127.0.0.1", 4222)],
        )
        self.assertEqual(client._ps.buf, bytearray())

        await client._ps.parse(info_frame("srv-real-2", ldm=False))
        self.assertEqual(len(reported), 1)
        self.assertEqual(client._ps.buf, bytearray())


if __name__ == "__main__":
    unittest.main()
