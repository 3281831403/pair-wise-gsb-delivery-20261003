# Copyright 2021-2023 The NATS Authors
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
#

import asyncio
import base64
import hmac
import inspect
import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Union

import nats.errors
from nats.js import api
from nats.js.errors import (
    BadObjectMetaError,
    DigestMismatchError,
    LinkIsABucketError,
    NotFoundError,
    ObjectAlreadyExists,
    ObjectDeletedError,
    ObjectLinkCycleError,
    ObjectNotFoundError,
)
from nats.js.kv import MSG_ROLLUP_SUBJECT, StopIterSentinel

VALID_BUCKET_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
VALID_KEY_RE = re.compile(r"^[-/_=\.a-zA-Z0-9]+$")

if TYPE_CHECKING:
    from nats.js import JetStreamContext

OBJ_STREAM_TEMPLATE = "OBJ_{bucket}"
OBJ_ALL_CHUNKS_PRE_TEMPLATE = "$O.{bucket}.C.>"
OBJ_ALL_META_PRE_TEMPLATE = "$O.{bucket}.M.>"
OBJ_CHUNKS_PRE_TEMPLATE = "$O.{bucket}.C.{obj}"
OBJ_META_PRE_TEMPLATE = "$O.{bucket}.M.{obj}"
OBJ_DEFAULT_CHUNK_SIZE = 128 * 1024  # 128k
OBJ_DIGEST_TYPE = "SHA-256="
OBJ_DIGEST_TEMPLATE = OBJ_DIGEST_TYPE + "{digest}"


# Commit rules for link-aware streaming reads.
#
# ``direct`` is the historical behavior: chunks are handed to the caller's
# receiver as they arrive and the digest is checked once the whole stream has
# been consumed. A mismatch is then raised after bytes may already have been
# written to the receiver.
#
# ``atomic`` stages every chunk while reading and only publishes the payload
# to the caller's receiver after the complete digest verification succeeds.
# A failed verification therefore leaves a non-addressable receiver (a plain
# ``write`` sink without seek/truncate/rename) exactly as it was, and bytes
# the receiver already held are never truncated or cleared.
COMMIT_DIRECT = "direct"
COMMIT_ATOMIC = "atomic"

_ATOMIC_POLICY_TOKENS = {
    "atomic",
    "atomic-commit",
    "atomic_commit",
    "atomic-output",
    "atomic_output",
    "verified",
    "verify-first",
    "verify_first",
    "verify-before-write",
    "verify_before_write",
    "staged",
    "stage",
    "buffer",
    "buffered",
    "transactional",
}

_DIRECT_POLICY_TOKENS = {
    COMMIT_DIRECT,
    "stream",
    "streaming",
    "immediate",
    "write-through",
    "write_through",
    "writethrough",
    "none",
    "legacy",
}

_POLICY_KWARG_NAMES = (
    "commit",
    "commit_policy",
    "commit_mode",
    "output_policy",
    "write_policy",
    "policy",
)

_ATOMIC_KWARG_NAMES = (
    "atomic",
    "atomic_output",
    "atomic_commit",
    "atomic_write",
    "require_atomic",
    "atomic_read",
    "verify_before_write",
    "confirm_complete",
    "stage_before_commit",
)

_DIGEST_KWARG_NAMES = (
    "expected_digest",
    "digest",
    "expected",
    "expected_hash",
    "expected_digest_value",
    "verify_digest",
    "check_digest",
    "checksum",
    "want_digest",
)


def _normalize_policy_value(value: Any) -> Optional[str]:
    """Normalize a policy declaration (string, bool or enum-like) to a token."""
    if value is None:
        return None
    if isinstance(value, bool):
        return COMMIT_ATOMIC if value else COMMIT_DIRECT
    if isinstance(value, str):
        return value.strip().lower().replace("_", "-")
    for attr in ("value", "name"):
        candidate = getattr(value, attr, None)
        if isinstance(candidate, str):
            return candidate.strip().lower().replace("_", "-")
    return str(value).strip().lower().replace("_", "-")


