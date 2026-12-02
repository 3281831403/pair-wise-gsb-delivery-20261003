from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

import zarr
from zarr.abc.store import Store
from zarr.core.buffer import Buffer, default_buffer_prototype
from zarr.errors import CopyError
from zarr.storage import LocalStore, MemoryStore, copy_store


def _put(store: MemoryStore, key: str, value: bytes) -> None:
    store._store_dict[key] = default_buffer_prototype().buffer.from_bytes(value)


class _OneShotStore(Store):
    """Async store whose listing can be consumed at most once.

    It backs onto a plain `MemoryStore` but wraps every operation as a real
    coroutine (inherited from `Store`) and raises if `list_prefix` is asked
    for more than one batch of keys. This models async backends that hand out a
    single enumerated page rather than a re-listable view.
    """

    supports_writes: bool = True
    supports_deletes: bool = True
    supports_listing: bool = True

    def __init__(self) -> None:
        super().__init__()
        self._backend = MemoryStore()
        self.listings = 0
        self._listing_in_progress = False
        self.set_fail_keys: set[str] = set()
        self.set_calls: list[str] = []

    def __eq__(self, value: object) -> bool:
        return isinstance(value, _OneShotStore) and value._backend is self._backend

    def seed(self, items: dict[str, bytes]) -> None:
        for key, value in items.items():
            _put(self._backend, key, value)

    def snapshot(self) -> dict[str, bytes]:
        return {key: bytes(buf.to_bytes()) for key, buf in self._backend._store_dict.items()}

    async def get(self, key: str, prototype: Any, byte_range: Any = None) -> Buffer | None:
        return await self._backend.get(key, prototype=prototype, byte_range=byte_range)

    async def get_partial_values(self, prototype: Any, key_ranges: Any) -> list[Buffer | None]:
        return await self._backend.get_partial_values(prototype, key_ranges)

    async def exists(self, key: str) -> bool:
        return await self._backend.exists(key)

    async def set(self, key: str, value: Buffer) -> None:
        self.set_calls.append(key)
        if key in self.set_fail_keys:
            raise RuntimeError(f"simulated write failure at {key!r}")
        await self._backend.set(key, value)

    async def delete(self, key: str) -> None:
        await self._backend.delete(key)

    async def list(self) -> AsyncIterator[str]:
        async for key in self.list_prefix(""):
            yield key

    async def list_prefix(self, prefix: str) -> AsyncIterator[str]:
        # One copy_store() call may enumerate at most one batch of keys.
        if self._listing_in_progress:
            raise AssertionError("list_prefix may only consume one batch per call")
        self._listing_in_progress = True
        self.listings += 1
        try:
            async for key in self._backend.list_prefix(prefix):
                yield key
        finally:
            self._listing_in_progress = False

    async def list_dir(self, prefix: str) -> AsyncIterator[str]:
        async for key in self._backend.list_dir(prefix):
            yield key


@pytest.fixture
async def source() -> MemoryStore:
    store = await MemoryStore.open()
    _put(store, "run/a", b"payload-a")
    _put(store, "run/b", b"payload-b")
    _put(store, "runs/c", b"payload-c")
    return store


@pytest.fixture
async def dest() -> MemoryStore:
    store = await MemoryStore.open()
    _put(store, "archive/b", b"old-b")
    _put(store, "other/key", b"untouched")
    return store


async def test_copy_store_raises_on_conflict(source: MemoryStore, dest: MemoryStore) -> None:
    with pytest.raises(CopyError) as exc_info:
        await copy_store(source, dest, "run", "archive")

    result = exc_info.value.result
    assert result.existing == ("archive/b",)
    assert result.copied == ()
    assert "archive/a" in result.untouched
    assert result.missing == ()

    # Nothing was written and keys outside the destination prefix survive.
    assert bytes(dest._store_dict["archive/b"].to_bytes()) == b"old-b"
    assert "archive/a" not in dest._store_dict
    assert bytes(dest._store_dict["other/key"].to_bytes()) == b"untouched"


