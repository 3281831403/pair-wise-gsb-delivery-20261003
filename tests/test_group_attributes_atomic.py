"""Regression tests for atomic Group attribute batch updates.

An attribute update must become visible to callers only after the new metadata
has both encoded and been accepted by the store. A failed encoding or store
write must leave the live Group reference, any view already handed to a reader,
and the persisted metadata at the same last successfully written version, and
must not prevent a later legal update on the same reference.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

import zarr
from zarr.core.buffer import default_buffer_prototype
from zarr.core.group import AsyncGroup
from zarr.storage import MemoryStore

if TYPE_CHECKING:
    from zarr.core.common import ZarrFormat


class StoreWriteRejected(RuntimeError):
    """Raised by the instrumented store when a write is injected to fail."""


class CountingMemoryStore(MemoryStore):
    """MemoryStore that records metadata operations and can reject one set."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.set_keys: list[str] = []
        self.get_keys: list[str] = []
        self._fail_next = 0
        self._fail_key: str | None = None

    async def get(self, key: Any, prototype: Any = None, byte_range: Any = None) -> Any:
        self.get_keys.append(key if isinstance(key, str) else key.path)
        return await super().get(key, prototype, byte_range)

    async def set(self, key: str, value: Any, byte_range: Any = None) -> None:
        key_name = key if isinstance(key, str) else key.path
        self.set_keys.append(key_name)
        if self._fail_next > 0 and (self._fail_key is None or key_name == self._fail_key):
            self._fail_next -= 1
            raise StoreWriteRejected("injected store write failure")
        await super().set(key, value, byte_range)

    def arm_one_failed_write(self, key: str | None = None) -> None:
        self._fail_next = 1
        self._fail_key = key


def _raw_attributes(store: MemoryStore, zarr_format: ZarrFormat) -> dict[str, Any]:
    if zarr_format == 3:
        raw = store._store_dict["zarr.json"].to_bytes()
        document = json.loads(raw)
        return dict(document["attributes"])
    raw_attrs = store._store_dict[".zattrs"].to_bytes()
    return dict(json.loads(raw_attrs))


def _metadata_keys(zarr_format: ZarrFormat) -> set[str]:
    return {"zarr.json"} if zarr_format == 3 else {".zgroup", ".zattrs"}


@pytest.mark.parametrize("zarr_format", [2, 3])
def test_failed_encoding_keeps_live_and_persisted_at_last_version(
    zarr_format: ZarrFormat,
) -> None:
    store = CountingMemoryStore()
    nested = {"list": [1, 2, 3], "obj": {"a": [1], "b": "x"}}
    group = zarr.group(
        store=store,
        zarr_format=zarr_format,
        attributes={"version": 1, "mode": "cold", "nested": nested},
    )
    live_attrs = group.attrs
    snapshot = group.attrs.asdict()
    old_nested = group.attrs["nested"]
    writes_before = len(store.set_keys)

    pending_nested = {"list": [9, 9]}
    pending = {"version": 2, "nested": pending_nested, "bad": object()}
    with pytest.raises(TypeError, match="not JSON serializable"):
        group.update_attributes(pending)

    # The same reference still observes the last accepted version.
    assert group.attrs["version"] == 1
    assert group.attrs["mode"] == "cold"
    assert sorted(group.attrs) == ["mode", "nested", "version"]
    assert group.attrs["nested"] == nested
    assert group.attrs["nested"] is old_nested
    assert live_attrs["version"] == 1
    assert snapshot["version"] == 1
    assert snapshot["nested"] == nested

    # The caller's pending mapping and nested objects are never mutated.
    assert pending["version"] == 2
    assert "bad" in pending
    assert pending["nested"] is pending_nested
    assert pending_nested == {"list": [9, 9]}

    # A freshly opened group and the raw metadata bytes agree with the view.
    reopened = zarr.open_group(store=store, zarr_format=zarr_format)
    assert dict(reopened.attrs) == {"version": 1, "mode": "cold", "nested": nested}
    assert _raw_attributes(store, zarr_format) == {
        "version": 1,
        "mode": "cold",
        "nested": nested,
    }

    # Encoding fails before any store write is attempted.
    assert store.set_keys[writes_before:] == []


