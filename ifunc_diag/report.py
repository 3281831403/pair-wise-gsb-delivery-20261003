#-------------------------------------------------------------------------------
# ifunc_diag/report.py
#
# Human-readable rendering. Every line that expresses a fact is tagged with its
# evidence class so a maintainer can immediately tell:
#   [ELF]   - derived from the static ELF file only,
#   [TRACE] - observed by the debugger during this run,
#   [INFER] - this tool's conclusion from combining the two.
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

from .compare import ImplementationVerdict, RunComparison, SymbolComparison
from .model import EvidenceKind, ResolveStatus, RunRecord, SymbolObservation

_STATUS_TEXT = {
    ResolveStatus.NOT_RESOLVED: 'NOT resolved yet (still on resolver trampoline)',
    ResolveStatus.RESOLVED: 'resolved - implementation entry confirmed by trace',
    ResolveStatus.INSUFFICIENT_TRACE: 'cannot confirm - insufficient trace sampling',
}

_VERDICT_TEXT = {
    ImplementationVerdict.SAME_IMPLEMENTATION: 'SAME implementation entered',
    ImplementationVerdict.DIFFERENT_IMPLEMENTATION: 'DIFFERENT implementations entered',
    ImplementationVerdict.UNCONFIRMED: 'UNCONFIRMED (trace not sufficient)',
}


def _hex_or_dash(value: int | None) -> str:
    return '-' if value is None else hex(value)


def _evidence_tag(kind: EvidenceKind) -> str:
    return {
        EvidenceKind.STATIC: '[ELF]  ',
        EvidenceKind.TRACE: '[TRACE]',
        EvidenceKind.DERIVED: '[INFER]',
    }[kind]


def render_run_report(record: RunRecord) -> str:
    lines: list[str] = []
    lines.append(f'=== Run {record.run_id}  cpu={record.cpu_label or "-"} ===')
    lines.append(f'{_evidence_tag(EvidenceKind.TRACE)} target: {record.target_path}')
    if record.argv:
        lines.append(f'{_evidence_tag(EvidenceKind.TRACE)} argv: {" ".join(record.argv)}')

    lines.append('')
    lines.append('Module map (this run only; addresses are not shared across runs):')
    if not record.modules:
        lines.append('  (no modules captured)')
    for module in record.modules:
        state = 'loaded' if module.loaded else 'UNLOADED'
        build_id = module.build_id or '-'
        lines.append(
            f'  {_evidence_tag(module.evidence)} {module.soname:<24} '
            f'{state:<8} span={hex(module.start_vaddr)}-{hex(module.end_vaddr)} '
            f'bias={hex(module.load_bias)} build-id={build_id}'
        )

    lines.append('')
    lines.append('Symbols of interest (an ordinary import is included as control):')
    for name in sorted(record.symbols):
        lines.extend(_render_symbol(record.symbols[name]))

    return '\n'.join(lines)


