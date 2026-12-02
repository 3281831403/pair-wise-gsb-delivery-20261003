from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
from numpy.testing import assert_array_equal

import zarr
import zarr.api.asynchronous
from zarr.core.rechunking import RechunkResult, rechunk
from zarr.errors import ContainsArrayError, ContainsGroupError
from zarr.storage import MemoryStore, WrapperStore

if TYPE_CHECKING:
    from zarr.abc.buffer import Buffer
    from zarr.core.buffer import BufferPrototype


class RecordingStore(WrapperStore):
    """Memory store that records every get/set key it serves."""

    def __init__(self, store: MemoryStore) -> None:
        super().__init__(store)
        self.get_keys: list[str] = []

    async def get(
        self, key: str, prototype: BufferPrototype, byte_range: Any = None
    ) -> Buffer | None:
        self.get_keys.append(key)
        return await self._store.get(key, prototype, byte_range)

    async def set(self, key: str, value: Buffer, byte_range: Any = None) -> None:
        await self._store.set(key, value, byte_range)


class TailChunkFailureStore(WrapperStore):
    """Store that raises when a specific chunk key is first written."""

    def __init__(self, store: MemoryStore, fail_key: str) -> None:
        super().__init__(store)
        self.fail_key = fail_key

    async def set(self, key: str, value: Buffer, byte_range: Any = None) -> None:
        if key == self.fail_key:
            raise RuntimeError(f"injected failure while writing {key}")
        await self._store.set(key, value, byte_range)


async def _list_keys(store: MemoryStore) -> list[str]:
    return sorted([key async for key in store.list_prefix("")])


async def test_rechunk_1d_preserves_values_and_elides_fill_chunks() -> None:
    # Length 5, source chunks of 3, target chunks of 2.
    source_store = MemoryStore()
    source = await zarr.api.asynchronous.create_array(
        store=source_store,
        shape=(5,),
        chunks=(3,),
        dtype="int64",
        fill_value=-1,
        attributes={"meta": "kept"},
    )
    await source.setitem(slice(0, 2), np.array([7, 8]))

    assert await _list_keys(source_store) == ["c/0", "zarr.json"]

    target_store = MemoryStore()
    result = await rechunk(source, target_store, chunk_shape=(2,))

    assert isinstance(result, RechunkResult)
    target = result.target
    # Logical values round-trip through the public read entry point.
    assert_array_equal(await target.getitem(...), np.array([7, 8, -1, -1, -1]))
    # Dtype, fill value and chunk layout.
    assert target.dtype == np.dtype("int64")
    assert target.metadata.fill_value == -1
    assert target.chunks == (2,)
    assert dict(target.attrs) == {"meta": "kept"}
    # Only the single non-fill target chunk exists physically.
    assert result.chunks_written == 1
    assert result.chunk_keys_written == ("c/0",)
    assert await _list_keys(target_store) == ["c/0", "zarr.json"]


async def test_rechunk_1d_logical_regions_across_source_boundaries() -> None:
    source_store = MemoryStore()
    source = await zarr.api.asynchronous.create_array(
        store=source_store, shape=(5,), chunks=(3,), dtype="int64", fill_value=-1
    )
    await source.setitem(slice(0, 2), np.array([7, 8]))

    recording_source = RecordingStore(source_store)
    target_store = MemoryStore()
    reopened_source = await zarr.api.asynchronous.AsyncArray.open(recording_source)
    result = await rechunk(
        reopened_source,
        target_store,
        chunk_shape=(2,),
    )

    # Three target chunks: [0:2], [2:4], [4:5] (partial tail).
    target_regions = list(result.target._iter_chunk_regions())
    assert [(sl.start, sl.stop) for (sl,) in target_regions] == [
        (0, 2),
        (2, 4),
        (4, 5),
    ]
    # The middle target chunk spans the source boundary between c/0 and c/1,
    # and the tail chunk is a single-element edge chunk.
    chunk_gets = [key for key in recording_source.get_keys if key.startswith("c/")]
    # The read path probes every source chunk the target regions touch,
    # including missing ones: c/0 holds the explicit data, c/1 is absent and
    # reconstructed from the fill value rather than copied as stored bytes.
    assert sorted(set(chunk_gets)) == ["c/0", "c/1"]
    # The source still only physically contains the one explicitly written chunk.
    assert await _list_keys(source_store) == ["c/0", "zarr.json"]
    assert result.chunk_keys_written == ("c/0",)