@pytest.mark.parametrize("zarr_format", [2, 3])
def test_failed_store_write_preserves_exception_and_last_complete_state(
    zarr_format: ZarrFormat,
) -> None:
    store = CountingMemoryStore()
    nested = {"list": [1, 2]}
    group = zarr.group(
        store=store,
        zarr_format=zarr_format,
        attributes={"version": 1, "mode": "cold", "nested": nested},
    )
    metadata_key = "zarr.json" if zarr_format == 3 else ".zattrs"
    store.arm_one_failed_write(key=metadata_key)
    writes_before = len(store.set_keys)

    with pytest.raises(StoreWriteRejected, match="injected store write failure"):
        group.update_attributes({"version": 2, "round": "rejected"})

    # The original store exception reaches the caller; every metadata document
    # was encoded and the failing document's write was attempted. For v2 the
    # group writes both `.zgroup` and `.zattrs`.
    attempted = store.set_keys[writes_before:]
    assert set(attempted) == _metadata_keys(zarr_format)
    assert attempted.count(metadata_key) == 1

    # Memory view, reopened group, and raw bytes all remain at version 1.
    assert group.attrs["version"] == 1
    assert group.attrs["mode"] == "cold"
    assert "round" not in group.attrs
    assert group.attrs["nested"] == nested
    reopened = zarr.open_group(store=store, zarr_format=zarr_format)
    assert reopened.attrs["version"] == 1
    assert reopened.attrs["mode"] == "cold"
    assert _raw_attributes(store, zarr_format)["version"] == 1
    assert "round" not in _raw_attributes(store, zarr_format)


@pytest.mark.parametrize("zarr_format", [2, 3])
def test_legal_retry_on_same_reference_readable_from_both_paths(
    zarr_format: ZarrFormat,
) -> None:
    store = CountingMemoryStore()
    nested = {"items": [1, 2, 3]}
    group = zarr.group(
        store=store,
        zarr_format=zarr_format,
        attributes={"version": 1, "mode": "cold", "nested": nested},
    )

    with pytest.raises(TypeError):
        group.update_attributes({"version": 2, "bad": object()})

    metadata_key = "zarr.json" if zarr_format == 3 else ".zattrs"
    store.arm_one_failed_write(key=metadata_key)
    with pytest.raises(StoreWriteRejected):
        group.update_attributes({"version": 2, "round": "rejected"})
    assert group.attrs["version"] == 1

    writes_before = len(store.set_keys)
    returned = group.update_attributes({"version": 2})

    # The same reference is returned and now observes the accepted version;
    # unlisted attributes (mode, nested) are preserved by the merge.
    assert returned is group
    assert group.attrs["version"] == 2
    assert group.attrs["mode"] == "cold"
    assert group.attrs["nested"] == nested
    assert "bad" not in group.attrs
    assert "round" not in group.attrs
    assert set(store.set_keys[writes_before:]) == _metadata_keys(zarr_format)

    # The two normal read paths agree: the live reference and a fresh open.
    assert dict(group.attrs)["version"] == 2
    assert dict(zarr.open_group(store=store, zarr_format=zarr_format).attrs) == {
        "version": 2,
        "mode": "cold",
        "nested": nested,
    }
    assert _raw_attributes(store, zarr_format)["version"] == 2


def test_unknown_v3_extra_fields_survive_attribute_update() -> None:
    store = CountingMemoryStore()
    document = {
        "zarr_format": 3,
        "node_type": "group",
        "attributes": {"version": 1, "mode": "cold"},
        "x-unknown": {"must_understand": False, "keep": {"nested": [1, 2]}},
    }
    buffer = default_buffer_prototype().buffer.from_bytes(json.dumps(document).encode())
    store._store_dict["zarr.json"] = buffer

    group = zarr.open_group(store=store)
    assert group.metadata.extra_fields["x-unknown"] == document["x-unknown"]

    with pytest.raises(TypeError):
        group.update_attributes({"version": 2, "bad": object()})
    assert group.attrs["version"] == 1

    group.update_attributes({"version": 2})
    persisted = json.loads(store._store_dict["zarr.json"].to_bytes())
    assert persisted["attributes"]["version"] == 2
    assert persisted["x-unknown"] == document["x-unknown"]
    assert group.metadata.extra_fields["x-unknown"] == document["x-unknown"]


async def test_async_group_update_attributes_is_atomic() -> None:
    store = CountingMemoryStore()
    group = await AsyncGroup.from_store(
        store=store,
        attributes={"version": 1, "mode": "cold", "nested": {"l": [1]}},
    )

    with pytest.raises(TypeError):
        await group.update_attributes({"version": 2, "bad": object()})

    assert group.attrs["version"] == 1
    assert "bad" not in group.attrs
    reopened = await AsyncGroup.open(store)
    assert reopened.attrs["version"] == 1

    returned = await group.update_attributes({"version": 2})
    assert returned is group
    assert group.attrs["version"] == 2
    assert group.attrs["mode"] == "cold"
    reopened = await AsyncGroup.open(store)
    assert reopened.attrs["version"] == 2
    assert reopened.attrs["mode"] == "cold"
