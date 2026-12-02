"""Key-level copy between two stores.

This module copies raw storage keys without interpreting them as Zarr
metadata or chunk data: compressed payloads, unknown metadata documents and
the key namespace are preserved byte-for-byte. The operation is driven
entirely by keys observable in the source store; nothing is decoded or
re-encoded through the Zarr array model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from zarr.core.buffer.core import default_buffer_prototype
from zarr.errors import CopyError
from zarr.storage._common import make_store
from zarr.storage._utils import _join_paths, normalize_path

if TYPE_CHECKING:
    from zarr.storage import StoreLike

__all__ = [
    "CopyResult",
    "copy_store",
]


IfExists = Literal["raise", "skip", "replace"]


@dataclass(frozen=True, slots=True)
class CopyResult:
    """Outcome of a [`copy_store`][zarr.storage.copy_store] call.

    Every field holds destination-store keys (i.e. including ``dest_path``),
    and the four collections are mutually exclusive. Keys are reported in the
    order in which the source store enumerated them.

    Attributes
    ----------
    copied
        Destination keys that were written by this call, including overwrites
        performed under ``if_exists="replace"``.
    existing
        Destination keys that already held a value. Under ``"skip"`` the
        pre-existing value was left untouched; under ``"raise"`` a key in this
        collection means the call was refused before anything was written.
    missing
        Source keys that vanished between enumeration and the read, so no
        destination key was created for them.
    untouched
        Destination keys this call never reached because an earlier key failed.
        The corresponding destination keys, if any, were never owned by the
        call and are guaranteed not to have been modified or deleted.
    """

    copied: tuple[str, ...] = ()
    existing: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    untouched: tuple[str, ...] = ()


@dataclass(slots=True)
class _MutableCopyResult:
    copied: list[str] = field(default_factory=list)
    existing: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    untouched: list[str] = field(default_factory=list)

    def freeze(self) -> CopyResult:
        return CopyResult(
            copied=tuple(self.copied),
            existing=tuple(self.existing),
            missing=tuple(self.missing),
            untouched=tuple(self.untouched),
        )


async def copy_store(
    source: StoreLike,
    dest: StoreLike,
    source_path: str = "",
    dest_path: str = "",
    *,
    if_exists: IfExists = "raise",
) -> CopyResult:
    """Copy a key prefix from one store into another, key by key.

    Values are copied as opaque byte payloads: the compressed bytes of chunks,
    unknown metadata documents and the source key names are preserved
    unchanged. No Zarr array is loaded or re-encoded.

    The source key set is enumerated exactly once up front. This keeps stores
    whose listing can only be consumed once working, and gives the default
    ``if_exists="raise"`` policy a deterministic pre-flight conflict check
    before the destination is touched.

    Parameters
    ----------
    source
        The store-like object to copy keys from.
    dest
        The store-like object to copy keys into.
    source_path
        Prefix within ``source`` to copy. Keys are matched under
        ``f"{source_path}/"`` and the prefix is stripped from each destination
        key. Defaults to the store root.
    dest_path
        Prefix within ``dest`` to copy into. Each copied key is written under
        ``f"{dest_path}/"``. Defaults to the store root.
    if_exists
        How to treat a destination key that already exists:

        - ``"raise"`` (default): refuse the whole call after checking every
          planned key, before writing anything.
        - ``"skip"``: leave the existing destination value in place and
          continue with the remaining keys.
        - ``"replace"``: overwrite the existing destination value with the
          source payload.

    Returns
    -------
    CopyResult
        A breakdown of copied, pre-existing, vanished-source and never-touched
        destination keys.

    Raises
    ------
    ValueError
        If ``if_exists`` is not one of ``"raise"``, ``"skip"`` or ``"replace"``.
    CopyError
        If a destination key conflicts while ``if_exists="raise"``, or if any
        underlying store operation fails partway through. The exception's
        ``result`` attribute is a `CopyResult` snapshot naming every key the
        call had actually written up to that point.
    """
    if if_exists not in ("raise", "skip", "replace"):
        raise ValueError(
            f"Invalid if_exists option: {if_exists!r}. "
            "Expected one of 'raise', 'skip', 'replace'."
        )

    source_store = await make_store(source, mode="r")
    dest_store = await make_store(dest, mode="r+")
    await source_store._ensure_open()
    await dest_store._ensure_open()
    if not source_store.supports_listing:
        raise TypeError(
            f"{type(source_store).__name__} does not support listing, "
            "so copy_store cannot enumerate the keys to copy."
        )
    if not dest_store.supports_writes:
        raise TypeError(
            f"{type(dest_store).__name__} does not support writes, "
            "so copy_store cannot copy into it."
        )
    dest_store._check_writable()

    source_prefix = _prefix(source_path)
    dest_prefix = _prefix(dest_path)
    prototype = default_buffer_prototype()
    result = _MutableCopyResult()

    # Enumerate the source exactly once. Some stores can only yield a single
    # batch of keys, and the pre-flight check below must see the same key set
    # that the copy loop iterates.
    source_keys = [key async for key in source_store.list_prefix(source_prefix)]

    planned: list[tuple[str, str]] = [
        (source_key, _remap(source_key, source_prefix, dest_prefix)) for source_key in source_keys
    ]

    if if_exists == "raise":
        conflicts = [dest_key for _, dest_key in planned if await dest_store.exists(dest_key)]
        if conflicts:
            result.existing.extend(conflicts)
            result.untouched.extend(
                dest_key for _, dest_key in planned if dest_key not in conflicts
            )
            raise CopyError(
                f"copy_store refused: {len(conflicts)} destination key(s) already exist: "
                f"{conflicts!r}",
                result.freeze(),
            )

    for index, (source_key, dest_key) in enumerate(planned):
        try:
            already_exists = await dest_store.exists(dest_key)
            if already_exists:
                result.existing.append(dest_key)
                if if_exists == "skip":
                    continue

            value = await source_store.get(source_key, prototype=prototype)
            if value is None:
                # The source key was observed during enumeration but has since
                # been deleted by another writer. Nothing is written.
                result.missing.append(dest_key)
                continue

            await dest_store.set(dest_key, value)
            result.copied.append(dest_key)
        except CopyError:
            raise
        except Exception as exc:
            remaining = [key for _, key in planned[index:]]
            result.untouched.extend(remaining)
            raise CopyError(
                f"copy_store failed at {dest_key!r} after writing "
                f"{len(result.copied)} key(s): {exc}",
                result.freeze(),
            ) from exc

    return result.freeze()


def _prefix(path: str) -> str:
    normalized = normalize_path(path)
    return f"{normalized}/" if normalized else ""


def _remap(source_key: str, source_prefix: str, dest_prefix: str) -> str:
    relative = source_key.removeprefix(source_prefix)
    return _join_paths([dest_prefix.rstrip("/"), relative])