async def test_rechunk_2d_tail_axis_and_pure_fill_region() -> None:
    # Shape (4, 5): source chunks (2, 3) leave a non-uniform tail on the last
    # axis; target chunks (2, 2) cover two source chunks at once.
    source_store = MemoryStore()
    source = await zarr.api.asynchronous.create_array(
        store=source_store,
        shape=(4, 5),
        chunks=(2, 3),
        dtype="int32",
        fill_value=-9,
        attributes={"unit": "pixel"},
        dimension_names=("row", "col"),
    )
    written = np.array([[0, 1], [2, 3]], dtype="int32")
    await source.setitem((slice(0, 2), slice(0, 2)), written)

    assert await _list_keys(source_store) == ["c/0/0", "zarr.json"]

    target_store = MemoryStore()
    result = await rechunk(source, target_store, chunk_shape=(2, 2))
    target = result.target

    expected = np.full((4, 5), -9, dtype="int32")
    expected[:2, :2] = written
    assert_array_equal(await target.getitem(...), expected)
    assert target.chunks == (2, 2)
    assert target.metadata.fill_value == -9
    assert target.metadata.dimension_names == ("row", "col")
    assert dict(target.attrs) == {"unit": "pixel"}
    # Only the target chunk holding the explicit data is stored; the region
    # spanning two source chunks and the pure-fill region stay missing.
    assert result.chunk_keys_written == ("c/0/0",)
    assert await _list_keys(target_store) == ["c/0/0", "zarr.json"]


async def test_rechunk_2d_stored_keys_match_non_fill_target_chunks() -> None:
    source_store = MemoryStore()
    source = await zarr.api.asynchronous.create_array(
        store=source_store, shape=(4, 4), chunks=(2, 2), dtype="int16", fill_value=0
    )
    # Explicitly write a region that crosses into a second target chunk.
    await source.setitem((slice(0, 2), slice(0, 3)), np.ones((2, 3), dtype="int16"))

    target_store = MemoryStore()
    result = await rechunk(source, target_store, chunk_shape=(2, 2))

    assert result.chunks_written == 2
    assert result.chunk_keys_written == ("c/0/0", "c/0/1")
    assert_array_equal(
        await result.target.getitem(...), await source.getitem(...)
    )


async def test_rechunk_streams_one_target_chunk_at_a_time() -> None:
    source_store = MemoryStore()
    source = await zarr.api.asynchronous.create_array(
        store=source_store, shape=(8, 8), chunks=(2, 2), dtype="int32", fill_value=0
    )
    await source.setitem(..., np.arange(64, dtype="int32").reshape(8, 8))

    recording_source = RecordingStore(source_store)
    reopened = await zarr.api.asynchronous.AsyncArray.open(recording_source)
    result = await rechunk(reopened, MemoryStore(), chunk_shape=(4, 4))

    # Every target chunk region is one (4, 4) window; the full (8, 8) array is
    # never requested in a single read.
    region_shapes = [
        tuple(sl.stop - sl.start for sl in region)
        for region in result.target._iter_chunk_regions()
    ]
    assert region_shapes == [(4, 4)] * 4
    assert result.chunks_written == 4
    assert_array_equal(
        await result.target.getitem(...), np.arange(64, dtype="int32").reshape(8, 8)
    )