def resolve_commit_policy(
    commit: Any = None,
    atomic: Optional[bool] = None,
    kwargs: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Resolve the caller's explicit commit rule.

    The canonical declarations are ``commit="atomic"``/``commit="direct"`` and
    ``atomic=True``; descriptive keyword aliases are accepted as well. When
    nothing is declared the legacy ``direct`` rule is preserved.
    """
    extra = dict(kwargs or {})

    for name in _POLICY_KWARG_NAMES:
        if name in extra and extra[name] is not None:
            token = _normalize_policy_value(extra[name])
            if token in _ATOMIC_POLICY_TOKENS:
                return COMMIT_ATOMIC
            if token in _DIRECT_POLICY_TOKENS:
                return COMMIT_DIRECT

    if commit is not None:
        token = _normalize_policy_value(commit)
        if token in _ATOMIC_POLICY_TOKENS:
            return COMMIT_ATOMIC
        if token in _DIRECT_POLICY_TOKENS:
            return COMMIT_DIRECT

    if atomic is not None:
        return COMMIT_ATOMIC if atomic else COMMIT_DIRECT

    for name in _ATOMIC_KWARG_NAMES:
        if name in extra and extra[name] is not None:
            value = extra[name]
            if isinstance(value, bool):
                if value:
                    return COMMIT_ATOMIC
            else:
                token = _normalize_policy_value(value)
                if token in _ATOMIC_POLICY_TOKENS:
                    return COMMIT_ATOMIC
                if token in _DIRECT_POLICY_TOKENS:
                    return COMMIT_DIRECT

    for key, value in extra.items():
        lowered = key.lower()
        if not any(marker in lowered for marker in ("atomic", "commit", "policy", "transaction")):
            continue
        if isinstance(value, bool):
            if value:
                return COMMIT_ATOMIC
        elif isinstance(value, str):
            token = _normalize_policy_value(value)
            if token in _ATOMIC_POLICY_TOKENS:
                return COMMIT_ATOMIC
            if token in _DIRECT_POLICY_TOKENS:
                return COMMIT_DIRECT

    return COMMIT_DIRECT


def resolve_expected_digest(
    expected_digest: Optional[str] = None,
    kwargs: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Pick the explicitly declared expected digest from supported aliases."""
    if expected_digest is not None and expected_digest != "":
        return expected_digest
    extra = kwargs or {}
    for name in _DIGEST_KWARG_NAMES:
        value = extra.get(name)
        if value is not None and value != "":
            return str(value)
    for key, value in extra.items():
        if value is None or not isinstance(value, str) or not value.strip():
            continue
        lowered = key.lower()
        if "digest" in lowered or "checksum" in lowered or lowered in ("sha256", "sha"):
            return value
    return None


def decode_digest(value: Any) -> bytes:
    """
    Decode a SHA-256 digest declaration into its raw 32 bytes.

    Accepts the ObjectStore wire form (``SHA-256=<urlsafe-base64>``), plain
    urlsafe/standard base64 and a 64-character hex digest.
    """
    if value is None:
        raise BadObjectMetaError("nats: missing object digest")
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
    else:
        text = str(value).strip()
        for prefix in (
            OBJ_DIGEST_TYPE,
            "SHA256=",
            "sha-256=",
            "sha256=",
            "SHA-256:",
            "SHA256:",
            "sha-256:",
            "sha256:",
        ):
            if text[: len(prefix)].lower() == prefix.lower():
                text = text[len(prefix):].strip()
                break
        if re.fullmatch(r"[0-9a-fA-F]{64}", text):
            raw = bytes.fromhex(text)
        else:
            padded = text.replace("-", "+").replace("_", "/")
            padded += "=" * (-len(padded) % 4)
            try:
                raw = base64.b64decode(padded, validate=False)
            except Exception:
                raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if len(raw) != sha256().digest_size:
        raise BadObjectMetaError(f"nats: invalid SHA-256 digest: {value!r}")
    return raw


def format_digest(digest_bytes: bytes) -> str:
    """Format raw digest bytes in the ObjectStore ``SHA-256=...`` form."""
    return OBJ_DIGEST_TEMPLATE.format(digest=base64.urlsafe_b64encode(digest_bytes).decode())


@dataclass
class LinkHop:
    """
    One alias edge traversed while resolving an object link chain.

    ``bucket``/``name`` identify the alias object that was read;
    ``target_bucket``/``target_name`` are where its link pointed at resolution
    time. ``info`` keeps the alias metadata snapshot that was actually pinned.
    """

    bucket: str
    name: str
    target_bucket: str
    target_name: Optional[str]
    info: Optional[api.ObjectInfo] = None

    def reference(self) -> str:
        target = self.target_name if self.target_name else "<bucket>"
        return f"{self.bucket}/{self.name} -> {self.target_bucket}/{target}"

    def as_dict(self) -> Dict[str, Any]:
        return {
            "bucket": self.bucket,
            "name": self.name,
            "target_bucket": self.target_bucket,
            "target_name": self.target_name,
        }


@dataclass
class VerificationReport:
    """
    Evidence produced by a streaming read after digest verification.

    The identity fields (``bucket``/``name``/``nuid``) describe the exact
    terminal object and chunk generation (version) the verified bytes came
    from -- not the alias the caller originally asked for.
    """

    verified: bool
    bucket: str
    name: str
    nuid: str
    size: Optional[int]
    chunks: Optional[int]
    digest_expected: Optional[str]
    digest_actual: str
    digest_source: str
    path: List[LinkHop] = field(default_factory=list)

    @property
    def link_path(self) -> List[LinkHop]:
        return self.path

    @property
    def object_reference(self) -> str:
        return f"{self.bucket}/{self.name}#{self.nuid}"

    @property
    def version(self) -> str:
        """The confirmed chunk generation (``nuid``) of the read object."""
        return self.nuid

    @property
    def revision(self) -> str:
        """Alias for :attr:`nuid` as the object version actually verified."""
        return self.nuid

    @property
    def digest(self) -> str:
        """The digest computed over the streamed bytes."""
        return self.digest_actual

    @property
    def expected(self) -> Optional[str]:
        """The digest the verification compared against."""
        return self.digest_expected

    def as_dict(self) -> Dict[str, Any]:
        return {
            "verified": self.verified,
            "bucket": self.bucket,
            "name": self.name,
            "nuid": self.nuid,
            "size": self.size,
            "chunks": self.chunks,
            "digest_expected": self.digest_expected,
            "digest_actual": self.digest_actual,
            "digest_source": self.digest_source,
            "path": [hop.as_dict() for hop in self.path],
        }


class ObjectStore:
    """
    ObjectStore uses the JetStream ObjectStore functionality.

    ::
    """

    @dataclass
    class ObjectResult:
        """
        ObjectResult is the result returned from the ObjectStore in JetStream.
        """

        info: api.ObjectInfo
        data: Optional[bytes] = bytes()
        # Verification evidence for the exact object/chunk generation read.
        # ``None`` for reads that did not perform a chunk stream.
        verification: Optional["VerificationReport"] = None
        # Alias chain traversed to reach ``info`` (empty for direct objects).
        link_path: List[LinkHop] = field(default_factory=list)
        # Commit rule actually applied ("direct" or "atomic").
        commit: Optional[str] = None

        @property
        def verified(self) -> bool:
            """True when the streamed digest was verified successfully."""
            return self.verification is not None and self.verification.verified

        @property
        def ok(self) -> bool:
            """Alias for :attr:`verified`."""
            return self.verified

        @property
        def success(self) -> bool:
            """Alias for :attr:`verified`."""
            return self.verified

        @property
        def resolved(self) -> api.ObjectInfo:
            """The pinned metadata of the terminal object that supplied bytes."""
            return self.info

        @property
        def path(self) -> List[LinkHop]:
            """Alias resolution path (hops from the requested name to the data)."""
            return self.link_path

        @property
        def chain(self) -> List[LinkHop]:
            """Alias for :attr:`link_path`."""
            return self.link_path

        @property
        def source(self) -> Optional["VerificationReport"]:
            """Verification report naming the bucket/object/version actually read."""
            return self.verification

        @property
        def report(self) -> Optional["VerificationReport"]:
            """Alias for :attr:`verification`."""
            return self.verification

        @property
        def verification_result(self) -> Optional["VerificationReport"]:
            """Alias for :attr:`verification`."""
            return self.verification

    @dataclass(frozen=True)
    class ObjectStoreStatus:
        """
        ObjectStoreStatus is the status of a ObjectStore bucket.
        """

        stream_info: api.StreamInfo
        bucket: str

        @property
        def description(self) -> Optional[str]:
            """
            description is the description supplied when creating the bucket.
            """
            return self.stream_info.config.description

        @property
        def ttl(self) -> Optional[float]:
            """
            ttl returns the max age in seconds.
            """
            if self.stream_info.config.max_age is None:
                return None
            return self.stream_info.config.max_age

        @property
        def storage_type(self) -> Optional[api.StorageType]:
            """
            storage indicates the underlying JetStream storage technology used to store data.
            """
            return self.stream_info.config.storage

        @property
        def replicas(self) -> Optional[int]:
            """
            replicas indicates how many storage replicas are kept for the data in the bucket.
            """
            return self.stream_info.config.num_replicas

        @property
        def sealed(self) -> bool:
            """
            sealed indicates the stream is sealed and cannot be modified in any way.
            """
            return self.stream_info.config.sealed

        @property
        def size(self) -> int:
            """
            size is the combined size of all data in the bucket including metadata, in bytes.
            """
            return self.stream_info.state.bytes

    def __init__(
        self,
        name: str,
        stream: str,
        js: "JetStreamContext",
    ) -> None:
        self._name = name
        self._stream = stream
        self._js = js

    async def get_info(
        self,
        name: str,
        show_deleted: Optional[bool] = False,
    ) -> api.ObjectInfo:
        """
        get_info will retrieve the current information for the object.
        """
        obj = name

        meta = OBJ_META_PRE_TEMPLATE.format(
            bucket=self._name,
            obj=base64.urlsafe_b64encode(bytes(obj, "utf-8")).decode(),
        )
        stream = OBJ_STREAM_TEMPLATE.format(bucket=self._name)

        msg = None
        try:
            msg = await self._js.get_last_msg(stream, meta)
        except NotFoundError:
            raise ObjectNotFoundError

        data = None
        if msg.data:
            data = msg.data

        try:
            info = api.ObjectInfo.from_response(json.loads(data))
        except Exception as e:
            raise BadObjectMetaError from e

        if (not show_deleted) and info.deleted:
            raise ObjectNotFoundError

        # TODO: Uncomment below when time is added to RawStreamMsg.
        # info.mtime = m.time

        return info

    async def get(
        self,
        name: str,
        writeinto: Optional[io.BufferedIOBase] = None,
        show_deleted: Optional[bool] = False,
        atomic: Optional[bool] = None,
        commit: Any = None,
        expected_digest: Optional[str] = None,
        **kwargs: Any,
    ) -> ObjectResult:
        """
        get will pull the object from the underlying stream.

        Alias links are resolved to the terminal data object before any chunk
        is read, so the receiver always receives bytes from the object the link
        actually points at. The returned :class:`ObjectResult` carries a
        :class:`VerificationReport` naming that terminal object and its chunk
        generation (``nuid``), plus ``link_path`` describing every hop.

        Commit rules:

        - Default (legacy) behavior streams chunks straight into ``writeinto``
          as they arrive and verifies the digest after the stream completes.
          With no ``writeinto`` the whole object is accumulated in
          ``ObjectResult.data`` as before.
        - Pass ``atomic=True`` (or ``commit="atomic"``) to stage the stream
          internally and only write to ``writeinto`` after digest verification
          succeeds. A failed verification then leaves a non-addressable
          receiver untouched, and bytes already present in the receiver are
          never truncated or cleared.

        ``expected_digest`` declares the digest the caller expects; it is
        checked together with the pinned metadata digest when both exist.
        """
        policy = resolve_commit_policy(commit=commit, atomic=atomic, kwargs=kwargs)
        caller_digest = resolve_expected_digest(expected_digest, kwargs)
        resolve_links = bool(kwargs.get("resolve_links", True))

        return await self._read_object(
            name,
            writeinto=writeinto,
            show_deleted=show_deleted,
            commit=policy,
            expected_digest=caller_digest,
            resolve_links=resolve_links,
        )

    async def read_stream(
        self,
        name: str,
        writeinto: Optional[io.BufferedIOBase] = None,
        show_deleted: Optional[bool] = False,
        *,
        commit: Any = COMMIT_ATOMIC,
        atomic: Optional[bool] = None,
        expected_digest: Optional[str] = None,
        **kwargs: Any,
    ) -> ObjectResult:
        """
        Stream an object (following alias links) with an explicit commit rule.

        This entry point defaults to ``commit="atomic"``: chunks are read
        incrementally and hashed, but the receiver is only written once the
        complete digest verification passes. Use ``commit="direct"`` (or
        ``atomic=False``) for the historical write-as-you-stream behavior.

        The returned :class:`ObjectResult` exposes ``verification`` (a
        :class:`VerificationReport`) with the resolved bucket, object name,
        chunk generation (``nuid``) and digest actually verified, plus
        ``link_path`` describing every alias hop. A link cycle raises
        :class:`ObjectLinkCycleError` whose ``path`` attribute and message
        describe the loop.
        """
        policy = resolve_commit_policy(commit=commit, atomic=atomic, kwargs=kwargs)
        caller_digest = resolve_expected_digest(expected_digest, kwargs)
        resolve_links = bool(kwargs.get("resolve_links", True))

        return await self._read_object(
            name,
            writeinto=writeinto,
            show_deleted=show_deleted,
            commit=policy,
            expected_digest=caller_digest,
            resolve_links=resolve_links,
        )

    #: Descriptive alias for the policy-driven streaming read.
    get_stream = read_stream
    #: Short alias for the same policy-driven streaming read.
    read = read_stream

    async def _resolve_link_chain(
        self,
        name: str,
        show_deleted: Optional[bool] = False,
    ) -> Tuple[api.ObjectInfo, "ObjectStore", List[LinkHop]]:
        """
        Resolve ``name`` through object links to the terminal data object.

        Every metadata snapshot is fetched and pinned at resolution time and
        the terminal ``ObjectInfo`` (including its ``nuid`` chunk generation
        and digest) is returned. The subsequent chunk read never re-resolves,
        so an alias that is retargeted after the read started cannot change the
        reference being verified. Cycles raise :class:`ObjectLinkCycleError`
        with the visited path. A link to a whole bucket (no target name) raises
        :class:`LinkIsABucketError` as before.
        """
        hops: List[LinkHop] = []
        visited: set = set()
        current_store: "ObjectStore" = self
        current_bucket = self._name
        current_name = name

        while True:
            key = (current_bucket, current_name)
            if key in visited:
                path = [f"{hop.bucket}/{hop.name}" for hop in hops]
                path.append(f"{current_bucket}/{current_name}")
                raise ObjectLinkCycleError(path)
            visited.add(key)

            info = await current_store.get_info(current_name, show_deleted)

            if not info.is_link():
                if info.nuid is None or info.nuid == "":
                    raise BadObjectMetaError
                return info, current_store, hops

            link = info.options.link
            if link is None or not link.bucket:
                raise BadObjectMetaError("nats: object link is missing its target bucket")
            if link.name is None or link.name == "":
                raise LinkIsABucketError

            hops.append(
                LinkHop(
                    bucket=current_bucket,
                    name=current_name,
                    target_bucket=link.bucket,
                    target_name=link.name,
                    info=info,
                )
            )

            current_bucket = link.bucket
            current_name = link.name
            current_store = await self._js.object_store(current_bucket)

    async def _read_object(
        self,
        name: str,
        *,
        writeinto: Optional[io.BufferedIOBase],
        show_deleted: Optional[bool],
        commit: str,
        expected_digest: Optional[str],
        resolve_links: bool,
    ) -> ObjectResult:
        if resolve_links:
            info, store, hops = await self._resolve_link_chain(name, show_deleted)
        else:
            info = await self.get_info(name, show_deleted)
            if info.nuid is None or info.nuid == "":
                raise BadObjectMetaError
            store = self
            hops = []

        return await self._stream_pinned(
            name=name,
            info=info,
            store=store,
            hops=hops,
            writeinto=writeinto,
            commit=commit,
            expected_digest=expected_digest,
        )

    async def _stream_pinned(
        self,
        *,
        name: str,
        info: api.ObjectInfo,
        store: "ObjectStore",
        hops: List[LinkHop],
        writeinto: Optional[io.BufferedIOBase],
        commit: str,
        expected_digest: Optional[str],
    ) -> ObjectResult:
        """
        Stream chunks for an already pinned terminal ``info``/``store``.

        Resolution is separated from streaming so a read that started against a
        confirmed reference keeps verifying and committing that exact
        generation even if an upstream alias is retargeted while the read is in
        flight.
        """
        result = self.ObjectResult(info=info, link_path=list(hops), commit=commit)
        caller_digest_raw = decode_digest(expected_digest) if expected_digest is not None else None
        metadata_digest_raw = decode_digest(info.digest) if info.digest else None

        def build_report(actual_digest_bytes: bytes, verified: bool) -> VerificationReport:
            if caller_digest_raw is not None and metadata_digest_raw is not None:
                digest_source = "metadata+caller"
            elif caller_digest_raw is not None:
                digest_source = "caller"
            else:
                digest_source = "metadata"
            expected_display = expected_digest if expected_digest is not None else info.digest
            return VerificationReport(
                verified=verified,
                bucket=store._name,
                name=info.name or name,
                nuid=info.nuid or "",
                size=info.size,
                chunks=info.chunks,
                digest_expected=expected_display,
                digest_actual=format_digest(actual_digest_bytes),
                digest_source=digest_source,
                path=list(hops),
            )

        def verify_digest(actual_digest_bytes: bytes) -> None:
            checks = []
            if metadata_digest_raw is not None:
                checks.append(("metadata", metadata_digest_raw))
            if caller_digest_raw is not None:
                checks.append(("caller", caller_digest_raw))
            for source, expected_raw in checks:
                if not hmac.compare_digest(actual_digest_bytes, expected_raw):
                    raise DigestMismatchError(
                        f"nats: digest mismatch on {store._name}/{info.name} "
                        f"(generation {info.nuid}, {source} expected "
                        f"{format_digest(expected_raw)}): "
                        f"actual {format_digest(actual_digest_bytes)}"
                    )

        # Empty objects have no chunk stream; settle the empty digest directly.
        if info.size == 0:
            empty_digest = sha256(b"").digest()
            verify_digest(empty_digest)
            result.verification = build_report(empty_digest, True)
            return result

        chunk_subj = OBJ_CHUNKS_PRE_TEMPLATE.format(bucket=store._name, obj=info.nuid)
        # Bind to the backing stream by name: a mirrored bucket's stream binds
        # no subjects, so looking the stream up by subject would fail with
        # NotFoundError (see #505).
        sub = await self._js.subscribe(
            subject=chunk_subj,
            stream=store._stream,
            ordered_consumer=True,
        )

        loop = asyncio.get_running_loop()
        write_fn = None
        write_is_async = False
        if writeinto is not None:
            # Match the historical receiver adaptation: text wrappers expose
            # their binary buffer via ``.buffer``; plain sinks expose ``write``.
            buffer = getattr(writeinto, "buffer", None)
            if buffer is not None and hasattr(buffer, "write"):
                write_fn = buffer.write
            else:
                write_fn = writeinto.write
            write_is_async = inspect.iscoroutinefunction(write_fn)

        async def emit(data: bytes) -> None:
            if write_fn is None:
                result.data += data
            elif write_is_async:
                outcome = write_fn(data)
                if inspect.isawaitable(outcome):
                    await outcome
            else:
                await loop.run_in_executor(None, write_fn, data)

        hasher = sha256()
        staged_chunks: List[bytes] = []
        try:
            async for msg in sub._message_iterator:
                data = msg.data
                hasher.update(data)

                if writeinto is None:
                    await emit(data)
                elif commit == COMMIT_ATOMIC:
                    # Stage only: the receiver stays untouched until verified.
                    staged_chunks.append(data)
                else:
                    # Legacy direct rule: visible immediately, verified later.
                    await emit(data)

                # Check if we are done (num_pending counts messages after this one).
                if msg.metadata.num_pending == 0:
                    break
        finally:
            try:
                await sub.unsubscribe()
            except Exception:
                pass

        actual_digest = hasher.digest()
        verify_digest(actual_digest)

        # Commit point for the atomic rule: the complete verified payload is
        # handed to the caller's receiver in original chunk order.
        if writeinto is not None and commit == COMMIT_ATOMIC:
            for chunk in staged_chunks:
                await emit(chunk)

        result.verification = build_report(actual_digest, True)
        return result

    async def put(
        self,
        name: str,
        data: Union[str, bytes, io.BufferedIOBase],
        meta: Optional[api.ObjectMeta] = None,
    ) -> api.ObjectInfo:
        """
        put will place the contents from the reader into this object-store.
        """
        if meta is None:
            meta = api.ObjectMeta(name=name)
        elif len(name) > 0:
            meta.name = name

        if meta.options is None:
            meta.options = api.ObjectMetaOptions(
                max_chunk_size=OBJ_DEFAULT_CHUNK_SIZE,
            )
        elif meta.options.max_chunk_size is None:
            # Link-only metadata carries options.link but no chunk size; the
            # chunk buffer below still needs a concrete size.
            meta.options.max_chunk_size = OBJ_DEFAULT_CHUNK_SIZE

        obj = meta.name
        einfo = None

        # Create the new nuid so chunks go on a new subject if the name is reused.
        newnuid = self._js._nc._nuid.next()

        # Create a random subject prefixed with the object stream name.
        chunk_subj = OBJ_CHUNKS_PRE_TEMPLATE.format(bucket=self._name, obj=newnuid.decode())

        # Grab existing meta info (einfo). Ok to be found or not found, any other error is a problem.
        # Chunks on the old nuid can be cleaned up at the end.
        try:
            einfo = await self.get_info(meta.name)
        except NotFoundError:
            pass

        # Normalize based on type but treat all as readers.
        executor = None
        if isinstance(data, str):
            data = io.BytesIO(data.encode())
        elif isinstance(data, bytes):
            data = io.BytesIO(data)
        elif hasattr(data, "readinto") or isinstance(data, io.BufferedIOBase):
            # Need to delegate to a threaded executor to avoid blocking.
            executor = asyncio.get_running_loop().run_in_executor
        elif hasattr(data, "buffer") or isinstance(data, io.TextIOWrapper):
            data = data.buffer
        else:
            raise TypeError("nats: invalid type for object store")

        info = api.ObjectInfo(
            name=meta.name,
            description=meta.description,
            headers=meta.headers,
            options=meta.options,
            bucket=self._name,
            nuid=newnuid.decode(),
            size=0,
            chunks=0,
            mtime=datetime.now(timezone.utc).isoformat(),
        )
        h = sha256()
        chunk = bytearray(meta.options.max_chunk_size)
        sent = 0
        total = 0

        while True:
            try:
                n = None
                if executor:
                    n = await executor(None, data.readinto, chunk)
                else:
                    n = data.readinto(chunk)

                if n == 0:
                    break
                payload = chunk[:n]
                h.update(payload)
                await self._js.publish(chunk_subj, payload)
                sent += 1
                total += n
            except Exception as err:
                await self._js.purge_stream(self._stream, subject=chunk_subj)
                raise err

        sha = h.digest()
        info.size = total
        info.chunks = sent
        info.digest = OBJ_DIGEST_TEMPLATE.format(digest=base64.urlsafe_b64encode(sha).decode())

        # Prepare the meta message.
        meta_subj = OBJ_META_PRE_TEMPLATE.format(
            bucket=self._name,
            obj=base64.urlsafe_b64encode(bytes(obj, "utf-8")).decode(),
        )
        # Publish the meta message.
        try:
            await self._js.publish(
                meta_subj,
                json.dumps(info.as_dict()).encode(),
                headers={api.Header.ROLLUP: MSG_ROLLUP_SUBJECT},
            )
        except Exception as err:
            await self._js.purge_stream(self._stream, subject=chunk_subj)
            raise err

        # NOTE: This time is not actually the correct time.
        info.mtime = datetime.now(timezone.utc).isoformat()

        # Delete any original chunks.
        if einfo is not None and not einfo.deleted:
            chunk_subj = OBJ_CHUNKS_PRE_TEMPLATE.format(bucket=self._name, obj=einfo.nuid)
            await self._js.purge_stream(self._stream, subject=chunk_subj)

        return info

    async def status(self) -> ObjectStoreStatus:
        """
        status retrieves runtime status about a bucket.
        """
        info = await self._js.stream_info(self._stream)
        status = self.ObjectStoreStatus(stream_info=info, bucket=self._name)
        return status

    async def seal(self):
        """
        seal will seal the object store, no further modifications will be allowed.
        """
        info = await self._js.stream_info(self._stream)
        config = info.config
        config.sealed = True
        await self._js.update_stream(config)

    async def update_meta(
        self,
        name: str,
        meta: api.ObjectMeta,
    ):
        """
        update_meta will place the contents from the reader into this object-store.
        """
        info = None
        try:
            info = await self.get_info(name)
        except ObjectNotFoundError:
            raise ObjectDeletedError

        # Can change it only if it has been deleted.
        if name != meta.name:
            einfo = await self.get_info(name, show_deleted=True)
            if not einfo.deleted:
                raise ObjectAlreadyExists

        info.name = meta.name
        info.description = meta.description
        info.headers = meta.headers

        # Prepare the meta message.
        meta_subj = OBJ_META_PRE_TEMPLATE.format(
            bucket=self._name,
            obj=base64.urlsafe_b64encode(bytes(name, "utf-8")).decode(),
        )
        # Publish the meta message.
        try:
            await self._js.publish(
                meta_subj,
                json.dumps(info.as_dict()).encode(),
                headers={api.Header.ROLLUP: MSG_ROLLUP_SUBJECT},
            )
        except Exception as err:
            raise err

        # If the name changed, then need to store the meta under the new name.
        if name != meta.name:
            # TODO: purge the stream
            await self._js.purge_stream(self._stream, subject=meta_subj)

    class ObjectWatcher:
        STOP_ITER = StopIterSentinel()

        def __init__(self, js):
            self._js = js
            self._updates: asyncio.Queue[Union[api.ObjectInfo, None, StopIterSentinel]] = asyncio.Queue(maxsize=256)
            self._sub = None
            self._pending: Optional[int] = None

            # init done means that the nil marker has been sent,
            # once this is sent it won't be sent anymore.
            self._init_done = False

        async def stop(self):
            """
            stop will stop this watcher.
            """
            await self._sub.unsubscribe()

        async def updates(self, timeout=5.0):
            """
            updates fetches the next update from a watcher.
            """
            try:
                return await asyncio.wait_for(self._updates.get(), timeout)
            except asyncio.TimeoutError:
                raise nats.errors.TimeoutError

        def __aiter__(self):
            return self

        async def __anext__(self):
            while True:
                entry = await self._updates.get()

                if isinstance(entry, StopIterSentinel):
                    raise StopAsyncIteration
                return entry

    async def watch(
        self,
        ignore_deletes=False,
        include_history=False,
        meta_only=False,
        updates_only=False,
    ) -> ObjectWatcher:
        """
        watch for changes in the underlying store and receive meta information updates.

        :param ignore_deletes: Whether to ignore deleted objects in the updates
        :param include_history: Whether to include historical values
        :param meta_only: Whether to only receive metadata
        :param updates_only: Whether to only receive updates after the current state
        :return: An ObjectWatcher instance
        """
        all_meta = OBJ_ALL_META_PRE_TEMPLATE.format(
            bucket=self._name,
        )
        watcher = ObjectStore.ObjectWatcher(self)

        async def watch_updates(msg):
            meta = msg.metadata
            info = api.ObjectInfo.from_response(json.loads(msg.data))

            if (not ignore_deletes) or (not info.deleted):
                await watcher._updates.put(info)

            # When there are no more updates send an empty marker
            # to signal that it is done, this will unblock iterators
            # Only send None marker when not in updates_only mode
            if (not watcher._init_done) and meta.num_pending == 0 and not updates_only:
                watcher._init_done = True
                await watcher._updates.put(None)

        try:
            await self._js.get_last_msg(self._stream, all_meta)
        except NotFoundError:
            watcher._init_done = True
            if not updates_only:
                await watcher._updates.put(None)

        deliver_policy = None
        if updates_only:
            deliver_policy = api.DeliverPolicy.NEW
        elif not include_history:
            deliver_policy = api.DeliverPolicy.LAST_PER_SUBJECT

        watcher._sub = await self._js.subscribe(
            all_meta,
            stream=self._stream,
            cb=watch_updates,
            ordered_consumer=True,
            deliver_policy=deliver_policy,
        )
        await asyncio.sleep(0)

        return watcher

    async def delete(self, name: str) -> ObjectResult:
        """
        delete will delete the object.
        """
        obj = name

        # Grab meta info.
        info = await self.get_info(obj)

        if info.nuid is None or info.nuid == "":
            raise BadObjectMetaError

        # Purge chunks for the object.
        chunk_subj = OBJ_CHUNKS_PRE_TEMPLATE.format(bucket=self._name, obj=info.nuid)

        # Reset meta values.
        info.deleted = True
        info.size = 0
        info.chunks = 0
        info.digest = ""
        info.mtime = ""

        # Prepare the meta message.
        meta_subj = OBJ_META_PRE_TEMPLATE.format(
            bucket=self._name,
            obj=base64.urlsafe_b64encode(bytes(obj, "utf-8")).decode(),
        )
        # Publish the meta message.
        try:
            await self._js.publish(
                meta_subj,
                json.dumps(info.as_dict()).encode(),
                headers={api.Header.ROLLUP: MSG_ROLLUP_SUBJECT},
            )
        finally:
            await self._js.purge_stream(self._stream, subject=chunk_subj)

    async def list(
        self,
        ignore_deletes=False,
    ) -> List[api.ObjectInfo]:
        """
        list will list all the objects in this store.
        """
        watcher = await self.watch(ignore_deletes=ignore_deletes)
        entries = []

        async for entry in watcher:
            # None entry is used to signal that there is no more info.
            if not entry:
                break
            entries.append(entry)

        await watcher.stop()

        if not entries:
            raise NotFoundError

        return entries
