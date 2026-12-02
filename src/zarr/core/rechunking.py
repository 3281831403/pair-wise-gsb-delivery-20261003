# Streaming copy of an array into a new array with a different chunk layout.
#
# The entry point, :func:`rechunk`, reproduces the logical values, dtype,
# fill value and array metadata of a source array in a freshly created target
# array whose chunk shape may differ. Only the chunks touched by the current
# target chunk are held in memory at any time, so the memory footprint is
# bounded by the chunk shapes rather than the array shape.

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from zarr.core.array import AsyncArray, init_array
from zarr.core.chunk_key_encodings import (
    DefaultChunkKeyEncoding,
    V2ChunkKeyEncoding,
)
from zarr.core.common import parse_shapelike
from zarr.storage._common import make_store_path

if TYPE_CHECKING:
    from zarr.core.array_spec import ArrayConfigLike
    from zarr.core.common import ChunksLike, ZarrFormat
    from zarr.storage import StoreLike

__all__ = ["RechunkResult", "rechunk"]


@dataclass(frozen=True)
class RechunkResult:
    """
    Summary of a :func:`rechunk` call.

    Attributes
    ----------
    source : AsyncArray
        The source array. It is never modified by the copy.
    target : AsyncArray
        The newly created target array.
    chunks_written : int
        Number of target chunks whose encoded bytes were actually persisted to
        the target store. Chunks that normalize to the fill value are elided
        and are not counted here.
    chunk_keys_written : tuple[str, ...]
        Storage keys (relative to the target array's path) of the chunks
        actually persisted, in target chunk-grid iteration order.
    """

    source: AsyncArray[Any]
    target: AsyncArray[Any]
    chunks_written: int
    chunk_keys_written: tuple[str, ...]


async def _init_target_like_source(
    source: AsyncArray[Any],
    *,
    store: StoreLike,
    path: str,
    chunk_shape: ChunksLike,
    zarr_format: ZarrFormat,
    config: ArrayConfigLike | None,
) -> AsyncArray[Any]:
    """Create the target array, reusing every transferable source metadata field."""
    source_meta = source.metadata
    shape = parse_shapelike(source_meta.shape)

    common_kwargs: dict[str, Any] = {
        "store_path": await make_store_path(store, path=path),
        "shape": shape,
        "dtype": source.dtype,
        "fill_value": source_meta.fill_value,
        "attributes": dict(source_meta.attributes),
        "overwrite": False,
        "config": source.with_config(config).config if config is not None else source.config,
    }

    if zarr_format == 3:
        return await init_array(
            **common_kwargs,
            chunks=chunk_shape,
            zarr_format=3,
            chunk_key_encoding=source_meta.chunk_key_encoding,
            filters=source.filters,
            serializer=source.serializer,
            compressors=source.compressors,
            dimension_names=source_meta.dimension_names,
        )
    return await init_array(
        **common_kwargs,
        chunks=chunk_shape,
        zarr_format=2,
        chunk_key_encoding={
            "name": "v2",
            "configuration": {"separator": source_meta.dimension_separator},
        },
        order=source_meta.order,
        filters=source_meta.filters,
        compressors=source_meta.compressor,
    )


async def rechunk(
    source: AsyncArray[Any],
    store: StoreLike,
    *,
    chunk_shape: ChunksLike,
    path: str = "",
    config: ArrayConfigLike | None = None,
) -> RechunkResult:
    """
    Copy an array into a new array with a different chunk shape.

    The logical values, dtype, fill value and the array metadata (attributes,
    codecs, chunk key encoding, dimension names and, for Zarr V2, filters,
    compressor and memory order) are preserved on the target. Only the chunk
    layout changes.

    The copy streams one target chunk at a time: each target chunk region is
    read from the source through the normal (fill-aware) read path and then
    written through the target's write path, so chunks that are uniformly
    equal to the fill value are never materialized in the target store. At no
    point is the whole array held in memory.

    The target location is checked for an existing node before any data is
    written. If an array or group already exists there, the corresponding
    :class:`~zarr.errors.ContainsArrayError` or
    :class:`~zarr.errors.ContainsGroupError` is raised and neither the target
    node nor the source array is modified.

    Parameters
    ----------
    source : AsyncArray
        The array to copy. This array is never modified.
    store : StoreLike
        The store in which the target array will be created.
    chunk_shape : ChunksLike
        The chunk shape of the target array.
    path : str, default ""
        The path within ``store`` at which the target array is created.
    config : ArrayConfigLike or None, default None
        Optional runtime configuration for the target array. When ``None``,
        the source array's configuration is reused.

    Returns
    -------
    RechunkResult
        A summary containing the source and target arrays and the keys of the
        chunks that were actually written. If a write or encode failure
        interrupts the copy, inspect the target store to distinguish chunks
        persisted before the failure from chunks that remain missing; the
        source array stays readable and untouched.

    Raises
    ------
    ContainsArrayError
        If an array already exists at the target location.
    ContainsGroupError
        If a group already exists at the target location.
    """
    zarr_format: ZarrFormat = source.metadata.zarr_format
    target = await _init_target_like_source(
        source,
        store=store,
        path=path,
        chunk_shape=chunk_shape,
        zarr_format=zarr_format,
        config=config,
    )

    written_keys: list[str] = []
    target_grid = target._chunk_grid
    if zarr_format == 2:
        target_key_encoding = V2ChunkKeyEncoding(
            separator=target.metadata.dimension_separator
        )
    else:
        target_key_encoding = DefaultChunkKeyEncoding(
            separator=target.metadata.chunk_key_encoding.separator
        )

    for chunk_coords in target._iter_chunk_coords():
        region = next(target._iter_chunk_regions(origin=chunk_coords))
        # One target chunk's worth of logical values at a time: missing source
        # chunks are reconstructed from the fill value by the read path.
        chunk_values = await source.getitem(region)
        await target.setitem(region, chunk_values)

        chunk_spec = target_grid[chunk_coords]
        if chunk_spec is None:  # pragma: no cover
            # _iter_chunk_coords only yields in-grid coordinates.
            continue
        chunk_key = target_key_encoding.encode_chunk_key(chunk_coords)
        if await (target.store_path / chunk_key).exists():
            written_keys.append(chunk_key)

    return RechunkResult(
        source=source,
        target=target,
        chunks_written=len(written_keys),
        chunk_keys_written=tuple(written_keys),
    )
