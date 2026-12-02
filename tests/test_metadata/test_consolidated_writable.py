from __future__ import annotations

import warnings
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

import zarr
from zarr.api.asynchronous import consolidate_metadata as consolidate_metadata_async
from zarr.errors import ZarrUserWarning
from zarr.storage import LocalStore

if TYPE_CHECKING:
    from pathlib import Path

    from zarr.core.common import ZarrFormat
    from zarr.storage import MemoryStore


class RecordedLocalStore(LocalStore):
    """LocalStore that records metadata/directory access and can reject writes to
    the consolidated metadata document while a modification is committing."""

    def __init__(self, root: str | Path) -> None:
        super().__init__(root)
        self.accesses: list[tuple[str, str]] = []
        self.fail_consolidated_write = False
        self.consolidated_suffix = ".zmetadata"
        self.write_rejection = OSError("simulated store write rejection")

    def reset_accesses(self) -> None:
        self.accesses.clear()

    async def get(self, key: str, prototype: Any = None, byte_range: Any = None) -> Any:
        self.accesses.append(("get", key))
        return await super().get(key, prototype=prototype, byte_range=byte_range)

    async def set(self, key: str, value: Any) -> None:
        self.accesses.append(("set", key))
        if self.fail_consolidated_write and key.endswith(self.consolidated_suffix):
            raise self.write_rejection
        await super().set(key, value)

    async def list_dir(self, prefix: str) -> Any:
        self.accesses.append(("list_dir", prefix))
        async for key in super().list_dir(prefix):
            yield key

    async def delete_dir(self, prefix: str) -> None:
        self.accesses.append(("delete_dir", prefix))
        await super().delete_dir(prefix)


_METADATA_SUFFIXES = (".zgroup", ".zattrs", ".zarray", ".zmetadata", "zarr.json")


def _metadata_accesses_under(accesses: list[tuple[str, str]], prefix: str) -> list[str]:
    return [
        f"{op}:{key}"
        for op, key in accesses
        if op == "get" and key.startswith(prefix) and key.endswith(_METADATA_SUFFIXES)
    ]


def test_writable_consolidated_v2_add_delete_reopen(tmp_path: Path) -> None:
    """The exact local v2复核 scenario: delete ``left`` and add ``later`` with a
    data-bearing child through one writable consolidated view; the same view and a
    reopened consolidated client agree, ``left`` is gone and ``right`` data survives."""
    store = RecordedLocalStore(tmp_path / "store")

    root = zarr.group(store=store, zarr_format=2)
    root.create_group("left")
    right_data = np.arange(12, dtype="int64").reshape(3, 4)
    root.create_array("right", data=right_data)
    root.create_group("other")
    root["other"].create_array("data", data=np.array([7, 8, 9], dtype="uint8"))

    consolidated = zarr.consolidate_metadata(store, zarr_format=2)
    assert sorted(consolidated.keys()) == ["left", "other", "right"]

    # Mutate through the same writable consolidated view.
    del consolidated["left"]
    later = consolidated.create_group("later")
    child_data = np.array([[1, 2], [3, 4]], dtype="int32")
    later.create_array("child", data=child_data)

    # The existing view is immediately consistent via lookup and enumeration.
    assert sorted(consolidated.keys()) == ["later", "other", "right"]
    assert sorted(name for name, _ in consolidated.members(max_depth=None)) == [
        "later",
        "later/child",
        "other",
        "other/data",
        "right",
    ]
    assert consolidated.get("left") is None
    assert np.array_equal(consolidated["right"][:], right_data)
    assert np.array_equal(consolidated["later"]["child"][:], child_data)

    # Another client reopening in consolidated mode sees the same directory.
    reopened = zarr.open_group(store, zarr_format=2, use_consolidated=True)
    assert sorted(reopened.keys()) == ["later", "other", "right"]
    assert sorted(name for name, _ in reopened.members(max_depth=None)) == [
        "later",
        "later/child",
        "other",
        "other/data",
        "right",
    ]
    assert reopened.get("left") is None
    assert np.array_equal(reopened["right"][:], right_data)
    assert np.array_equal(reopened["later"]["child"][:], child_data)
    # Explicit opt-out of consolidated metadata still reads the on-disk directory.
    unconsolidated = zarr.open_group(store, zarr_format=2, use_consolidated=False)
    assert "later" in unconsolidated
    assert "left" not in unconsolidated


