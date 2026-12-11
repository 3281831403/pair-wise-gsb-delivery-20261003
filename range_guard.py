"""Top-level compatibility shim for the range guard implementation.

The canonical implementation lives in
:mod:`litedram.frontend.range_guard`; this module re-exports it so the
design is also importable as a standalone ``range_guard`` module.
"""

from litedram.frontend.range_guard import (  # noqa: F401
    RangeGuard,
    RangeChecker,
    AddressRangeGuard,
    DDRRangeGuard,
    RangeWindowGuard,
    BoundedRangeGuard,
    MemoryRangeGuard,
    RangeGate,
    RangeMemoryModel,
    LiteDRAMRangeGuard,
    CODE_OK,
    CODE_PARTIAL,
    CODE_REJECTED,
    REASON_HEAD_BELOW,
    REASON_TAIL_ABOVE,
    POLICY_REJECT,
    POLICY_PARTIAL,
)