async def test_rechunk_target_write_failure_leaves_source_intact() -> None:
    source_store = MemoryStore()
    source = await zarr.api.asynchronous.create_array(
        store=source_store, shape=(5,), chunks=(3,), dtype="int64", fill_value=-1
    )
    # Explicit values at both ends force both the head (c/0) and the partial
    # tail target chunk (c/2, index 4) to be materialized.
    await source.setitem(slice(0, 2), np.array([7, 8]))
    await source.setitem(4, 11)
    source_keys_before = await _list_keys(source_store)

    # Fail while writing the tail target chunk (c/2 covers index 4 only).
    failing_store = TailChunkFailureStore(MemoryStore(), fail_key="c/2")
    with pytest.raises(RuntimeError, match="injected failure"):
        await rechunk(source, failing_store, chunk_shape=(2,))

    # The source array is still fully usable and physically unchanged.
    assert_array_equal(
        await source.getitem(...), np.array([7, 8, -1, -1, 11])
    )
    assert await _list_keys(source_store) == source_keys_before

    # The target's visible state shows the metadata plus only the chunks
    # persisted before the failure; the all-fill middle chunk was elided and
    # the failed tail chunk is absent.
    visible = sorted([key async for key in failing_store._store.list_prefix("")])
    assert visible == ["c/0", "zarr.json"]


async def test_rechunk_does_not_overwrite_existing_target_array() -> None:
    source_store = MemoryStore()
    source = await zarr.api.asynchronous.create_array(
        store=source_store, shape=(4,), chunks=(2,), dtype="int64", fill_value=-1
    )
    await source.setitem(slice(2), np.array([5, 6]))

    target_store = MemoryStore()
    existing = await zarr.api.asynchronous.create_array(
        store=target_store, shape=(4,), chunks=(4,), dtype="int64", fill_value=0
    )
    await existing.setitem(..., np.array([9, 9, 9, 9]))
    keys_before = await _list_keys(target_store)

    with pytest.raises(ContainsArrayError):
        await rechunk(source, target_store, chunk_shape=(1,))

    # No chunk key of the old node was replaced or added.
    assert await _list_keys(target_store) == keys_before
    reopened = await zarr.api.asynchronous.open_array(store=target_store)
    assert reopened.chunks == (4,)
    assert_array_equal(await reopened.getitem(...), np.array([9, 9, 9, 9]))


async def test_rechunk_rejects_existing_target_group() -> None:
    source_store = MemoryStore()
    source = await zarr.api.asynchronous.create_array(
        store=source_store, shape=(2,), chunks=(1,), dtype="int64", fill_value=0
    )
    target_store = MemoryStore()
    await zarr.api.asynchronous.create_group(store=target_store)

    with pytest.raises(ContainsGroupError):
        await rechunk(source, target_store, chunk_shape=(1,))


async def test_rechunk_preserves_v2_metadata() -> None:
    source_store = MemoryStore()
    source = await zarr.api.asynchronous.create_array(
        store=source_store,
        shape=(6,),
        chunks=(3,),
        dtype="int32",
        fill_value=-2,
        zarr_format=2,
        attributes={"v2": True},
    )
    await source.setitem(slice(4), np.arange(4, dtype="int32"))

    target_store = MemoryStore()
    result = await rechunk(source, target_store, chunk_shape=(2,))
    target = result.target

    assert target.metadata.zarr_format == 2
    assert target.chunks == (2,)
    assert target.metadata.fill_value == -2
    assert dict(target.attrs) == {"v2": True}
    assert_array_equal(await target.getitem(...), await source.getitem(...))


def test_rechunk_public_sync_entry_point() -> None:
    source_store = MemoryStore()
    source = zarr.create_array(
        store=source_store, shape=(5,), chunks=(3,), dtype="int64", fill_value=-1
    )
    source[:2] = np.array([7, 8])

    target_store = MemoryStore()
    result = zarr.rechunk(source, target_store, chunk_shape=(2,))

    assert isinstance(result, RechunkResult)
    assert isinstance(result.target, zarr.Array)
    assert_array_equal(result.target[:], np.array([7, 8, -1, -1, -1]))
    assert result.chunk_keys_written == ("c/0",)