def test_consolidated_index_write_failure_is_atomic_and_retryable(tmp_path: Path) -> None:
    """A rejected consolidated-document write must not leave the live index and a
    reopened index disagreeing; after the fault clears the same object retries."""
    store = RecordedLocalStore(tmp_path / "store")
    root = zarr.group(store=store, zarr_format=2)
    root.create_group("left")
    root.create_array("right", data=np.arange(4, dtype="uint8"))
    zarr.consolidate_metadata(store, zarr_format=2)

    view = zarr.open_group(store, zarr_format=2, use_consolidated=True)
    before = sorted(view.keys())
    assert before == ["left", "right"]

    store.fail_consolidated_write = True
    with pytest.raises(OSError, match="simulated store write rejection"):
        view.create_group("flaky")
    store.fail_consolidated_write = False

    # The unconfirmed modification is visible through neither the old view's index
    # nor a freshly reopened consolidated index.
    assert sorted(view.keys()) == before
    assert "flaky" not in view
    reopened = zarr.open_group(store, zarr_format=2, use_consolidated=True)
    assert sorted(reopened.keys()) == before
    assert "flaky" not in reopened

    # The same object retries successfully once the store accepts writes again.
    view.create_group("flaky")
    assert "flaky" in view
    reopened_after = zarr.open_group(store, zarr_format=2, use_consolidated=True)
    assert sorted(view.keys()) == sorted(reopened_after.keys()) == ["flaky", "left", "right"]
    assert "flaky" in reopened_after
    assert np.array_equal(reopened_after["right"][:], np.arange(4, dtype="uint8"))


def test_consolidated_browse_reads_unrelated_subtree_from_index(tmp_path: Path) -> None:
    """Browsing a consolidated view serves unrelated subtrees from the merged index:
    no metadata reads or directory listings for them are issued."""
    store = RecordedLocalStore(tmp_path / "store")
    root = zarr.group(store=store, zarr_format=2)
    root.create_group("left")
    root.create_array("right", data=np.array([1, 2], dtype="uint8"))
    root.create_group("unrelated")
    payload = np.array([7, 8, 9], dtype="uint8")
    root["unrelated"].create_array("payload", data=payload)
    zarr.consolidate_metadata(store, zarr_format=2)

    view = zarr.open_group(store, zarr_format=2, use_consolidated=True)
    store.reset_accesses()

    assert sorted(view.keys()) == ["left", "right", "unrelated"]
    assert sorted(name for name, _ in view.members(max_depth=None)) == [
        "left",
        "right",
        "unrelated",
        "unrelated/payload",
    ]
    unrelated_group = view["unrelated"]
    unrelated_array = unrelated_group["payload"]
    assert np.array_equal(unrelated_array[:], payload)

    metadata_reads = _metadata_accesses_under(store.accesses, "unrelated")
    list_dirs = [key for op, key in store.accesses if op == "list_dir"]
    assert metadata_reads == []
    assert list_dirs == []
    # The only store traffic for the unrelated subtree is its chunk data read.
    assert [key for op, key in store.accesses if op == "get"] == ["unrelated/payload/0"]


async def test_async_consolidated_view_tracks_add_and_delete(
    memory_store: MemoryStore, zarr_format: ZarrFormat
) -> None:
    """The async entry points maintain the same shared index for both Zarr formats."""
    root = await zarr.api.asynchronous.group(store=memory_store, zarr_format=zarr_format)
    await root.create_group("left")
    right_data = np.arange(6, dtype="int64")
    await root.create_array("right", data=right_data)
    await root.create_group("other")
    await (await root.get_group("other")).create_array(
        "data", data=np.array([7, 8, 9], dtype="uint8")
    )

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ZarrUserWarning)
        await consolidate_metadata_async(memory_store, zarr_format=zarr_format)

    view = await zarr.api.asynchronous.open_consolidated(
        store=memory_store, zarr_format=zarr_format
    )
    await view.delitem("left")
    later = await view.create_group("later")
    child_data = np.array([[1, 2], [3, 4]], dtype="int32")
    await later.create_array("child", data=child_data)

    assert sorted([name async for name, _ in view.members()]) == ["later", "other", "right"]
    assert await view.get("left") is None
    right = await view.get_array("right")
    np.testing.assert_array_equal(await right.getitem(Ellipsis), right_data)
    child = await view.get_array("later/child")
    np.testing.assert_array_equal(await child.getitem(Ellipsis), child_data)

    reopened = await zarr.api.asynchronous.open_consolidated(
        store=memory_store, zarr_format=zarr_format
    )
    assert sorted([name async for name, _ in reopened.members()]) == [
        "later",
        "other",
        "right",
    ]
    assert await reopened.get("left") is None
    reopened_child = await reopened.get_array("later/child")
    np.testing.assert_array_equal(await reopened_child.getitem(Ellipsis), child_data)
