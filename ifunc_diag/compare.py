#-------------------------------------------------------------------------------
# ifunc_diag/compare.py
#
# Compares two RunRecords that came from the same benign test ELF under two
# different CPU-feature QEMU instances.
#
# The crucial rule (from the prompt) is that identical return values are not
# enough: two CPU feature sets may legitimately select different
# implementations that happen to compute the same result. Comparison therefore
# keys on *where execution entered the implementation* - image-relative offset
# plus the first instruction bytes - and only uses the return value as
# secondary, non-decisive context.
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Optional

from .model import ResolveStatus, RunRecord, SymbolObservation


class ImplementationVerdict(enum.Enum):
    SAME_IMPLEMENTATION = 'same_implementation'
    DIFFERENT_IMPLEMENTATION = 'different_implementation'
    UNCONFIRMED = 'unconfirmed'


@dataclass
class SymbolComparison:
    symbol: str
    is_ifunc: bool
    verdict: ImplementationVerdict
    run_a_status: ResolveStatus
    run_b_status: ResolveStatus
    run_a_location: Optional[tuple[Optional[str], Optional[int], Optional[str]]] = None
    run_b_location: Optional[tuple[Optional[str], Optional[int], Optional[str]]] = None
    return_values: tuple[Optional[int], Optional[int]] = (None, None)
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            'symbol': self.symbol,
            'is_ifunc': self.is_ifunc,
            'verdict': self.verdict.value,
            'run_a_status': self.run_a_status.value,
            'run_b_status': self.run_b_status.value,
            'run_a_location': self._location_to_dict(self.run_a_location),
            'run_b_location': self._location_to_dict(self.run_b_location),
            'return_values': list(self.return_values),
            'reasons': list(self.reasons),
        }

    @staticmethod
    def _location_to_dict(
        location: Optional[tuple[Optional[str], Optional[int], Optional[str]]],
    ) -> Optional[dict[str, object]]:
        if location is None:
            return None
        soname, offset, insn = location
        return {
            'soname': soname,
            'file_offset': None if offset is None else hex(offset),
            'insn_bytes': insn,
        }


@dataclass
class RunComparison:
    run_a: RunRecord
    run_b: RunRecord
    symbols: list[SymbolComparison]

    @property
    def overall_verdict(self) -> ImplementationVerdict:
        # Only symbols explicitly identified as the IFUNC subject (by static
        # STT_GNU_IFUNC evidence or the collector's marker) drive the overall
        # verdict; ordinary control imports never decide it.
        ifunc_verdicts = [
            item.verdict for item in self.symbols if item.is_ifunc
        ]
        if not ifunc_verdicts:
            return ImplementationVerdict.UNCONFIRMED
        if any(verdict is ImplementationVerdict.DIFFERENT_IMPLEMENTATION
               for verdict in ifunc_verdicts):
            return ImplementationVerdict.DIFFERENT_IMPLEMENTATION
        if all(verdict is ImplementationVerdict.SAME_IMPLEMENTATION
               for verdict in ifunc_verdicts):
            return ImplementationVerdict.SAME_IMPLEMENTATION
        return ImplementationVerdict.UNCONFIRMED


def _location_key(
    observation: SymbolObservation,
) -> Optional[tuple[Optional[str], Optional[int], Optional[str]]]:
    if observation.status is not ResolveStatus.RESOLVED:
        return None
    return (
        observation.target_module_soname,
        observation.target_file_offset,
        observation.target_insn_bytes,
    )


def compare_symbol(symbol: str, first: SymbolObservation,
                   second: SymbolObservation) -> SymbolComparison:
    is_ifunc = (
        first.is_ifunc_subject
        or second.is_ifunc_subject
        or bool(first.static and first.static.is_ifunc)
        or bool(second.static and second.static.is_ifunc)
    )
    reasons: list[str] = []
    location_a = _location_key(first)
    location_b = _location_key(second)

    if (first.status is not ResolveStatus.RESOLVED
            or second.status is not ResolveStatus.RESOLVED):
        verdict = ImplementationVerdict.UNCONFIRMED
        if first.status is not ResolveStatus.RESOLVED:
            reasons.append(
                f'run A did not resolve on trace ({first.status.value}); '
                'implementation entry cannot be compared'
            )
        if second.status is not ResolveStatus.RESOLVED:
            reasons.append(
                f'run B did not resolve on trace ({second.status.value}); '
                'implementation entry cannot be compared'
            )
        return SymbolComparison(
            symbol=symbol,
            is_ifunc=is_ifunc,
            verdict=verdict,
            run_a_status=first.status,
            run_b_status=second.status,
            run_a_location=location_a,
            run_b_location=location_b,
            return_values=(first.return_value, second.return_value),
            reasons=reasons,
        )

    # Both runs resolved. Compare the actual implementation entry position.
    # Offset inside the image and instruction bytes must agree; the runtime
    # virtual address is intentionally ignored because ASLR differs per run.
    offset_a = (location_a[0], location_a[1]) if location_a else None
    offset_b = (location_b[0], location_b[1]) if location_b else None
    insn_a = location_a[2] if location_a else None
    insn_b = location_b[2] if location_b else None

    same_offset = offset_a is not None and offset_a == offset_b
    same_insn = insn_a is not None and insn_a == insn_b

    if same_offset and same_insn:
        verdict = ImplementationVerdict.SAME_IMPLEMENTATION
        reasons.append(
            'both runs entered the same image-relative instruction '
            f'({location_a[0]}+{hex(location_a[1])}); '
            'first instruction bytes match'
        )
    elif same_offset and not same_insn:
        verdict = ImplementationVerdict.DIFFERENT_IMPLEMENTATION
        reasons.append(
            'same image-relative offset but different instruction bytes; '
            'the builds differ or the offset is coincidental'
        )
    else:
        verdict = ImplementationVerdict.DIFFERENT_IMPLEMENTATION
        reasons.append(
            'runs entered different image-relative instructions; CPU feature '
            'sets selected distinct implementations'
        )

    if first.return_value is not None and first.return_value == second.return_value:
        reasons.append(
            'return values match, but this is not used to decide the verdict '
            '(different implementations may return identical results)'
        )
    elif first.return_value is not None and second.return_value is not None:
        reasons.append('return values differ (secondary evidence only)')

    return SymbolComparison(
        symbol=symbol,
        is_ifunc=is_ifunc,
        verdict=verdict,
        run_a_status=first.status,
        run_b_status=second.status,
        run_a_location=location_a,
        run_b_location=location_b,
        return_values=(first.return_value, second.return_value),
        reasons=reasons,
    )


def compare_runs(first: RunRecord, second: RunRecord) -> RunComparison:
    names = sorted(set(first.symbols) | set(second.symbols))
    comparisons: list[SymbolComparison] = []
    for name in names:
        first_obs = first.symbols.get(name)
        second_obs = second.symbols.get(name)
        if first_obs is None or second_obs is None:
            present = first_obs or second_obs
            assert present is not None
            missing_status = ResolveStatus.INSUFFICIENT_TRACE
            comparisons.append(SymbolComparison(
                symbol=name,
                is_ifunc=(
                    present.is_ifunc_subject
                    or bool(present.static and present.static.is_ifunc)
                ),
                verdict=ImplementationVerdict.UNCONFIRMED,
                run_a_status=present.status if first_obs else missing_status,
                run_b_status=present.status if second_obs else missing_status,
                reasons=['symbol only sampled in one of the two runs'],
            ))
            continue
        comparisons.append(compare_symbol(name, first_obs, second_obs))
    return RunComparison(run_a=first, run_b=second, symbols=comparisons)
