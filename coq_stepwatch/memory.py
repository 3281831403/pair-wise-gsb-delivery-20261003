"""Best-effort per-process working-set sampling without third-party deps.

The sampler runs in a background thread and records the highest working set
observed while a step executes.  On non-Windows hosts it falls back to
``/proc/<pid>/statm``; if neither source exists it simply reports ``None``.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def working_set_mb(pid: int) -> float | None:
    """Current resident/working-set size of ``pid`` in megabytes."""

    if sys.platform == "win32":
        return _windows_working_set_mb(pid)
    return _proc_working_set_mb(pid)


def _windows_working_set_mb(pid: int) -> float | None:
    try:
        psapi = ctypes.WinDLL("psapi.dll")
        kernel32 = ctypes.WinDLL("kernel32.dll")
        PROCESS_QUERY_INFORMATION = 0x0400
        PROCESS_VM_READ = 0x0010
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid
        )
        if not handle:
            return None
        try:
            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            ok = psapi.GetProcessMemoryInfo(
                handle, ctypes.byref(counters), counters.cb
            )
            if not ok:
                return None
            return counters.WorkingSetSize / (1024 * 1024)
        finally:
            kernel32.CloseHandle(handle)
    except (OSError, AttributeError):
        return None


def _proc_working_set_mb(pid: int) -> float | None:
    try:
        with open(f"/proc/{pid}/statm", encoding="ascii") as handle:
            resident_pages = int(handle.read().split()[1])
        page_size = 4096
        return resident_pages * page_size / (1024 * 1024)
    except (OSError, IndexError, ValueError):
        return None


class PeakMemorySampler:
    """Poll working set in the background and retain the maximum."""

    def __init__(self, pid: int, interval_s: float = 0.02) -> None:
        self._pid = pid
        self._interval_s = interval_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.peak_mb: float | None = None

    def __enter__(self) -> "PeakMemorySampler":
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            sample = working_set_mb(self._pid)
            if sample is not None:
                if self.peak_mb is None or sample > self.peak_mb:
                    self.peak_mb = sample
            self._stop.wait(self._interval_s)


def truncate_text(text: str, limit: int) -> str:
    """Bound stored goal/error text regardless of the source size."""

    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    marker = f"...[+{len(text) - limit} chars]"
    return text[: max(0, limit - len(marker))] + marker
