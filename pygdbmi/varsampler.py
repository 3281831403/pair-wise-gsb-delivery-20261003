"""Sample per-thread, per-frame variable changes across stops.

This module builds on :class:`~pygdbmi.gdbcontroller.GdbController` and GDB
variable objects (``-var-create`` / ``-var-update`` / ``-var-delete``) to
give a sampling caller an explicit, per-stop view of the variables of a
chosen thread and frame.

Rationale: when several threads walk through the same recursive function,
a variable name plus a frame level does not identify a unique object. GDB
variable objects created with the ``*`` frame specifier stay bound to the
exact thread and frame in which they were created, so this module keys its
bookkeeping on the sampled frame identity (function and stack pointer)
rather than on the frame number. After a frame returns, GDB may only
report ``in_scope="false"`` for its variable objects, and some objects
have no new value to read at all. :class:`VarStatus` makes those outcomes
explicit instead of silently reusing stale values. The last confirmed
value of a vanished object stays available as a read-only
:class:`Snapshot` and is never reported as a new live value.
"""

import logging
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Deque, Dict, List, Optional, Tuple

from pygdbmi.gdbcontroller import GdbController


__all__ = [
    "VarSampler",
    "VarSamplerError",
    "VarStatus",
    "VarChange",
    "Snapshot",
    "StopPoint",
    "SampleResult",
]

logger = logging.getLogger(__name__)

#: How many registers are captured per sample when no explicit
#: ``register_names`` list is passed to :class:`VarSampler`. On x86-64 the
#: first 17 registers are the general purpose ones plus the program counter.
DEFAULT_REGISTER_COUNT = 17


class VarSamplerError(RuntimeError):
    """Raised when a sampling operation cannot be carried out."""

    pass


class VarStatus(Enum):
    """Outcome of sampling one object at one stop."""

    NEW = "new"  #: first live read of this object
    CHANGED = "changed"  #: live object, value differs from the previous stop
    UNCHANGED = "unchanged"  #: live object, value identical to the previous stop
    NO_VALUE = "no_value"  #: object exists but GDB cannot produce a value now
    OUT_OF_SCOPE = "out_of_scope"  #: object is gone (frame returned / left scope)


@dataclass(frozen=True)
class Snapshot:
    """Last confirmed read of an object. Read-only history, not a live value."""

    stop_seq: int
    value: str
    type: str


@dataclass(frozen=True)
class StopPoint:
    """Identifies one actual stop of the inferior."""

    seq: int
    thread_id: str
    func: str
    addr: str
    file: Optional[str]
    line: Optional[str]


@dataclass(frozen=True)
class VarChange:
    """One object's sampling outcome within a :class:`SampleResult`."""

    object_id: Optional[str]  # stable id of the live object, None if none exists
    name: str  # source expression, e.g. a local variable name
    status: VarStatus
    value: Optional[str]  # live value; only set for NEW/CHANGED/UNCHANGED
    type: Optional[str]
    snapshot: Optional[Snapshot]  # last confirmed read (read-only history)


@dataclass(frozen=True)
class SampleResult:
    """Variables and registers of one thread/frame, attributed to one stop."""

    stop: StopPoint
    thread_id: str
    frame_level: int
    frame: Dict  # frame description reported by GDB at sample time
    registers: Dict[str, str]
    vars: List[VarChange]  # entries for the sampled frame
    concluded: List[VarChange]  # objects of this thread found vanished at this stop


@dataclass
class _TrackedVar:
    object_id: str
    thread_id: str
    frame_key: Tuple[str, str]  # (func, stack pointer) of the owning frame
    expr: str
    type: str
    last_value: str
    last_stop_seq: int


