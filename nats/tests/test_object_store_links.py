# Copyright 2026 The NATS Authors
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""
Acceptance tests for link-aware ObjectStore reads with explicit commit rules.

The deciding scenario mirrors the acceptance probe: an alias points at an
object stored in two small chunks; the first read declares a digest that does
not match the content and requests atomic output, so the local non-addressable
receiver must stay untouched; the second read uses the correct digest and
returns the full payload together with verification evidence naming the exact
terminal object and chunk generation (version) that was verified.

The fixture starts a private ``nats-server`` with JetStream on a random port
unless ``NATS_URL`` points at an existing server. The binary is discovered via
``NATS_SERVER_BIN``, ``PATH``, the usual ``~/nats-server`` location or the
bundled benchmark binary tree.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from typing import List, Optional

import nats
from nats.js import api
from nats.js.errors import DigestMismatchError, LinkIsABucketError, ObjectLinkCycleError

DATA = b"abcd"
GOOD_DIGEST = "SHA-256=" + base64.urlsafe_b64encode(hashlib.sha256(DATA).digest()).decode()
BAD_DIGEST = "SHA-256=" + base64.urlsafe_b64encode(hashlib.sha256(b"not-the-content").digest()).decode()
DATA_V2 = b"bbbb"
GOOD_DIGEST_V2 = "SHA-256=" + base64.urlsafe_b64encode(hashlib.sha256(DATA_V2).digest()).decode()


class RecordingReceiver:
    """
    A local non-addressable sink: only ``write`` is part of its surface.

    Bytes passed to ``write`` are appended to the receiver's own buffer, which
    may start with pre-existing content. There is no ``seek``/``truncate``/
    ``fileno`` so an atomic read cannot retract anything it did not write.
    """

    def __init__(self, prefix: bytes = b"") -> None:
        self._buffer = bytearray(prefix)
        self.writes: List[bytes] = []

    def write(self, data: bytes) -> int:
        payload = bytes(data)
        self.writes.append(payload)
        self._buffer.extend(payload)
        return len(payload)

    def content(self) -> bytes:
        return bytes(self._buffer)

    @property
    def write_count(self) -> int:
        return len(self.writes)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_tcp(port: int, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"nats-server did not listen on port {port}")


def _find_server_binary() -> Optional[str]:
    configured = os.environ.get("NATS_SERVER_BIN", "").strip()
    if configured and Path(configured).is_file():
        return configured
    on_path = shutil.which("nats-server")
    if on_path:
        return on_path
    candidates = [
        Path.home() / "nats-server" / "nats-server.exe",
        Path.home() / "nats-server" / "nats-server",
        Path(__file__).resolve().parent / "nats-server" / "nats-server.exe",
        Path(__file__).resolve().parent / "nats-server.exe",
    ]
    gsb_bin_root = Path(r"F:\GSB\nats-server-bin")
    if gsb_bin_root.is_dir():
        candidates.extend(sorted(gsb_bin_root.rglob("nats-server.exe")))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


