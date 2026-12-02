# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "zarr @ git+https://github.com/zarr-developers/zarr-python.git@main",
#   "numpy",
# ]
# ///

"""Measure how switching ``write_empty_chunks`` affects physical storage.

The diagnostic uses only public array reads/writes, reopening, and store listing.
Snapshots list keys and read their sizes; they never write to the array's store.

Run it with:

    uv run zarr_capacity_diagnostic.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

import zarr

if TYPE_CHECKING:
    from zarr.abc.store import Store

CHUNK_SIZE = 2
SHAPE = (6,)
PARTIAL = np.array([7, 0], dtype="int32")
ZEROS = np.zeros(CHUNK_SIZE, dtype="int32")
METADATA_KEYS = frozenset({"zarr.json", ".zarray", ".zgroup", ".zattrs"})


@dataclass(frozen=True)
class Snapshot:
    """One point-in-time view of an array and its backing store."""

    phase: str
    config_source: str
    write_empty_chunks: bool
    objects: tuple[tuple[str, int], ...]
    nchunks_initialized: int
    logical: tuple[Any, ...]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Snapshot:
        return cls(
            phase=data["phase"],
            config_source=data["config_source"],
            write_empty_chunks=data["write_empty_chunks"],
            objects=tuple((item["key"], item["bytes"]) for item in data["objects"]),
            nchunks_initialized=data["nchunks_initialized"],
            logical=tuple(data["logical"]),
        )

    @property
    def data_objects(self) -> tuple[tuple[str, int], ...]:
        return tuple((key, size) for key, size in self.objects if key not in METADATA_KEYS)

    @property
    def data_bytes(self) -> int:
        return sum(size for _, size in self.data_objects)

    @property
    def metadata_bytes(self) -> int:
        return sum(size for key, size in self.objects if key in METADATA_KEYS)

    @property
    def total_bytes(self) -> int:
        return sum(size for _, size in self.objects)

    def as_dict(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "config_source": self.config_source,
            "write_empty_chunks": self.write_empty_chunks,
            "objects": [{"key": key, "bytes": size} for key, size in self.objects],
            "data_keys": [key for key, _ in self.data_objects],
            "data_bytes": self.data_bytes,
            "metadata_bytes": self.metadata_bytes,
            "total_bytes": self.total_bytes,
            "nchunks_initialized": self.nchunks_initialized,
            "logical": [_json_value(value) for value in self.logical],
        }


def _json_value(value: Any) -> Any:
    if isinstance(value, float) and math.isnan(value):
        return "NaN"
    return value


async def _list_objects(store: Store) -> tuple[tuple[str, int], ...]:
    keys = sorted([key async for key in store.list()])
    return tuple([(key, await store.getsize(key)) for key in keys])


def snapshot(
    store: Store,
    array: zarr.Array,
    *,
    phase: str,
    config_source: str,
) -> Snapshot:
    """Collect a snapshot without issuing any array write."""
    logical = tuple(np.asarray(array[:]).tolist())
    return Snapshot(
        phase=phase,
        config_source=config_source,
        write_empty_chunks=array.config.write_empty_chunks,
        objects=asyncio.run(_list_objects(store)),
        nchunks_initialized=array.nchunks_initialized,
        logical=logical,
    )


def _assert_data_keys(actual: Snapshot, expected: tuple[str, ...]) -> None:
    actual_keys = tuple(key for key, _ in actual.data_objects)
    if actual_keys != expected:
        raise AssertionError(f"{actual.phase}: expected data keys {expected}, got {actual_keys}")
    # This equality is the reason a non-sharded chunk count is directly comparable
    # with the number of data objects.
    if actual.nchunks_initialized != len(expected):
        raise AssertionError(
            f"{actual.phase}: {actual.nchunks_initialized=} but {len(expected)} data keys exist"
        )


def _assert_logical(actual: Snapshot, expected: np.ndarray) -> None:
    if not np.array_equal(np.asarray(actual.logical), expected):
        raise AssertionError(f"{actual.phase}: expected {expected!r}, got {actual.logical!r}")


def _create(store: Store, *, write_empty_chunks: bool) -> zarr.Array:
    """Create the uncompressed, non-sharded int32 fixture and populate three chunks."""
    array = zarr.create_array(
        store=store,
        shape=SHAPE,
        chunks=(CHUNK_SIZE,),
        dtype="int32",
        fill_value=0,
        compressors=None,
        config={"write_empty_chunks": write_empty_chunks},
    )
    array[0:2] = ZEROS
    array[2:4] = PARTIAL
    array[4:6] = PARTIAL
    return array


def _run_switch(store: Store) -> list[Snapshot]:
    source_on = 'create_array(config={"write_empty_chunks": True})'
    source_off = 'open_array(config={"write_empty_chunks": False})'
    snapshots: list[Snapshot] = []

    array = _create(store, write_empty_chunks=True)
    snapshots.append(snapshot(store, array, phase="initial", config_source=source_on))

    # A genuine reopen: the original runtime config is no longer present.
    reopened = zarr.open_array(
        store=store,
        mode="r+",
        config={"write_empty_chunks": False},
    )
    snapshots.append(snapshot(store, reopened, phase="reopened", config_source=source_off))

    # One write covers chunks 1 and 2. Both become all-fill. Chunk 0 is not
    # selected and must stay as the untouched all-zero control.
    reopened[2:6] = 0
    snapshots.append(snapshot(store, reopened, phase="zero_tail", config_source=source_off))

    # Only now is the stale all-zero key selected, so the write path can delete it.
    reopened[0:2] = 0
    snapshots.append(snapshot(store, reopened, phase="zero_control", config_source=source_off))

    _assert_logical(snapshots[0], np.array([0, 0, 7, 0, 7, 0], dtype="int32"))
    _assert_logical(snapshots[1], np.array([0, 0, 7, 0, 7, 0], dtype="int32"))
    _assert_logical(snapshots[2], ZEROS.repeat(3))
    _assert_logical(snapshots[3], ZEROS.repeat(3))

    _assert_data_keys(snapshots[0], ("c/0", "c/1", "c/2"))
    _assert_data_keys(snapshots[1], ("c/0", "c/1", "c/2"))
    _assert_data_keys(snapshots[2], ("c/0",))
    _assert_data_keys(snapshots[3], ())
    return snapshots


def _run_fixed(store: Store, *, write_empty_chunks: bool) -> list[Snapshot]:
    source = f'create_array(config={{"write_empty_chunks": {write_empty_chunks}}})'
    snapshots: list[Snapshot] = []

    array = _create(store, write_empty_chunks=write_empty_chunks)
    snapshots.append(snapshot(store, array, phase="initial", config_source=source))

    array[2:6] = 0
    snapshots.append(snapshot(store, array, phase="zero_tail", config_source=source))

    array[0:2] = 0
    snapshots.append(snapshot(store, array, phase="zero_control", config_source=source))

    for item in snapshots:
        if item.phase == "initial":
            expected = np.array([0, 0, 7, 0, 7, 0], dtype="int32")
        else:
            expected = ZEROS.repeat(3)
        _assert_logical(item, expected)

    expected_initial = ("c/0", "c/1", "c/2") if write_empty_chunks else ("c/1", "c/2")
    expected_after = ("c/0", "c/1", "c/2") if write_empty_chunks else ()
    _assert_data_keys(snapshots[0], expected_initial)
    _assert_data_keys(snapshots[1], expected_after)
    _assert_data_keys(snapshots[2], expected_after)
    return snapshots


def _run_nan_fill(store: Store) -> dict[str, Any]:
    array = zarr.create_array(
        store=store,
        shape=(4,),
        chunks=(CHUNK_SIZE,),
        dtype="float64",
        fill_value=np.nan,
        compressors=None,
        config={"write_empty_chunks": False},
    )
    array[0:2] = np.nan
    array[2:4] = [1.0, np.nan]

    snap = snapshot(
        store,
        array,
        phase="nan_fill",
        config_source='create_array(config={"write_empty_chunks": False})',
    )
    _assert_data_keys(snap, ("c/1",))

    all_nan_chunk = np.full(CHUNK_SIZE, np.nan)
    naive_equal = bool(np.all(all_nan_chunk == array.fill_value))
    equal_nan_equal = bool(
        np.array_equal(
            all_nan_chunk,
            np.full(all_nan_chunk.shape, array.fill_value),
            equal_nan=True,
        )
    )
    if naive_equal:
        raise AssertionError("ordinary elementwise comparison unexpectedly treated NaN as equal")
    if not equal_nan_equal:
        raise AssertionError("equal_nan=True did not recognize an all-NaN chunk")

    return {
        "snapshot": snap.as_dict(),
        "ordinary_elementwise_equal": naive_equal,
        "equal_nan_all_equal": equal_nan_equal,
    }


def run_diagnostic(root: Path) -> dict[str, Any]:
    """Run all scenarios under ``root`` and return JSON-compatible evidence."""
    switch = _run_switch(zarr.storage.LocalStore(root / "switch"))
    always_on = _run_fixed(zarr.storage.LocalStore(root / "always_on"), write_empty_chunks=True)
    always_off = _run_fixed(zarr.storage.LocalStore(root / "always_off"), write_empty_chunks=False)
    nan_fill = _run_nan_fill(zarr.storage.LocalStore(root / "nan_fill"))

    # A reopen cannot make the stale control key disappear. A full write under
    # the new policy can, which makes the switched array match the always-off
    # fixture only after the control chunk is explicitly updated.
    if switch[2].data_objects != (("c/0", 8),):
        raise AssertionError("the reopened array did not retain its untouched old zero chunk")
    if switch[3].data_objects != always_off[2].data_objects:
        raise AssertionError("the switched array did not converge to the always-off fixture")

    return {
        "zarr_version": zarr.__version__,
        "array": {
            "shape": list(SHAPE),
            "chunk_shape": [CHUNK_SIZE],
            "dtype": "int32",
            "fill_value": 0,
            "sharded": False,
            "compressed": False,
        },
        "switch": [item.as_dict() for item in switch],
        "always_on": [item.as_dict() for item in always_on],
        "always_off": [item.as_dict() for item in always_off],
        "nan_fill": nan_fill,
    }


def _format_objects(snap: Snapshot) -> str:
    if not snap.data_objects:
        return "-"
    return " ".join(f"{key}={size}B" for key, size in snap.data_objects)


def _render_table(title: str, snapshots: list[Snapshot]) -> list[str]:
    lines = [
        title,
        "| phase | write_empty | data objects | data B | meta B | total B | chunks | source |",
        "| --- | ---: | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    rows = [
        (
            f"| {snap.phase} | {snap.write_empty_chunks} | {_format_objects(snap)} | "
            f"{snap.data_bytes} | {snap.metadata_bytes} | {snap.total_bytes} | "
            f"{snap.nchunks_initialized} | `{snap.config_source}` |"
        )
        for snap in snapshots
    ]
    lines.extend(rows)
    return lines


def render_report(report: dict[str, Any]) -> str:
    """Render the report as Markdown with one table per fixture."""
    switch = [Snapshot.from_dict(item) for item in report["switch"]]
    always_on = [Snapshot.from_dict(item) for item in report["always_on"]]
    always_off = [Snapshot.from_dict(item) for item in report["always_off"]]
    nan = report["nan_fill"]
    nan_snapshot = Snapshot.from_dict(nan["snapshot"])

    lines = [
        f"# Zarr write_empty_chunks capacity diagnostic (zarr {report['zarr_version']})",
        "",
        "Array: shape=(6,), chunks=(2,), dtype=int32, fill_value=0, non-sharded, uncompressed.",
        "",
        "Data objects report `key=bytes`; metadata (`zarr.json`) is counted separately.",
        (
            "`config_source` is the call site that supplied the runtime config; "
            "`write_empty_chunks` is not stored in array metadata."
        ),
        "",
        *_render_table("## Switching config on the same store", switch),
        "",
        (
            "The `reopened` row has a new runtime config but exactly the same objects as "
            "`initial`: reopening is not a cleanup operation."
        ),
        "",
        *_render_table("## Fixture: write_empty_chunks=True throughout", always_on),
        "",
        *_render_table("## Fixture: write_empty_chunks=False throughout", always_off),
        "",
        "## NaN fill-value check",
        "",
        (
            f"Data objects: `{_format_objects(nan_snapshot)}`; "
            f"data bytes={nan_snapshot.data_bytes}, metadata bytes={nan_snapshot.metadata_bytes}, "
            f"initialized chunks={nan_snapshot.nchunks_initialized}."
        ),
        "",
        (
            f"- Ordinary elementwise equality (`np.all(chunk == fill)`): "
            f"**{nan['ordinary_elementwise_equal']}**."
        ),
        (
            f"- NaN-aware all-equal (`np.array_equal(..., equal_nan=True)`): "
            f"**{nan['equal_nan_all_equal']}**."
        ),
        (
            "- Zarr elides the all-NaN chunk under `write_empty_chunks=False`, so the policy "
            "cannot be reproduced with ordinary Python/NumPy equality."
        ),
        "",
        "## Interpretation",
        "",
        (
            "- Logical values are identical in every row because a missing Zarr chunk is "
            "defined to read as the fill value. Whether an all-fill chunk is physically "
            "stored does not change the array's effective values."
        ),
        (
            "- Reopening with `write_empty_chunks=False` only changes the runtime config used "
            "by future writes. It does not scan or delete pre-existing all-fill keys."
        ),
        (
            "- The old all-zero `c/0` key remains after `zero_tail`, so both "
            "`nchunks_initialized` and byte counts still include it. The new policy removes "
            "it only when that chunk is explicitly written again."
        ),
        (
            "- Therefore reopening alone is not enough to reconstruct an accurate "
            "post-migration capacity estimate. The physical footprint can be measured "
            "read-only by listing keys and sizes; estimating what a full rewrite would "
            "store additionally requires reading/decoding each chunk and applying the "
            "fill-value rule (or actually rewriting it, which this diagnostic does not do)."
        ),
        (
            "- `write_empty_chunks=True` bypasses the fill comparison. With "
            "`write_empty_chunks=False`, the all-fill test must treat NaNs as equal; Zarr's "
            "chunk normalizer uses an equal-NaN-aware comparison."
        ),
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json-out",
        type=Path,
        help="optional path for the raw evidence as JSON (outside the diagnosed store)",
    )
    args = parser.parse_args()

    # A plain directory under the current checkout is used instead of
    # TemporaryDirectory: on Windows its restrictive ACL can prevent LocalStore
    # from creating child array directories.
    work_dir = Path.cwd() / f".zarr-capacity-diagnostic-{uuid.uuid4().hex}"
    work_dir.mkdir()
    try:
        report = run_diagnostic(work_dir)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    if args.json_out is not None:
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(render_report(report))


if __name__ == "__main__":
    main()