class VarSampler:
    """Sample variable changes of selected threads/frames across stops.

    Args:
        gdb: A :class:`GdbController` with a loaded, stopped inferior.
        max_results: How many recent :class:`SampleResult` objects are kept.
        max_concluded: How many concluded (vanished) object records are kept.
        max_live_varobjs: Upper bound of live GDB variable objects; the
            oldest are evicted and deleted in GDB when the bound is exceeded.
        register_names: Registers to capture per sample. ``None`` captures
            the first ``DEFAULT_REGISTER_COUNT`` named registers.
    """

    def __init__(
        self,
        gdb: GdbController,
        *,
        max_results: int = 8,
        max_concluded: int = 32,
        max_live_varobjs: int = 64,
        register_names: Optional[List[str]] = None,
    ) -> None:
        self._gdb = gdb
        self.max_results = max_results
        self.max_concluded = max_concluded
        self.max_live_varobjs = max_live_varobjs
        self._register_names = register_names
        self._register_indices: Optional[List[Tuple[int, str]]] = None
        self._stop_seq = 0
        self._stop: Optional[StopPoint] = None
        self._counter = 0
        self._live: Dict[str, _TrackedVar] = {}
        self._live_by_key: Dict[Tuple[str, Tuple[str, str], str], str] = {}
        self._results: Deque[SampleResult] = deque(maxlen=max_results)
        self._concluded: Deque[VarChange] = deque(maxlen=max_concluded)

    @property
    def current_stop(self) -> Optional[StopPoint]:
        """The stop most recently recorded with :meth:`notify_stopped`."""
        return self._stop

    def notify_stopped(self, responses: List[Dict]) -> StopPoint:
        """Record a new stop from gdb responses containing a ``*stopped`` record.

        Every later :meth:`sample` call is attributed to this stop until the
        next call to :meth:`notify_stopped`.
        """
        stopped = None
        for resp in responses:
            if resp.get("type") == "notify" and resp.get("message") == "stopped":
                stopped = resp.get("payload") or {}
        if stopped is None:
            raise VarSamplerError("no *stopped record found in gdb responses")
        self._stop_seq += 1
        frame = stopped.get("frame") or {}
        self._stop = StopPoint(
            seq=self._stop_seq,
            thread_id=str(stopped.get("thread-id", "")),
            func=frame.get("func", ""),
            addr=frame.get("addr", ""),
            file=frame.get("file"),
            line=frame.get("line"),
        )
        return self._stop

    def sample(
        self,
        thread_id: str,
        frame_level: int = 0,
        expressions: Optional[List[str]] = None,
    ) -> SampleResult:
        """Sample variables and registers of ``thread_id`` at ``frame_level``.

        The result is attributed to the stop most recently recorded with
        :meth:`notify_stopped`. Objects of this thread whose frame is gone
        are concluded (``VarStatus.OUT_OF_SCOPE``) and deleted in GDB; their
        last confirmed value is kept as a read-only snapshot. The previously
        selected thread and frame are restored before returning, so sampling
        one frame never disturbs another call.
        """
        if self._stop is None:
            raise VarSamplerError("no stop recorded; call notify_stopped() first")
        thread_id = str(thread_id)
        frame_level = int(frame_level)
        saved_thread, saved_level = self._get_selection()
        try:
            self._mi_checked("-thread-select %s" % thread_id)
            self._mi_checked("-stack-select-frame %d" % frame_level)
            frame = self._frame_info()
            sp = self._evaluate("$sp") or ""
            frame_key = (frame.get("func", ""), sp)
            registers = self._read_registers()
            if expressions is None:
                expressions = self._list_variable_names()
            changed, concluded = self._update_thread_objects(thread_id)
            var_changes = [
                self._sample_expression(thread_id, frame_key, expr, changed)
                for expr in expressions
            ]
            result = SampleResult(
                stop=self._stop,
                thread_id=thread_id,
                frame_level=frame_level,
                frame=frame,
                registers=registers,
                vars=var_changes,
                concluded=concluded,
            )
            self._results.append(result)
            self._enforce_live_cap()
            return result
        finally:
            self._restore_selection(saved_thread, saved_level)

    def get_result(self, stop_seq: int) -> Optional[SampleResult]:
        """Return a retained earlier sample by its stop sequence number."""
        for result in self._results:
            if result.stop.seq == stop_seq:
                return result
        return None

    def snapshot_of(self, object_id: str) -> Optional[Snapshot]:
        """Return the last confirmed read of an object, live or concluded.

        This is read-only history: for a concluded object it is the value at
        the stop where it was last readable, never a new live value.
        """
        obj = self._live.get(object_id)
        if obj is not None:
            return Snapshot(obj.last_stop_seq, obj.last_value, obj.type)
        for change in self._concluded:
            if change.object_id == object_id:
                return change.snapshot
        return None

    def stats(self) -> Dict[str, int]:
        """Bookkeeping sizes, to verify target- and python-side state is bounded."""
        return {
            "stop_seq": self._stop_seq,
            "live_varobjs": len(self._live),
            "results_retained": len(self._results),
            "concluded_retained": len(self._concluded),
        }

    def close(self) -> None:
        """Delete all live GDB variable objects and clear local state."""
        for object_id in list(self._live):
            self._mi("-var-delete %s" % object_id)
        self._live.clear()
        self._live_by_key.clear()

    def _mi(self, cmd: str) -> Tuple[bool, Optional[Dict]]:
        responses = self._gdb.write(cmd)
        for resp in responses:
            if resp.get("type") == "result":
                return resp.get("message") == "done", resp.get("payload")
        return False, None

    def _mi_checked(self, cmd: str) -> Dict:
        ok, payload = self._mi(cmd)
        if not ok:
            raise VarSamplerError("gdb command failed: %s (%s)" % (cmd, payload))
        return payload or {}

    def _get_selection(self) -> Tuple[str, int]:
        payload = self._mi_checked("-thread-info")
        thread_id = str(payload.get("current-thread-id", ""))
        level = 0
        try:
            frame = self._mi_checked("-stack-info-frame").get("frame") or {}
            level = int(frame.get("level", 0))
        except VarSamplerError:
            pass
        return thread_id, level

    def _restore_selection(self, thread_id: str, level: int) -> None:
        try:
            if thread_id:
                self._mi_checked("-thread-select %s" % thread_id)
            self._mi_checked("-stack-select-frame %d" % level)
        except VarSamplerError:
            logger.debug("could not restore thread/frame selection", exc_info=True)

    def _frame_info(self) -> Dict:
        return dict(self._mi_checked("-stack-info-frame").get("frame") or {})

    def _evaluate(self, expr: str) -> Optional[str]:
        ok, payload = self._mi('-data-evaluate-expression "%s"' % expr)
        if not ok or not isinstance(payload, dict):
            return None
        return payload.get("value")

    def _list_variable_names(self) -> List[str]:
        payload = self._mi_checked("-stack-list-variables 0")
        return [v["name"] for v in payload.get("variables", []) if "name" in v]

    def _read_registers(self) -> Dict[str, str]:
        if self._register_indices is None:
            payload = self._mi_checked("-data-list-register-names")
            names = payload.get("register-names", [])
            if self._register_names is not None:
                self._register_indices = [
                    (names.index(n), n) for n in self._register_names if n in names
                ]
            else:
                self._register_indices = [
                    (i, n) for i, n in enumerate(names) if n
                ][:DEFAULT_REGISTER_COUNT]
        indices = self._register_indices
        if not indices:
            return {}
        cmd = "-data-list-register-values x " + " ".join(str(i) for i, _ in indices)
        payload = self._mi_checked(cmd)
        by_number = {}
        for entry in payload.get("register-values", []):
            by_number[int(entry["number"])] = entry.get("value", "")
        return {name: by_number.get(i, "") for i, name in indices}

    def _update_thread_objects(
        self, thread_id: str
    ) -> Tuple[Dict[str, Dict], List[VarChange]]:
        changed: Dict[str, Dict] = {}
        concluded: List[VarChange] = []
        for obj in list(self._live.values()):
            if obj.thread_id != thread_id:
                continue
            ok, payload = self._mi("-var-update --all-values %s" % obj.object_id)
            if not ok:
                concluded.append(self._conclude(obj))
                continue
            entry = None
            for item in (payload or {}).get("changelist", []):
                if item.get("name") == obj.object_id:
                    entry = item
                    break
            if entry is None:
                continue  # not in the changelist: unchanged
            if entry.get("in_scope") == "false" or entry.get("type_changed") == "true":
                concluded.append(self._conclude(obj))
            elif "value" in entry:
                obj.last_value = entry["value"]
                obj.last_stop_seq = self._stop_seq
                changed[obj.object_id] = entry
        return changed, concluded

    def _conclude(self, obj: _TrackedVar) -> VarChange:
        self._live.pop(obj.object_id, None)
        key = (obj.thread_id, obj.frame_key, obj.expr)
        if self._live_by_key.get(key) == obj.object_id:
            del self._live_by_key[key]
        ok, _ = self._mi("-var-delete %s" % obj.object_id)
        if not ok:
            logger.debug("could not delete varobj %s", obj.object_id)
        change = VarChange(
            object_id=obj.object_id,
            name=obj.expr,
            status=VarStatus.OUT_OF_SCOPE,
            value=None,
            type=obj.type,
            snapshot=Snapshot(obj.last_stop_seq, obj.last_value, obj.type),
        )
        self._concluded.append(change)
        return change

    def _sample_expression(
        self,
        thread_id: str,
        frame_key: Tuple[str, str],
        expr: str,
        changed: Dict[str, Dict],
    ) -> VarChange:
        key = (thread_id, frame_key, expr)
        object_id = self._live_by_key.get(key)
        obj = self._live.get(object_id) if object_id is not None else None
        if obj is None:
            return self._create_object(thread_id, frame_key, expr)
        entry = changed.get(obj.object_id)
        if entry is not None and "value" in entry:
            status = VarStatus.CHANGED
            value: Optional[str] = entry["value"]
        else:
            value = self._read_value(obj)
            if value is None:
                status = VarStatus.NO_VALUE
            elif value != obj.last_value:
                obj.last_value = value
                obj.last_stop_seq = self._stop_seq
                status = VarStatus.CHANGED
            else:
                status = VarStatus.UNCHANGED
        snapshot = Snapshot(obj.last_stop_seq, obj.last_value, obj.type)
        return VarChange(
            obj.object_id,
            expr,
            status,
            value if status is not VarStatus.NO_VALUE else None,
            obj.type,
            snapshot,
        )

    def _read_value(self, obj: _TrackedVar) -> Optional[str]:
        ok, payload = self._mi("-var-evaluate-expression %s" % obj.object_id)
        if not ok or not isinstance(payload, dict):
            return None
        value = payload.get("value")
        return value if value else None

    def _create_object(
        self, thread_id: str, frame_key: Tuple[str, str], expr: str
    ) -> VarChange:
        self._counter += 1
        object_id = "vsampler_%d" % self._counter
        ok, payload = self._mi("-var-create %s * %s" % (object_id, expr))
        if not ok or not isinstance(payload, dict):
            return VarChange(None, expr, VarStatus.NO_VALUE, None, None, None)
        value = payload.get("value", "")
        vtype = payload.get("type", "")
        obj = _TrackedVar(
            object_id, thread_id, frame_key, expr, vtype, value, self._stop_seq
        )
        self._live[object_id] = obj
        self._live_by_key[(thread_id, frame_key, expr)] = object_id
        snapshot = Snapshot(self._stop_seq, value, vtype)
        return VarChange(object_id, expr, VarStatus.NEW, value, vtype, snapshot)

    def _enforce_live_cap(self) -> None:
        while len(self._live) > self.max_live_varobjs:
            oldest_id = next(iter(self._live))
            obj = self._live.pop(oldest_id)
            key = (obj.thread_id, obj.frame_key, obj.expr)
            if self._live_by_key.get(key) == oldest_id:
                del self._live_by_key[key]
            self._mi("-var-delete %s" % oldest_id)