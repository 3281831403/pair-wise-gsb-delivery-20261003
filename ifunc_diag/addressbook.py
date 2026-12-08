#-------------------------------------------------------------------------------
# ifunc_diag/addressbook.py
#
# Maps runtime virtual addresses to a shared object and to a stable position
# inside that object's image, for exactly one process run.
#
# Two safety rules live here:
#
# 1. Run isolation. An AddressBook is constructed from one RunRecord and only
#    answers for that run's address space. A numeric address is never borrowed
#    from a different run, even when the value happens to be identical.
#
# 2. No back-filling after unload. When a module is unloaded its mapping is
#    retired. Resolving an address afterwards must not silently match a stale
#    (or another run's) mapping; it returns an UNLOADED result so the report
#    can state honestly that the image is gone.
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Optional

from .model import ModuleInfo


class AddressState(enum.Enum):
    MAPPED = 'mapped'
    UNLOADED = 'unloaded'
    UNKNOWN = 'unknown'


@dataclass(frozen=True)
class AddressResolution:
    """Result of locating one runtime address within this run."""

    state: AddressState
    module: Optional[ModuleInfo]
    file_offset: Optional[int]
    static_vaddr: Optional[int]

    @property
    def is_usable(self) -> bool:
        """True only when the mapping was still live at resolution time."""
        return self.state is AddressState.MAPPED and self.module is not None


class AddressBook:
    """Per-run index over the module map captured by the debugger."""

    def __init__(self, modules: list[ModuleInfo]):
        self._live: list[ModuleInfo] = []
        # Retired modules keep their recorded span purely so we can tell the
        # difference between "this used to be mapped and was unloaded" and
        # "we never saw anything at this address".
        self._retired: list[ModuleInfo] = []
        for module in modules:
            (self._live if module.loaded else self._retired).append(module)

    @classmethod
    def from_run(cls, run) -> 'AddressBook':
        return cls(list(run.modules))

    def resolve(self, address: Optional[int]) -> AddressResolution:
        if address is None:
            return AddressResolution(AddressState.UNKNOWN, None, None, None)

        for module in self._live:
            if module.contains(address):
                return self._mapped(module, address)

        # Only after every live mapping fails to match do we consult retired
        # spans. We never promote a retired module back to "mapped".
        for module in self._retired:
            if module.start_vaddr <= address < module.end_vaddr:
                return AddressResolution(AddressState.UNLOADED, module, None, None)

        return AddressResolution(AddressState.UNKNOWN, None, None, None)

    def mark_unloaded(self, soname: str) -> None:
        """Retire every live mapping belonging to ``soname``."""
        remaining: list[ModuleInfo] = []
        for module in self._live:
            if module.soname == soname:
                self._retired.append(
                    ModuleInfo(
                        soname=module.soname,
                        path=module.path,
                        build_id=module.build_id,
                        load_bias=module.load_bias,
                        vaddr_base=module.vaddr_base,
                        start_vaddr=module.start_vaddr,
                        end_vaddr=module.end_vaddr,
                        loaded=False,
                        evidence=module.evidence,
                    )
                )
            else:
                remaining.append(module)
        self._live = remaining

    def _mapped(self, module: ModuleInfo, address: int) -> AddressResolution:
        # Runtime vaddr -> image-relative file offset and to the vaddr the same
        # instruction has in the ELF on disk, so the report points at a stable
        # place in the actual image rather than a slide-dependent runtime value.
        static_vaddr = address - module.load_bias
        file_offset = static_vaddr - module.vaddr_base
        return AddressResolution(
            AddressState.MAPPED, module, file_offset, static_vaddr
        )

    def live_modules(self) -> list[ModuleInfo]:
        return list(self._live)