async def test_copy_store_skip_keeps_existing(source: MemoryStore, dest: MemoryStore) -> None:
    result = await copy_store(source, dest, "run", "archive", if_exists="skip")

    assert result.copied == ("archive/a",)
    assert result.existing == ("archive/b",)
    assert result.untouched == ()
    assert result.missing == ()

    assert bytes(dest._store_dict["archive/a"].to_bytes()) == b"payload-a"
    assert bytes(dest._store_dict["archive/b"].to_bytes()) == b"old-b"
    assert bytes(dest._store_dict["other/key"].to_bytes()) == b"untouched"


async def test_copy_store_replace_overwrites(source: MemoryStore, dest: MemoryStore) -> None:
    result = await copy_store(source, dest, "run", "archive", if_exists="replace")

    assert result.copied == ("archive/a", "archive/b")
    assert result.existing == ("archive/b",)
    assert result.untouched == ()

    assert bytes(dest._store_dict["archive/a"].to_bytes()) == b"payload-a"
    assert bytes(dest._store_dict["archive/b"].to_bytes()) == b"payload-b"
    assert bytes(dest._store_dict["other/key"].to_bytes()) == b"untouched"


async def test_copy_store_prefix_is_component_bounded(source: MemoryStore) -> None:
    dest = await MemoryStore.open()
    result = await copy_store(source, dest, "run/", "archive/")

    assert result.copied == ("archive/a", "archive/b")
    # runs/c shares the textual prefix "run" but must not be matched by "run/".
    assert "archive/s/c" not in dest._store_dict
    assert "runs/c" not in [key.removeprefix("archive/") for key in dest._store_dict]


async def test_copy_store_invalid_if_exists(source: MemoryStore, dest: MemoryStore) -> None:
    with pytest.raises(ValueError, match="if_exists"):
        await copy_store(source, dest, if_exists="foobar")  # type: ignore[arg-type]


async def test_copy_store_preserves_payloads_verbatim() -> None:
    source = await MemoryStore.open()
    # Bytes that would not survive a decode/re-encode round trip.
    binary = bytes(range(256)) + b"\x00\xff\xfe compressed-ish blob"
    _put(source, "run/zarr.json", b'{"zarr_format": 3, "unknown_extension": true}')
    _put(source, "run/c/0/0", binary)
    dest = await MemoryStore.open()

    result = await copy_store(source, dest, "run", "archive")

    assert result.copied == ("archive/zarr.json", "archive/c/0/0")
    assert bytes(dest._store_dict["archive/c/0/0"].to_bytes()) == binary
    assert bytes(dest._store_dict["archive/zarr.json"].to_bytes()) == (
        b'{"zarr_format": 3, "unknown_extension": true}'
    )


async def test_copy_store_source_key_vanishes_after_listing() -> None:
    source = _OneShotStore()
    source.seed({"run/a": b"a", "run/b": b"b", "run/c": b"c"})
    dest = _OneShotStore()

    original_get = source._backend.get

    async def get_then_delete(
        key: str, prototype: Any, byte_range: Any = None
    ) -> Buffer | None:
        if key == "run/b":
            source._backend.delete_sync(key)
            return None
        return await original_get(key, prototype=prototype, byte_range=byte_range)

    source.get = get_then_delete  # type: ignore[method-assign]

    result = await copy_store(source, dest, "run", "archive")

    assert result.copied == ("archive/a", "archive/c")
    assert result.missing == ("archive/b",)
    assert dest.snapshot() == {"archive/a": b"a", "archive/c": b"c"}
    # The source listing was consumed exactly once.
    assert source.listings == 1


