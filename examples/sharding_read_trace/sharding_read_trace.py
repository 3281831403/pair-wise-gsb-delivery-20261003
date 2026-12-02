# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "zarr @ git+https://github.com/zarr-developers/zarr-python.git@main",
#   "numpy",
# ]
# ///

"""
Trace object reads made by the public Zarr array read path.

The array has two shards. Each shard contains four inner chunks. Only the first
inner chunk of the first shard is written; every other coordinate is the fill
value. Reads are issued through ``Array.__getitem__`` while a recording wrapper
around ``MemoryStore`` logs each object key, byte request, and returned bytes.

The same experiment is run with the shard index at the start and at the end of
the shard object. No write strategy, codec, or array tuning is changed for the
trace: the data is written once through the ordinary API before the recording
wrapper is installed.

Run against this checkout with:

    python examples/sharding_read_trace/sharding_read_trace.py
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

import zarr
from zarr.abc.store import (
    OffsetByteRequest,
    RangeByteRequest,
    Store,
    SuffixByteRequest,
)
from zarr.core.buffer import default_buffer_prototype
from zarr.storage import MemoryStore, WrapperStore

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Sequence
    from typing import Self

    import numpy.typing as npt

    from zarr.abc.store import ByteRequest
    from zarr.core.buffer import Buffer, BufferPrototype

FILL_VALUE = 0
SHAPE = (2, 8)
CHUNKS = (1, 2)
SHARDS = (2, 4)

Selection = tuple[slice, ...]


@dataclass(frozen=True, slots=True)
class Access:
    """One physical read that reached the wrapped store."""

    method: str
    key: str
    request: ByteRequest | None
    data: bytes | None

    @property
    def nbytes(self) -> int | None:
        return None if self.data is None else len(self.data)


class RecordingStore(WrapperStore[Store]):
    """Record every ``get`` / ``get_sync`` and preserve range coalescing."""

    def __init__(
        self,
        store: Store,
        *,
        events: list[Access] | None = None,
        sizes: dict[str, int] | None = None,
    ) -> None:
        super().__init__(store)
        self.events = [] if events is None else events
        self.sizes = {} if sizes is None else sizes

    def _with_store(self, store: Store) -> Self:
        # `open_array(mode="r")` may rebuild the wrapper as read-only. Keep the
        # same event list so the caller still observes the reads.
        return type(self)(store, events=self.events, sizes=self.sizes)

    def _record(
        self,
        method: str,
        key: str,
        byte_range: ByteRequest | None,
        value: Buffer | None,
    ) -> None:
        data = None if value is None else value.to_bytes()
        self.events.append(Access(method, key, byte_range, data))

    async def get(
        self,
        key: str,
        prototype: BufferPrototype,
        byte_range: ByteRequest | None = None,
    ) -> Buffer | None:
        value = await self._store.get(key, prototype, byte_range)
        self._record("get", key, byte_range, value)
        return value

    def get_sync(
        self,
        key: str,
        *,
        prototype: BufferPrototype | None = None,
        byte_range: ByteRequest | None = None,
    ) -> Buffer | None:
        value = self._store.get_sync(key, prototype=prototype, byte_range=byte_range)
        self._record("get_sync", key, byte_range, value)
        return value

    async def get_ranges(
        self,
        key: str,
        byte_ranges: Sequence[ByteRequest | None],
        *,
        prototype: BufferPrototype,
        max_concurrency: int | None = None,
        max_gap_bytes: int | None = None,
        max_coalesced_bytes: int | None = None,
    ) -> AsyncIterator[Sequence[tuple[int, Buffer | None]]]:
        # Use the Store implementation rather than forwarding to the wrapped
        # store's get_ranges, so the actual coalesced `get` calls pass through
        # this wrapper and are recorded. MemoryStore uses this same path.
        kwargs: dict[str, int] = {}
        if max_concurrency is not None:
            kwargs["max_concurrency"] = max_concurrency
        if max_gap_bytes is not None:
            kwargs["max_gap_bytes"] = max_gap_bytes
        if max_coalesced_bytes is not None:
            kwargs["max_coalesced_bytes"] = max_coalesced_bytes
        async for group in Store.get_ranges(
            self, key, byte_ranges, prototype=prototype, **kwargs
        ):
            yield group


@dataclass(frozen=True, slots=True)
class CaseTrace:
    label: str
    selection: Selection
    result: npt.NDArray[np.int32]
    accesses: tuple[Access, ...]


@dataclass(frozen=True, slots=True)
class LocationTrace:
    location: str
    shard_key: str
    shard_nbytes: int
    index_nbytes: int
    index_range: tuple[int, int]
    payload_range: tuple[int, int]
    cases: dict[str, CaseTrace]


def _request_label(request: ByteRequest | None) -> str:
    if request is None:
        return "whole object"
    if isinstance(request, RangeByteRequest):
        return f"range[{request.start},{request.end})"
    if isinstance(request, OffsetByteRequest):
        return f"offset[{request.offset},...)"
    if isinstance(request, SuffixByteRequest):
        return f"suffix(-{request.suffix})"
    return repr(request)


def _actual_interval(
    access: Access, total_nbytes: int | None
) -> tuple[int, int] | None:
    """Resolve a request to the interval actually present in the returned bytes."""
    if access.nbytes is None or total_nbytes is None:
        return None
    request = access.request
    if request is None:
        return (0, total_nbytes)
    if isinstance(request, RangeByteRequest):
        return (request.start, request.start + access.nbytes)
    if isinstance(request, OffsetByteRequest):
        return (request.offset, request.offset + access.nbytes)
    if isinstance(request, SuffixByteRequest):
        return (total_nbytes - request.suffix, total_nbytes)
    return None


def _is_index_request(request: ByteRequest | None, index_range: tuple[int, int]) -> bool:
    if isinstance(request, RangeByteRequest):
        return (request.start, request.end) == index_range
    if isinstance(request, SuffixByteRequest):
        return request.suffix == index_range[1] - index_range[0]
    return False


def _classify(
    access: Access,
    *,
    total_nbytes: int | None,
    index_range: tuple[int, int],
) -> str:
    interval = _actual_interval(access, total_nbytes)
    if access.data is None:
        if access.request is None:
            return "whole-shard probe (missing key)"
        if _is_index_request(access.request, index_range):
            return "shard-index probe (missing key)"
        return "inner-chunk probe (missing key)"
    if access.request is None:
        return "whole shard (index + payload)"
    if interval == index_range:
        return "shard index"
    return "inner-chunk payload"


def _format_selection(selection: Selection) -> str:
    parts = [":" if dim == slice(None) else f"{dim.start}:{dim.stop}" for dim in selection]
    return ", ".join(parts)


def _format_result(result: npt.NDArray[np.int32]) -> str:
    return np.array2string(result, separator=", ").replace("\n", "")


def _read_case(
    reader: zarr.Array,
    recorder: RecordingStore,
    selection: Selection,
) -> tuple[npt.NDArray[np.int32], tuple[Access, ...]]:
    recorder.events.clear()
    result = np.asarray(reader[selection], dtype="int32")
    return result, tuple(recorder.events)


def _print_case(
    case: CaseTrace,
    *,
    shard_key: str,
    shard_nbytes: int,
    index_range: tuple[int, int],
) -> None:
    print(
        f"\n  {case.label}: a[{_format_selection(case.selection)}] -> "
        f"{_format_result(case.result)}  "
        f"(elements={case.result.size}, physical_reads={len(case.accesses)})"
    )
    for ordinal, access in enumerate(case.accesses, start=1):
        total = shard_nbytes if access.key == shard_key else None
        interval = _actual_interval(access, total)
        actual = "missing" if access.data is None else (
            "unknown" if interval is None else f"[{interval[0]},{interval[1]})"
        )
        nbytes = "-" if access.nbytes is None else str(access.nbytes)
        kind = _classify(access, total_nbytes=total, index_range=index_range)
        print(
            f"    {ordinal:02d}. {access.method:<8} key={access.key!r:<8} "
            f"request={_request_label(access.request):<18} "
            f"actual={actual:<9} bytes={nbytes:<3} kind={kind}"
        )
        if access.data is not None:
            print(f"        value_bytes={access.data.hex()}")


def _print_comparison(trace: LocationTrace) -> None:
    empty_inner = trace.cases["empty_inner"]
    absent_chunk = trace.cases["absent_shard_chunk"]
    absent_shard = trace.cases["absent_shard"]

    print(f"\n  equal-result comparison for index_location={trace.location!r}:")
    print(
        f"    a[{_format_selection(empty_inner.selection)}] -> "
        f"{_format_result(empty_inner.result)}: "
        f"{len(empty_inner.accesses)} read, index hit, no payload request"
    )
    print(
        f"    a[{_format_selection(absent_chunk.selection)}] -> "
        f"{_format_result(absent_chunk.result)}: "
        f"{len(absent_chunk.accesses)} read, index probe returned no object"
    )
    print(
        f"    a[{_format_selection(absent_shard.selection)}] -> "
        f"{_format_result(absent_shard.result)}: "
        f"{len(absent_shard.accesses)} whole-object probe returned no object"
    )
    equal_items = np.array_equal(empty_inner.result, absent_chunk.result)
    print(f"    equal item-by-item ({empty_inner.result.size} values): {equal_items}")
    assert equal_items


def _run_location(location: str) -> LocationTrace:
    store = MemoryStore()
    writer = zarr.create_array(
        store=store,
        shape=SHAPE,
        chunks=CHUNKS,
        shards={"shape": SHARDS, "index_location": location},
        dtype="int32",
        fill_value=FILL_VALUE,
    )
    # This is the only data write, through the public synchronous API. The
    # remaining coordinates stay at fill=0.
    writer[0:1, 0:2] = np.array([[7, 8]], dtype="int32")

    shard_key = writer.metadata.encode_chunk_key((0, 0))
    shard_buffer = store.get_sync(shard_key, prototype=default_buffer_prototype())
    assert shard_buffer is not None
    shard_nbytes = len(shard_buffer.to_bytes())

    recorder = RecordingStore(store, sizes={shard_key: shard_nbytes})
    reader = zarr.open_array(store=recorder, mode="r")

    sharding = reader.metadata.sharding_codec
    assert sharding is not None
    chunks_per_shard = tuple(
        shard // chunk for shard, chunk in zip(SHARDS, CHUNKS, strict=True)
    )
    index_nbytes = sharding._shard_index_size(chunks_per_shard)
    if location == "start":
        index_range = (0, index_nbytes)
        payload_range = (index_nbytes, shard_nbytes)
    else:
        index_range = (shard_nbytes - index_nbytes, shard_nbytes)
        payload_range = (0, shard_nbytes - index_nbytes)

    print(f"\n{'=' * 78}")
    print(f"index_location={location!r}")
    print(f"  array shape={SHAPE} chunks={CHUNKS} shards={SHARDS} fill={FILL_VALUE}")
    print(f"  codecs={reader.metadata.codecs!r}")
    print(
        f"  stored os_key={shard_key!r}: {shard_nbytes} B total, "
        f"{index_nbytes} B index, {shard_nbytes - index_nbytes} B encoded payload"
    )
    print(f"  index bytes={index_range}, payload bytes={payload_range}")

    definitions = (
        (
            "existing_inner",
            "existing inner chunk",
            (slice(0, 1), slice(0, 2)),
            np.array([[7, 8]], dtype="int32"),
        ),
        (
            "empty_inner",
            "empty inner chunk in a materialized shard",
            (slice(0, 1), slice(2, 4)),
            np.array([[0, 0]], dtype="int32"),
        ),
        (
            "absent_shard",
            "whole unwritten shard",
            (slice(None), slice(4, 8)),
            np.zeros((2, 4), dtype="int32"),
        ),
        (
            "absent_shard_chunk",
            "single inner chunk in an unwritten shard",
            (slice(0, 1), slice(4, 6)),
            np.array([[0, 0]], dtype="int32"),
        ),
        (
            "cross_boundary",
            "crosses inner-chunk and shard boundaries",
            (slice(0, 1), slice(1, 6)),
            np.array([[8, 0, 0, 0, 0]], dtype="int32"),
        ),
    )

    cases: dict[str, CaseTrace] = {}
    for name, label, selection, expected in definitions:
        result, accesses = _read_case(reader, recorder, selection)
        assert np.array_equal(result, expected), (location, name, result)
        case = CaseTrace(label, selection, result, accesses)
        cases[name] = case
        _print_case(
            case,
            shard_key=shard_key,
            shard_nbytes=shard_nbytes,
            index_range=index_range,
        )

    trace = LocationTrace(
        location,
        shard_key,
        shard_nbytes,
        index_nbytes,
        index_range,
        payload_range,
        cases,
    )
    _print_comparison(trace)
    return trace


def main() -> None:
    traces = {location: _run_location(location) for location in ("start", "end")}

    print(f"\n{'=' * 78}")
    print("Summary")
    for location, trace in traces.items():
        for name, case in trace.cases.items():
            print(
                f"  {location:<5} {name:<18} "
                f"elements={case.result.size:<2} "
                f"physical_reads={len(case.accesses)}"
            )

    print(
        "\nThe return value alone cannot identify how many object reads occurred: "
        "equal arrays came from an index-only lookup, a missing-key probe, and a "
        "payload fetch; one physical read can also be a coalesced range serving "
        "several requested inner chunks."
    )


if __name__ == "__main__":
    main()