def _render_symbol(observation: SymbolObservation) -> list[str]:
    lines: list[str] = []
    addresses = observation.addresses
    static = observation.static

    is_ifunc = observation.is_ifunc_subject or bool(static and static.is_ifunc)
    kind = 'IFUNC' if is_ifunc else (
        'import' if (static and static.is_import) else 'symbol')
    lines.append(f'  - {observation.name} ({kind})')

    if static is not None:
        lines.append(
            f'      {_evidence_tag(EvidenceKind.STATIC)} type={static.symbol_type} '
            f'bind={static.bind} defined_here={static.defined_here} '
            f'import={static.is_import} ifunc={static.is_ifunc}'
        )
        lines.append(
            f'      {_evidence_tag(EvidenceKind.STATIC)} static_vaddr='
            f'{_hex_or_dash(static.static_vaddr)} resolver_vaddr='
            f'{_hex_or_dash(static.resolver_vaddr)} got_plt='
            f'{_hex_or_dash(static.got_plt_vaddr)} reloc={static.relocation_type or "-"}'
        )
    else:
        lines.append(
            f'      {_evidence_tag(EvidenceKind.DERIVED)} no static ELF evidence '
            'available; conclusions below rely on trace alone'
        )

    lines.append(
        f'      {_evidence_tag(EvidenceKind.TRACE)} pre-call trampoline='
        f'{_hex_or_dash(addresses.trampoline_vaddr)} '
        f'post-call target={_hex_or_dash(addresses.post_call_vaddr)} '
        f'debugger stop={_hex_or_dash(addresses.stop_vaddr)}'
    )

    lines.append(
        f'      {_evidence_tag(EvidenceKind.DERIVED)} status: '
        f'{_STATUS_TEXT[observation.status]}'
    )

    if observation.status is ResolveStatus.RESOLVED:
        lines.append(
            f'      {_evidence_tag(EvidenceKind.TRACE)} implementation -> '
            f'{observation.target_module_soname} '
            f'image+{_hex_or_dash(observation.target_file_offset)} '
            f'(static vaddr {_hex_or_dash(observation.target_static_vaddr)})'
        )
        if observation.target_insn_bytes:
            lines.append(
                f'      {_evidence_tag(EvidenceKind.TRACE)} first insn bytes: '
                f'{observation.target_insn_bytes}'
            )
        if observation.target_symbol_name:
            lines.append(
                f'      {_evidence_tag(EvidenceKind.TRACE)} target symbol: '
                f'{observation.target_symbol_name}'
            )
    if observation.return_value is not None:
        lines.append(
            f'      {_evidence_tag(EvidenceKind.TRACE)} return value: '
            f'{observation.return_value} (secondary evidence)'
        )
    for note in observation.notes:
        lines.append(f'      {_evidence_tag(EvidenceKind.DERIVED)} note: {note}')
    return lines


def render_comparison_report(comparison: RunComparison) -> str:
    lines: list[str] = []
    run_a = comparison.run_a
    run_b = comparison.run_b
    lines.append('=== IFUNC two-run comparison ===')
    lines.append(
        f'run A: {run_a.run_id} (cpu={run_a.cpu_label or "-"})   '
        f'run B: {run_b.run_id} (cpu={run_b.cpu_label or "-"})'
    )
    lines.append(
        f'overall: {_VERDICT_TEXT[comparison.overall_verdict]} '
        f'{_evidence_tag(EvidenceKind.DERIVED)}'
    )
    lines.append('')
    for item in comparison.symbols:
        lines.extend(_render_comparison(item))
    return '\n'.join(lines)


def _render_comparison(item: SymbolComparison) -> list[str]:
    lines: list[str] = []
    label = 'IFUNC' if item.is_ifunc else 'control import'
    lines.append(f'  - {item.symbol} ({label})')
    lines.append(
        f'      {_evidence_tag(EvidenceKind.DERIVED)} verdict: '
        f'{_VERDICT_TEXT[item.verdict]}'
    )
    lines.append(
        f'      {_evidence_tag(EvidenceKind.TRACE)} A status='
        f'{item.run_a_status.value}  B status={item.run_b_status.value}'
    )
    for tag, location in (('A', item.run_a_location), ('B', item.run_b_location)):
        if location is None:
            lines.append(
                f'      {_evidence_tag(EvidenceKind.TRACE)} run {tag} entry: '
                'not located (no resolved trace)'
            )
            continue
        soname, offset, insn = location
        lines.append(
            f'      {_evidence_tag(EvidenceKind.TRACE)} run {tag} entry: '
            f'{soname} image+{_hex_or_dash(offset)} insn={insn or "-"}'
        )
    if item.return_values[0] is not None or item.return_values[1] is not None:
        lines.append(
            f'      {_evidence_tag(EvidenceKind.TRACE)} return values A/B: '
            f'{item.return_values[0]} / {item.return_values[1]} '
            '(not used as the deciding signal)'
        )
    for reason in item.reasons:
        lines.append(f'      {_evidence_tag(EvidenceKind.DERIVED)} {reason}')
    return lines