async def test_copy_store_partial_failure_reports_written_keys() -> None:
    source = _OneShotStore()
    source.seed({"run/a": b"a", "run/b": b"b", "run/c": b"c"})
    dest = _OneShotStore()
    dest.seed({"other/key": b"keep"})
    dest.set_fail_keys = {"archive/b"}

    with pytest.raises(CopyError) as exc_info:
        await copy_store(source, dest, "run", "archive")

    result = exc_info.value.result
    assert result.copied == ("archive/a",)
    assert result.untouched == ("archive/b", "archive/c")
    assert result.existing == ()
    # Destination keys the call never owned remain exactly as they were.
    assert dest.snapshot() == {"archive/a": b"a", "other/key": b"keep"}

    # Retry after fixing the destination: the already-copied key is replaced
    # per the declared "replace" policy and the remaining keys are completed.
    dest.set_fail_keys = set()
    retry = await copy_store(source, dest, "run", "archive", if_exists="replace")
    assert retry.copied == ("archive/a", "archive/b", "archive/c")
    assert retry.existing == ("archive/a",)
    assert dest.snapshot() == {
        "archive/a": b"a",
        "archive/b": b"b",
        "archive/c": b"c",
        "other/key": b"keep",
    }


async def test_copy_store_skip_retry_respects_last_success() -> None:
    source = _OneShotStore()
    source.seed({"run/a": b"a", "run/b": b"b"})
    dest = _OneShotStore()
    dest.set_fail_keys = {"archive/b"}

    with pytest.raises(CopyError) as exc_info:
        await copy_store(source, dest, "run", "archive")
    assert exc_info.value.result.copied == ("archive/a",)

    dest.set_fail_keys = set()
    # "skip" means the previously written key is left alone on retry, while the
    # key that never got written still gets copied.
    retry = await copy_store(source, dest, "run", "archive", if_exists="skip")
    assert retry.copied == ("archive/b",)
    assert retry.existing == ("archive/a",)
    assert dest.snapshot() == {"archive/a": b"a", "archive/b": b"b"}


async def test_copy_store_oneshot_async_store_drives_single_listing() -> None:
    source = _OneShotStore()
    source.seed({"run/a": b"a", "run/b": b"b", "runs/c": b"c"})
    dest = _OneShotStore()

    result = await copy_store(source, dest, "run/", "archive/")

    assert result.copied == ("archive/a", "archive/b")
    assert source.listings == 1
    assert dest.snapshot() == {"archive/a": b"a", "archive/b": b"b"}


def test_copy_store_synchronous_wrapper(
    source: MemoryStore, dest: MemoryStore
) -> None:
    result = zarr.copy_store(source, dest, "run", "archive", if_exists="skip")
    assert isinstance(result, zarr.CopyResult)
    assert result.copied == ("archive/a",)
    assert result.existing == ("archive/b",)


async def test_copy_store_root_prefix() -> None:
    source = await MemoryStore.open()
    _put(source, "a", b"a")
    _put(source, "dir/b", b"b")
    dest = await MemoryStore.open()

    result = await copy_store(source, dest)

    assert result.copied == ("a", "dir/b")
    assert bytes(dest._store_dict["dir/b"].to_bytes()) == b"b"


async def test_copy_store_local_stores(tmp_path: Any) -> None:
    src_root = tmp_path / "src"
    dst_root = tmp_path / "dst"
    source = await LocalStore.open(str(src_root))
    dest = await LocalStore.open(str(dst_root))
    _put(source, "run/a", b"local-a")
    _put(source, "run/b", b"local-b")
    _put(dest, "archive/b", b"stale-b")
    _put(dest, "unrelated", b"keep")

    skipped = await copy_store(source, dest, "run", "archive", if_exists="skip")
    assert skipped.copied == ("archive/a",)
    assert skipped.existing == ("archive/b",)

    replaced = await copy_store(source, dest, "run", "archive", if_exists="replace")
    assert replaced.copied == ("archive/a", "archive/b")

    assert (dst_root / "archive" / "a").read_bytes() == b"local-a"
    assert (dst_root / "archive" / "b").read_bytes() == b"local-b"
    assert (dst_root / "unrelated").read_bytes() == b"keep"