class ObjectLinkReadTest(unittest.TestCase):
    server_proc: Optional[subprocess.Popen] = None
    store_dir: Optional[str] = None
    server_log = None
    server_log_path: Optional[str] = None
    url: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        cls.url = os.environ.get("NATS_URL", "").strip()
        if cls.url:
            return
        binary = _find_server_binary()
        if not binary:
            raise unittest.SkipTest("nats-server binary not found (set NATS_SERVER_BIN or NATS_URL)")
        client_port = _free_port()
        monitor_port = _free_port()
        run_id = os.urandom(6).hex()
        temp_root = tempfile.gettempdir()
        cls.store_dir = os.path.join(temp_root, f"nats-obj-links-store-{run_id}")
        cls.server_log_path = os.path.join(temp_root, f"nats-obj-links-{run_id}.log")
        cls.server_log = open(cls.server_log_path, "wb")
        cls.server_proc = subprocess.Popen(
            [
                binary,
                "-p",
                str(client_port),
                "-m",
                str(monitor_port),
                "-a",
                "127.0.0.1",
                "-js",
                f"--store_dir={cls.store_dir}",
            ],
            stdin=subprocess.DEVNULL,
            stdout=cls.server_log,
            stderr=subprocess.STDOUT,
            cwd=temp_root,
        )
        try:
            _wait_for_tcp(client_port, timeout=30.0)
        except Exception:
            if cls.server_proc.poll() is None:
                cls.server_proc.kill()
            log_tail = ""
            try:
                with open(cls.server_log_path, "r", encoding="utf-8", errors="replace") as log_file:
                    log_tail = log_file.read()[-4000:]
            except OSError:
                pass
            raise RuntimeError(
                f"nats-server did not listen on port {client_port}\n{log_tail}"
            ) from None
        finally:
            if cls.server_log is not None:
                cls.server_log.close()
                cls.server_log = None
        cls.url = f"nats://127.0.0.1:{client_port}"

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.server_proc is not None:
            cls.server_proc.kill()
            cls.server_proc.wait(timeout=10)
        if cls.server_log is not None:
            cls.server_log.close()
            cls.server_log = None
        if cls.store_dir:
            shutil.rmtree(cls.store_dir, ignore_errors=True)
        if cls.server_log_path and os.path.exists(cls.server_log_path):
            try:
                os.remove(cls.server_log_path)
            except OSError:
                pass

    def run_async(self, coro):
        return asyncio.run(coro)

    async def _setup(self):
        nc = await nats.connect(self.url)
        js = nc.jetstream()
        suffix = os.urandom(3).hex()
        src = await js.create_object_store(f"src{suffix}")
        alias = await js.create_object_store(f"al{suffix}")
        chain = await js.create_object_store(f"ch{suffix}")
        cycle = await js.create_object_store(f"cy{suffix}")
        life = await js.create_object_store(f"lf{suffix}")

        info = await src.put(
            "data",
            DATA,
            meta=api.ObjectMeta(name="data", options=api.ObjectMetaOptions(max_chunk_size=2)),
        )
        self.assertEqual(info.chunks, 2)
        self.assertEqual(info.digest, GOOD_DIGEST)

        async def link(store, name, bucket, target):
            await store.put(
                name,
                b"",
                meta=api.ObjectMeta(
                    name=name,
                    options=api.ObjectMetaOptions(link=api.ObjectLink(bucket=bucket, name=target)),
                ),
            )

        await link(alias, "link", src._name, "data")
        await link(chain, "a1", alias._name, "link")
        await link(cycle, "c1", cycle._name, "c2")
        await link(cycle, "c2", cycle._name, "c1")
        await link(life, "g", src._name, "data")
        info_v2 = await src.put(
            "data2",
            DATA_V2,
            meta=api.ObjectMeta(name="data2", options=api.ObjectMetaOptions(max_chunk_size=2)),
        )
        return nc, js, src, alias, chain, cycle, life, info, info_v2

    def test_deciding_bad_then_correct_digest_atomic(self):
        async def scenario():
            nc, js, src, alias, chain, cycle, life, info, info_v2 = await self._setup()
            observed = []
            ok_result = None
            for label, digest in (("bad", BAD_DIGEST), ("ok", GOOD_DIGEST)):
                sink = RecordingReceiver()
                try:
                    result = await alias.get(
                        "link", writeinto=sink, atomic=True, expected_digest=digest
                    )
                except DigestMismatchError:
                    result = None
                observed.append([label, sink.content().decode("latin-1")])
                if label == "ok":
                    ok_result = result
            await nc.close()
            return observed, ok_result, info, src._name

        observed, result, info, src_bucket = self.run_async(scenario())
        self.assertEqual(observed, [["bad", ""], ["ok", "abcd"]])
        self.assertIsNotNone(result)
        self.assertTrue(result.verified)
        self.assertEqual(result.verification.bucket, src_bucket)
        self.assertEqual(result.verification.name, "data")
        self.assertEqual(result.verification.nuid, info.nuid)

    def test_verification_reports_actual_object_and_version(self):
        async def scenario():
            nc, js, src, alias, chain, cycle, life, info, info_v2 = await self._setup()
            sink = RecordingReceiver()
            result = await alias.get(
                "link", writeinto=sink, atomic=True, expected_digest=GOOD_DIGEST
            )
            await nc.close()
            return sink, result, info, src, alias

        sink, result, info, src, alias = self.run_async(scenario())
        self.assertEqual(sink.content(), DATA)
        report = result.verification
        self.assertIsNotNone(report)
        self.assertTrue(report.verified)
        self.assertEqual(report.bucket, src._name)
        self.assertEqual(report.name, "data")
        self.assertEqual(report.nuid, info.nuid)
        self.assertEqual(report.version, info.nuid)
        self.assertEqual(report.revision, info.nuid)
        self.assertEqual(report.digest_actual, GOOD_DIGEST)
        self.assertEqual(report.digest_expected, GOOD_DIGEST)
        self.assertEqual(report.digest_source, "metadata+caller")
        self.assertEqual(len(result.link_path), 1)
        hop = result.link_path[0]
        self.assertEqual((hop.bucket, hop.name), (alias._name, "link"))
        self.assertEqual(hop.target_bucket, src._name)
        self.assertEqual(hop.target_name, "data")
        self.assertEqual(report.link_path, result.link_path)
        self.assertEqual(result.report, result.verification)
        self.assertEqual(result.verification_result, result.verification)

    def test_preexisting_receiver_content_survives_failure(self):
        async def scenario():
            nc, js, src, alias, chain, cycle, life, info, info_v2 = await self._setup()
            sink = RecordingReceiver(prefix=b"KEEP-")
            with self.assertRaises(DigestMismatchError):
                await alias.get(
                    "link", writeinto=sink, atomic=True, expected_digest=BAD_DIGEST
                )
            after_failure = sink.content()
            writes_after_failure = sink.write_count
            result = await alias.get(
                "link", writeinto=sink, atomic=True, expected_digest=GOOD_DIGEST
            )
            after_success = sink.content()
            await nc.close()
            return after_failure, writes_after_failure, after_success, result.verified

        before, writes, after, verified = self.run_async(scenario())
        self.assertEqual(before, b"KEEP-")
        self.assertEqual(writes, 0)
        self.assertEqual(after, b"KEEP-abcd")
        self.assertTrue(verified)

    def test_atomic_append_to_real_file_receiver(self):
        async def scenario():
            nc, js, src, alias, chain, cycle, life, info, info_v2 = await self._setup()
            with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as tmp:
                path = tmp.name
            try:
                with open(path, "wb") as handle:
                    handle.write(b"PRE-")
                with open(path, "ab") as sink:
                    with self.assertRaises(DigestMismatchError):
                        await alias.get(
                            "link", writeinto=sink, commit="atomic", expected_digest=BAD_DIGEST
                        )
                with open(path, "rb") as handle:
                    after_failure = handle.read()
                with open(path, "ab") as sink:
                    result = await alias.get(
                        "link", writeinto=sink, commit="atomic", expected_digest=GOOD_DIGEST
                    )
                with open(path, "rb") as handle:
                    after_success = handle.read()
            finally:
                os.remove(path)
            await nc.close()
            return after_failure, after_success, result.verified

        after_failure, after_success, verified = self.run_async(scenario())
        self.assertEqual(after_failure, b"PRE-")
        self.assertEqual(after_success, b"PRE-abcd")
        self.assertTrue(verified)

    def test_multilevel_chain_and_cycle_path(self):
        async def scenario():
            nc, js, src, alias, chain, cycle, life, info, info_v2 = await self._setup()
            sink = RecordingReceiver()
            result = await chain.get(
                "a1", writeinto=sink, atomic=True, expected_digest=GOOD_DIGEST
            )
            chain_content = sink.content()
            hops = [
                (hop.bucket, hop.name, hop.target_bucket, hop.target_name)
                for hop in result.link_path
            ]
            cycle_message = None
            cycle_path = None
            with self.assertRaises(ObjectLinkCycleError) as ctx:
                await cycle.get("c1", atomic=True)
            cycle_message = str(ctx.exception)
            cycle_path = list(ctx.exception.path)
            with self.assertRaises(ObjectLinkCycleError):
                await cycle.read_stream("c1", expected_digest=GOOD_DIGEST)
            # Ordinary chain reads keep working after a cycle was detected.
            sink2 = RecordingReceiver()
            again = await chain.get(
                "a1", writeinto=sink2, atomic=True, expected_digest=GOOD_DIGEST
            )
            await nc.close()
            return (
                chain_content,
                hops,
                result.verification.bucket,
                src._name,
                cycle_message,
                cycle_path,
                sink2.content(),
                again.verified,
                chain._name,
                alias._name,
            )

        (
            content,
            hops,
            terminal_bucket,
            src_bucket,
            message,
            path,
            again_content,
            verified,
            chain_bucket,
            alias_bucket,
        ) = self.run_async(scenario())
        self.assertEqual(content, DATA)
        self.assertEqual(len(hops), 2)
        self.assertEqual(hops[0], (chain_bucket, "a1", alias_bucket, "link"))
        self.assertEqual(hops[1], (alias_bucket, "link", src_bucket, "data"))
        self.assertEqual(terminal_bucket, src_bucket)
        self.assertIn("c1", message)
        self.assertIn("c2", message)
        self.assertTrue(any("c1" in node for node in path))
        self.assertTrue(any("c2" in node for node in path))
        self.assertEqual(path[0], path[-1])
        self.assertEqual(again_content, DATA)
        self.assertTrue(verified)
        self.assertEqual(chain_bucket, hops[0][0])
        self.assertEqual(alias_bucket, hops[1][0])

    def test_link_to_bucket_raises(self):
        async def scenario():
            nc, js, src, alias, chain, cycle, life, info, info_v2 = await self._setup()
            bucket_link = await js.create_object_store(f"bl{os.urandom(3).hex()}")
            await bucket_link.put(
                "dir",
                b"",
                meta=api.ObjectMeta(
                    name="dir",
                    options=api.ObjectMetaOptions(link=api.ObjectLink(bucket=src._name)),
                ),
            )
            with self.assertRaises(LinkIsABucketError):
                await bucket_link.get("dir", atomic=True)
            await nc.close()

        self.run_async(scenario())

    def test_started_read_keeps_pinned_reference_after_retarget(self):
        async def scenario():
            nc, js, src, alias, chain, cycle, life, info, info_v2 = await self._setup()
            pinned_info, pinned_store, pinned_hops = await life._resolve_link_chain("g")
            self.assertEqual(pinned_info.nuid, info.nuid)
            await life.put(
                "g",
                b"",
                meta=api.ObjectMeta(
                    name="g",
                    options=api.ObjectMetaOptions(
                        link=api.ObjectLink(bucket=src._name, name="data2")
                    ),
                ),
            )
            sink = RecordingReceiver()
            pinned = await life._stream_pinned(
                name="g",
                info=pinned_info,
                store=pinned_store,
                hops=pinned_hops,
                writeinto=sink,
                commit="atomic",
                expected_digest=GOOD_DIGEST,
            )
            sink2 = RecordingReceiver()
            retargeted = await life.get(
                "g",
                writeinto=sink2,
                atomic=True,
                expected_digest=GOOD_DIGEST_V2,
            )
            await nc.close()
            return (
                sink.content(),
                pinned.verification.nuid,
                info.nuid,
                sink2.content(),
                retargeted.verification.nuid,
                info_v2.nuid,
                pinned.link_path[0].target_name,
            )

        (
            old_content,
            pinned_nuid,
            old_nuid,
            new_content,
            new_nuid,
            v2_nuid,
            pinned_target,
        ) = self.run_async(scenario())
        self.assertEqual(old_content, DATA)
        self.assertEqual(pinned_nuid, old_nuid)
        self.assertEqual(pinned_target, "data")
        self.assertNotEqual(old_nuid, v2_nuid)
        self.assertEqual(new_content, DATA_V2)
        self.assertEqual(new_nuid, v2_nuid)

    def test_legacy_read_styles_remain(self):
        async def scenario():
            nc, js, src, alias, chain, cycle, life, info, info_v2 = await self._setup()
            memory = await alias.get("link")
            direct_sink = RecordingReceiver()
            direct_result = await alias.get(
                "link", writeinto=direct_sink, commit="direct", expected_digest=GOOD_DIGEST
            )
            positional = RecordingReceiver()
            positional_result = await src.get("data", positional, False)
            default_sink = RecordingReceiver()
            default_result = await src.get("data", default_sink)
            await nc.close()
            return (
                memory.data,
                direct_sink.content(),
                direct_result.verified,
                positional.content(),
                positional_result.verified,
                default_sink.content(),
                default_result.verification.bucket,
                default_result.link_path,
                src._name,
            )

        (
            memory_data,
            direct_content,
            direct_verified,
            positional_content,
            positional_verified,
            default_content,
            default_bucket,
            default_path,
            src_bucket,
        ) = self.run_async(scenario())
        self.assertEqual(memory_data, DATA)
        self.assertEqual(direct_content, DATA)
        self.assertTrue(direct_verified)
        self.assertEqual(positional_content, DATA)
        self.assertTrue(positional_verified)
        self.assertEqual(default_content, DATA)
        self.assertEqual(default_bucket, src_bucket)
        self.assertEqual(default_path, [])

    def test_direct_policy_streams_before_digest_failure(self):
        async def scenario():
            nc, js, src, alias, chain, cycle, life, info, info_v2 = await self._setup()
            sink = RecordingReceiver(prefix=b"KEEP-")
            with self.assertRaises(DigestMismatchError):
                await alias.get(
                    "link", writeinto=sink, commit="direct", expected_digest=BAD_DIGEST
                )
            await nc.close()
            return sink.content(), sink.write_count

        content, writes = self.run_async(scenario())
        # The legacy direct rule is preserved: chunks are visible as they
        # arrive, so the full prefix plus payload is present when verification
        # fails -- unlike the atomic rule, which commits nothing.
        self.assertEqual(content, b"KEEP-abcd")
        self.assertGreaterEqual(writes, 2)

    def test_read_stream_defaults_to_atomic(self):
        async def scenario():
            nc, js, src, alias, chain, cycle, life, info, info_v2 = await self._setup()
            bad_sink = RecordingReceiver()
            with self.assertRaises(DigestMismatchError):
                await alias.read_stream("link", writeinto=bad_sink, expected_digest=BAD_DIGEST)
            self.assertEqual(bad_sink.content(), b"")
            good_sink = RecordingReceiver()
            result = await alias.read_stream(
                "link", writeinto=good_sink, expected_digest=GOOD_DIGEST
            )
            await nc.close()
            return good_sink.content(), result.verified, result.commit

        content, verified, commit = self.run_async(scenario())
        self.assertEqual(content, DATA)
        self.assertTrue(verified)
        self.assertEqual(commit, "atomic")


if __name__ == "__main__":
    unittest.main()
