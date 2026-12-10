"""Overlap-safe updates for native degree-of-freedom windows.

NGSolve vector views share one native memory segment.  Updating several such
views independently can make a later correction read values already changed
by an earlier window.  The helpers in this module validate a complete batch
before writing and commit it in small address-ordered chunks.  Overlapping
regions therefore use the values supplied for the same committed round,
while disjoint windows take the usual direct buffer path.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

import numpy as np


DEFAULT_CHUNK_BYTES = 64 * 1024


class WindowUpdateError(RuntimeError):
    """Raised when a local-window update batch is invalid."""


@dataclass
class WindowUpdate:
    """One destination window and the values to commit into it.

    ``window`` may be an NGSolve vector/view, a NumPy array, a memoryview,
    or another buffer object exposing the one-dimensional DOF storage.
    ``values`` is an array-like with exactly the same logical order as
    ``window``.  ``transform`` is an optional chunk-wise pure correction;
    it is mainly useful when a caller wants the commit engine to evaluate
    a correction against the unchanged start-of-round chunks.
    """

    window: Any
    values: Any = None
    result: Any = None
    transform: Callable[..., Any] | None = None
    sources: Sequence[Any] | None = None
    name: str | None = None

    def __iter__(self):
        yield self.window
        yield self.values if self.values is not None else self.result


@dataclass(frozen=True)
class _Layout:
    array: np.ndarray
    ptr: int
    itemsize: int
    length: int
    stride: int
    min_addr: int
    max_end: int


@dataclass
class _PreparedRecord:
    index: int
    record: WindowUpdate
    destination: np.ndarray
    destination_layout: _Layout
    values_array: np.ndarray | None
    values_layout: _Layout | None
    source_arrays: list[np.ndarray]
    source_layouts: list[_Layout]


@dataclass
class _Cluster:
    indices: list[int]
    min_addr: int
    max_end: int


def _ceil_div(value: int, divisor: int) -> int:
    return -((-value) // divisor)


def _resolve_window_spec(window: Any, target: Any = None) -> Any:
    """Resolve compact range descriptors such as ``(start, stop)``."""
    if isinstance(window, (tuple, list)):
        if (
            len(window) == 2
            and all(isinstance(value, (int, np.integer)) for value in window)
            and target is not None
            and hasattr(target, "Range")
        ):
            return target.Range(int(window[0]), int(window[1]))

        if (
            len(window) == 3
            and hasattr(window[0], "Range")
            and all(isinstance(value, (int, np.integer)) for value in window[1:])
        ):
            return window[0].Range(int(window[1]), int(window[2]))

        if len(window) == 2 and hasattr(window[0], "Range"):
            range_spec = window[1]
            if isinstance(range_spec, slice) or hasattr(range_spec, "First"):
                return window[0][range_spec]

    return window


def as_window_array(window: Any, target: Any = None) -> np.ndarray:
    """Return a NumPy view for an NGSolve vector/view or buffer-like object."""
    resolved = _resolve_window_spec(window, target)
    if resolved is not window:
        return as_window_array(resolved)
    window = resolved

    if isinstance(window, np.ndarray):
        return window

    # GridFunction is not itself a vector, but its coefficient vector is the
    # native DOF storage used by local corrections.
    if hasattr(window, "vec") and not isinstance(window, (memoryview, np.generic)):
        window = window.vec

    if hasattr(window, "NumPy"):
        try:
            return np.asarray(window.NumPy())
        except Exception:
            pass

    try:
        return np.asarray(window)
    except Exception as exc:
        raise WindowUpdateError(
            f"cannot interpret {type(window).__name__!r} as a native vector window"
        ) from exc


def _layout(array: np.ndarray) -> _Layout:
    if array.ndim != 1:
        raise WindowUpdateError(
            "local DOF windows must be one-dimensional buffers; "
            f"got shape {array.shape}"
        )

    stride = int(array.strides[0])
    itemsize = int(array.dtype.itemsize)
    ptr = int(array.ctypes.data)
    length = int(array.shape[0])

    if length == 0:
        min_addr = ptr
        max_end = ptr
    elif stride >= 0:
        min_addr = ptr
        max_end = ptr + (length - 1) * stride + itemsize
    else:
        min_addr = ptr + (length - 1) * stride
        max_end = ptr + itemsize

    return _Layout(array, ptr, itemsize, length, stride, min_addr, max_end)


def _intervals_overlap(left: _Layout, right: _Layout) -> bool:
    return max(left.min_addr, right.min_addr) < min(left.max_end, right.max_end)


def _address_slice(layout: _Layout, start: int, end: int) -> slice | None:
    """Logical-index slice whose addressed elements fall in ``[start, end)``."""
    if layout.length == 0 or layout.stride == 0:
        return slice(0, layout.length) if layout.length else None

    ptr = layout.ptr
    stride = layout.stride
    length = layout.length

    if stride > 0:
        first = _ceil_div(start - ptr, stride)
        after_last = (end - 1 - ptr) // stride + 1
    else:
        step = -stride
        first = _ceil_div(ptr - end + 1, step)
        after_last = (ptr - start) // step + 1

    first = max(0, first)
    after_last = min(length, after_last)
    if first >= after_last:
        return None
    return slice(first, after_last)


def _is_buffer_like(obj: Any) -> bool:
    if isinstance(obj, (np.ndarray, memoryview)):
        return True
    return hasattr(obj, "__buffer__") or hasattr(obj, "NumPy") or hasattr(obj, "Range")


def _is_record_like(obj: Any) -> bool:
    if isinstance(obj, WindowUpdate):
        return True
    if isinstance(obj, dict):
        return any(key in obj for key in ("window", "view", "dst", "destination"))
    if isinstance(obj, (tuple, list)) and len(obj) == 2:
        window, values = obj
        return _is_buffer_like(window) and (
            isinstance(values, (np.ndarray, Sequence)) or callable(values)
        )
    return False


def _coerce_record(record: Any, index: int) -> WindowUpdate:
    if isinstance(record, WindowUpdate):
        if record.values is None and record.result is not None:
            record.values = record.result
        return record

    if isinstance(record, dict):
        window = record.get("window", record.get("view", record.get("dst", record.get("destination"))))
        if window is None:
            raise WindowUpdateError(f"update record {index} has no window")
        values = record.get("values", record.get("result", record.get("data", record.get("new_values"))))
        transform = record.get("transform", record.get("correction"))
        sources = record.get("sources")
        name = record.get("name")
        return WindowUpdate(window, values, transform=transform, sources=sources, name=name)

    if isinstance(record, (tuple, list)) and len(record) == 2:
        return WindowUpdate(record[0], record[1], name=f"record_{index}")

    raise WindowUpdateError(
        f"update record {index} must be WindowUpdate, a mapping, or a (window, values) pair"
    )


def _as_sequence(value: Any) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, np.ndarray) and value.ndim == 0:
        return [value]
    if isinstance(value, Sequence):
        return list(value)
    raise WindowUpdateError("expected a sequence of result arrays")


def _is_array_like(value: Any) -> bool:
    return (
        isinstance(value, (np.ndarray, memoryview))
        or hasattr(value, "__array__")
        or _is_buffer_like(value)
    )


def _is_native_target(value: Any) -> bool:
    return _is_buffer_like(value) and hasattr(value, "Range")


def _is_record_sequence(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) > 0
        and all(_is_record_like(record) for record in value)
    )


def _window_result_pairs(
    windows: Any,
    results: Any,
    correction: Callable[..., Any] | None = None,
) -> list[WindowUpdate]:
    if correction is not None:
        window_list = list(windows) if isinstance(windows, (list, tuple)) else [windows]
        return [WindowUpdate(window, transform=correction) for window in window_list]

    if callable(results):
        window_list = list(windows) if isinstance(windows, (list, tuple)) else [windows]
        return [WindowUpdate(window, transform=results) for window in window_list]

    window_list = list(windows) if isinstance(windows, (list, tuple)) else [windows]

    if isinstance(results, (list, tuple)) and len(results) == len(window_list):
        if all(_is_array_like(result) or isinstance(result, WindowUpdate) for result in results):
            result_list = list(results)
        elif len(window_list) == 1:
            result_list = [results]
        else:
            raise WindowUpdateError("number of result arrays does not match number of windows")
    elif results is None:
        raise WindowUpdateError("update_local_fields requires result values")
    else:
        if len(window_list) != 1:
            raise WindowUpdateError("number of result arrays does not match number of windows")
        result_list = [results]

    if len(window_list) != len(result_list):
        raise WindowUpdateError(
            f"got {len(window_list)} windows but {len(result_list)} results"
        )
    return [
        WindowUpdate(window, result, name=f"window_{index}")
        for index, (window, result) in enumerate(zip(window_list, result_list))
    ]


def prepare_records(
    records: Iterable[WindowUpdate], target: Any = None
) -> list[_PreparedRecord]:
    prepared: list[_PreparedRecord] = []
    for index, record in enumerate(records):
        destination = as_window_array(record.window, target)
        destination_layout = _layout(destination)

        values_array = None
        values_layout = None
        if record.values is not None:
            if callable(record.values):
                if record.transform is None:
                    record.transform = record.values
                record.values = None
            else:
                values_array = np.asarray(record.values)
                if values_array.shape != destination.shape:
                    raise WindowUpdateError(
                        f"record {index} ({record.name or 'unnamed'}): result shape "
                        f"{values_array.shape} does not match window shape {destination.shape}"
                    )
                values_layout = _layout(values_array)

        source_arrays: list[np.ndarray] = []
        source_layouts: list[_Layout] = []
        if record.transform is not None:
            source_objects = record.sources if record.sources is not None else [record.window]
            source_arrays = [as_window_array(source, target) for source in source_objects]
            for source_index, source in enumerate(source_arrays):
                if source.shape != destination.shape:
                    raise WindowUpdateError(
                        f"record {index} source {source_index} shape {source.shape} does not "
                        f"match destination shape {destination.shape}"
                    )
                source_layouts.append(_layout(source))

        if not destination.flags.writeable:
            raise WindowUpdateError(f"record {index}: destination window is read-only")

        prepared.append(
            _PreparedRecord(
                index=index,
                record=record,
                destination=destination,
                destination_layout=destination_layout,
                values_array=values_array,
                values_layout=values_layout,
                source_arrays=source_arrays,
                source_layouts=source_layouts,
            )
        )

    if not prepared:
        raise WindowUpdateError("no local-window updates were supplied")
    return prepared


def _build_clusters(prepared: Sequence[_PreparedRecord]) -> list[_Cluster]:
    ordered = sorted(
        range(len(prepared)),
        key=lambda i: (
            prepared[i].destination_layout.min_addr,
            prepared[i].destination_layout.max_end,
            i,
        ),
    )
    clusters: list[_Cluster] = []
    for record_index in ordered:
        layout = prepared[record_index].destination_layout
        if clusters and layout.min_addr < clusters[-1].max_end:
            cluster = clusters[-1]
            cluster.indices.append(record_index)
            cluster.max_end = max(cluster.max_end, layout.max_end)
            cluster.min_addr = min(cluster.min_addr, layout.min_addr)
        else:
            clusters.append(_Cluster([record_index], layout.min_addr, layout.max_end))

    for cluster in clusters:
        cluster.indices.sort()
    return clusters


def commit_prepared(
    prepared: Sequence[_PreparedRecord],
    *,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
    conflict: str = "last",
) -> int:
    """Commit prepared records using bounded address-ordered chunks."""
    if conflict not in ("last", "first"):
        raise WindowUpdateError(f"unsupported conflict policy {conflict!r}")

    clusters = _build_clusters(prepared)
    chunk_count = 0

    for cluster in clusters:
        destination_layouts = [prepared[i].destination_layout for i in cluster.indices]

        if (
            conflict == "last"
            and len(cluster.indices) == 1
        ):
            only = prepared[cluster.indices[0]]
            if only.record.transform is None and only.values_array is not None:
                aliases_destination = (
                    _intervals_overlap(only.values_layout, only.destination_layout)
                    or np.shares_memory(only.values_array, only.destination)
                )
                if not aliases_destination:
                    # The common disjoint fast path: one direct buffered copy.
                    only.destination[...] = only.values_array
                    chunk_count += 1
                    continue

        for chunk_start in range(cluster.min_addr, cluster.max_end, chunk_bytes):
            chunk_end = min(cluster.max_end, chunk_start + chunk_bytes)
            writes: list[tuple[np.ndarray, np.ndarray]] = []
            chunk_count += 1

            # Evaluate every record in this address chunk before any write.
            # This is the point that gives all overlapping corrections the
            # same start-of-round data for the addresses in the chunk.
            for record_index in cluster.indices:
                item = prepared[record_index]
                destination_slice = _address_slice(
                    item.destination_layout, chunk_start, chunk_end
                )
                if destination_slice is None:
                    continue

                destination_part = item.destination[destination_slice]

                if item.record.transform is not None:
                    source_parts = []
                    for source_array, source_layout in zip(
                        item.source_arrays, item.source_layouts
                    ):
                        source_slice = _address_slice(source_layout, chunk_start, chunk_end)
                        if source_slice is None:
                            source_slice = destination_slice
                        source_parts.append(source_array[source_slice])

                    output = np.asarray(item.record.transform(*source_parts))
                    if output.shape != destination_part.shape:
                        raise WindowUpdateError(
                            f"record {item.index}: transform returned shape {output.shape}, "
                            f"expected {destination_part.shape}"
                        )
                    if any(
                        np.shares_memory(output, prepared[i].destination)
                        for i in cluster.indices
                    ):
                        output = output.copy()
                    writes.append((destination_part, output))
                    continue

                assert item.values_array is not None and item.values_layout is not None
                source_part = item.values_array[destination_slice]
                aliases_destination = any(
                    _intervals_overlap(item.values_layout, layout)
                    for layout in destination_layouts
                ) or any(
                    np.shares_memory(source_part, prepared[i].destination)
                    for i in cluster.indices
                )
                if aliases_destination:
                    # The RHS is another view into the segment being committed.
                    # Capture this small chunk before the write phase changes it.
                    source_part = source_part.copy()
                writes.append((destination_part, source_part))

            # Apply the complete chunk in caller/record order.  Overlapping
            # destination records therefore have a deterministic last-writer
            # result for the default policy.
            for destination_part, output in writes:
                if conflict == "last":
                    destination_part[...] = output
                else:
                    # "first" is useful when a batch contains redundant copies
                    # of the same observation; only untouched destination
                    # elements are assigned.
                    current = destination_part
                    mask = ~np.isfinite(current) if np.issubdtype(current.dtype, np.floating) else None
                    if mask is None:
                        destination_part[...] = output
                    else:
                        destination_part[mask] = output[mask]

    return chunk_count


def update_local_fields(
    a: Any = None,
    b: Any = None,
    c: Any = None,
    *,
    windows: Sequence[Any] | None = None,
    results: Sequence[Any] | None = None,
    values: Sequence[Any] | None = None,
    updates: Sequence[Any] | None = None,
    target: Any = None,
    correction: Callable[..., Any] | None = None,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
    conflict: str = "last",
) -> int:
    """Atomically validate and commit a batch of overlapping local windows.

    Supported calls include::

        update_local_fields(windows, results)
        update_local_fields(vec, windows, results)
        update_local_fields(updates=[(window, result), ...])
        vec.update_local_fields(windows, results)

    Windows and results are aligned by position and use the current logical
    order of each native view.  Untouched indices outside every destination
    window are not modified.  The function returns the number of processed
    address chunks.
    """
    if chunk_bytes <= 0:
        raise WindowUpdateError("chunk_bytes must be positive")

    records: list[WindowUpdate] = []
    result_values = results if results is not None else values

    if updates is not None:
        records = [_coerce_record(record, i) for i, record in enumerate(updates)]
        if target is None and _is_native_target(a):
            target = a
    elif windows is not None:
        records = _window_result_pairs(windows, result_values, correction)
        if target is None and _is_native_target(a):
            target = a
    elif correction is not None and b is None and a is not None:
        records = _window_result_pairs(a, None, correction)
        if target is None and _is_native_target(a):
            target = a
    elif b is not None:
        if _is_native_target(a):
            target = a
            if c is not None:
                records = _window_result_pairs(b, c, correction)
            elif _is_record_sequence(b) or _is_record_like(b):
                record_sequence = b if isinstance(b, (list, tuple)) else [b]
                records = [_coerce_record(record, i) for i, record in enumerate(record_sequence)]
            elif callable(b):
                records = [WindowUpdate(a, transform=b)]
            else:
                records = _window_result_pairs(b, result_values, correction)
        else:
            records = _window_result_pairs(a, b, correction)
    elif _is_record_sequence(a):
        records = [_coerce_record(record, i) for i, record in enumerate(a)]
    elif _is_record_like(a):
        records = [_coerce_record(a, 0)]
    elif a is not None:
        raise WindowUpdateError(
            "unsupported update_local_fields arguments; use "
            "update_local_fields(windows, results) or update_local_fields(updates=...)"
        )
    else:
        raise WindowUpdateError("update_local_fields requires windows and results")

    prepared = prepare_records(records, target)
    return commit_prepared(prepared, chunk_bytes=chunk_bytes, conflict=conflict)


# Descriptive aliases used by callers that prefer the transaction vocabulary.
update_windows = update_local_fields
safe_update_windows = update_local_fields
apply_window_updates = update_local_fields
commit_window_updates = update_local_fields
safe_update = update_local_fields
update_local_windows = update_local_fields
update_overlapping_windows = update_local_fields
update_window_views = update_local_fields
apply_local_corrections = update_local_fields

def observe_windows(windows: Iterable[Any], *, copy: bool = True) -> list[np.ndarray]:
    """Return independent NumPy observations of native windows.

    With ``copy=True`` (the default), the returned arrays own their data and
    remain unchanged by a later update round.  Set ``copy=False`` only when
    a live view is explicitly wanted.
    """
    observations = []
    for window in windows:
        array = as_window_array(window)
        observations.append(array.copy() if copy else array)
    return observations


snapshot_windows = observe_windows
window_observations = observe_windows


class LocalFieldUpdater:
    """Collect window writes and commit them as one validated round."""

    def __init__(
        self,
        target: Any = None,
        *,
        chunk_bytes: int = DEFAULT_CHUNK_BYTES,
        conflict: str = "last",
    ):
        self.target = target
        self.chunk_bytes = chunk_bytes
        self.conflict = conflict
        self.records: list[WindowUpdate] = []
        self.committed = False

    def add(self, window: Any, values: Any = None, **kwargs: Any) -> "LocalFieldUpdater":
        if self.committed:
            raise WindowUpdateError("this LocalFieldUpdater has already committed")
        if values is None and "result" in kwargs:
            values = kwargs.pop("result")
        self.records.append(WindowUpdate(window, values, **kwargs))
        return self

    def update(self, window: Any, values: Any) -> "LocalFieldUpdater":
        return self.add(window, values)

    def observe(self, window: Any, *, copy: bool = True) -> np.ndarray:
        return observe_windows([window], copy=copy)[0]

    def commit(self) -> int:
        if self.committed:
            raise WindowUpdateError("this LocalFieldUpdater has already committed")
        count = update_local_fields(
            updates=self.records,
            target=self.target,
            chunk_bytes=self.chunk_bytes,
            conflict=self.conflict,
        )
        self.committed = True
        return count

    def __enter__(self) -> "LocalFieldUpdater":
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        if exc_type is None:
            self.commit()
        return False


@contextmanager
def local_field_transaction(
    target: Any = None,
    *,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
    conflict: str = "last",
):
    """Context manager that commits collected writes only if the body succeeds."""
    updater = LocalFieldUpdater(target, chunk_bytes=chunk_bytes, conflict=conflict)
    yield updater
    updater.commit()


WindowTransaction = LocalFieldUpdater
WindowUpdater = LocalFieldUpdater
SafeWindowUpdater = LocalFieldUpdater
LocalWindowUpdater = LocalFieldUpdater
WindowUpdateManager = LocalFieldUpdater


def install_local_window_update_methods() -> None:
    """Attach the primary helper to the native vector classes in the overlay."""

    def method(self: Any, *args: Any, **kwargs: Any) -> int:
        return update_local_fields(self, *args, **kwargs)

    method_names = (
        "update_local_fields",
        "update_windows",
        "safe_update_windows",
        "commit_window_updates",
        "update_local_windows",
        "update_overlapping_windows",
        "update_window_views",
        "safe_update",
        "UpdateLocalFields",
        "UpdateLocalWindows",
        "UpdateWindows",
        "SafeUpdateWindows",
        "CommitWindowUpdates",
        "SafeUpdate",
    )

    classes: list[type] = []
    try:
        from ngsolve.la import BaseVector

        classes.append(BaseVector)
    except ImportError:
        pass

    try:
        from ngsolve.bla import (
            FlatVectorC,
            FlatVectorD,
            SliceVectorC,
            SliceVectorD,
            VectorC,
            VectorD,
        )

        classes.extend([VectorD, FlatVectorD, SliceVectorD, VectorC, FlatVectorC, SliceVectorC])
    except ImportError:
        pass

    try:
        from ngsolve.comp import GridFunction

        def gridfunction_method(self: Any, *args: Any, **kwargs: Any) -> int:
            return update_local_fields(self.vec, *args, **kwargs)

        GridFunction.update_local_fields = gridfunction_method  # type: ignore[attr-defined]
        GridFunction.update_windows = gridfunction_method  # type: ignore[attr-defined]
        GridFunction.safe_update_windows = gridfunction_method  # type: ignore[attr-defined]
        for name in method_names:
            if not hasattr(GridFunction, name):
                setattr(GridFunction, name, gridfunction_method)
    except ImportError:
        pass

    for cls in classes:
        for name in method_names:
            if not hasattr(cls, name):
                setattr(cls, name, method)

    try:
        import ngsolve

        for module_name in ("bla", "la", "comp"):
            module = getattr(ngsolve, module_name, None)
            if module is None:
                continue
            for name in ("update_local_fields", "update_windows", "safe_update_windows"):
                if not hasattr(module, name):
                    setattr(module, name, update_local_fields)
            for name in ("UpdateLocalFields", "UpdateWindows", "SafeUpdateWindows"):
                if not hasattr(module, name):
                    setattr(module, name, update_local_fields)
    except Exception:
        # Method installation is optional in unusual import/bootstrap contexts.
        pass
