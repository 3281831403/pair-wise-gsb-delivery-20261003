"""Branch-aware analysis of LeanInteract REPL InfoTree traces.

The analyzer turns the raw REPL JSON (``infotree="full"`` plus
``allTactics`` and ``declarations``) into :class:`TraceReport` objects that
explicitly separate:

* steps on the committed branch that actually built the final proof;
* observations that only occurred inside rolled-back ``first`` arms;
* combinator / macro glue nodes;
* macro-generated steps that share synthetic positions and must not be
  collapsed into adjacent successful steps.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from .model import (
    BatchTraceReport,
    BranchRecord,
    FactReference,
    Range,
    SameNameResolution,
    StepRecord,
    TraceReport,
    COMBINATOR_KINDS,
    STRUCTURAL_TACTIC_KINDS,
)

TACTIC_SEQ_KIND = "Lean.Parser.Tactic.tacticSeq"
THEOREM_HEADER_RE = re.compile(r"^theorem\s+([A-Za-z_][A-Za-z0-9_']*)")
HAVE_NAME_RE_TEMPLATE = r"\bhave\s+{name}\s*:"
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_']*(?:\.[A-Za-z_][A-Za-z0-9_']*)*")


def strip_hash_commands(code: str) -> str:
    """Remove top-level `#` commands (e.g. `#print axioms`) before REPL use.

    The bundled REPL frontend in this environment does not accept `#`-command
    input in a batch; the standalone `lean` compilation still checks the full
    file including `#print axioms`.
    """
    kept = []
    for line in code.splitlines():
        if line.lstrip().startswith("#"):
            continue
        kept.append(line)
    return "\n".join(kept) + ("\n" if code.endswith("\n") else "")


def normalize_goal(goal: str) -> str:
    return re.sub(r"\s+", " ", goal).strip()


def goal_effect(before: list[str], after: list[str]) -> str:
    b = [normalize_goal(g) for g in before]
    a = [normalize_goal(g) for g in after]
    if b and not a:
        return "closed"
    if len(a) > len(b):
        return "split"
    if len(a) < len(b):
        return "advanced"
    if b == a:
        return "unchanged"
    return "advanced"


def merge_observations(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge observations coming from different channels.

    Events with an independent original position are merged by
    ``(position, text)``. Events whose position is synthetic or missing are
    never merged: macro-expanded adjacent steps can legitimately share one
    synthetic range, and collapsing them would misjudge distinct successful
    steps as duplicates.
    """
    merged: list[dict[str, Any]] = []
    index: dict[Any, int] = {}
    for event in events:
        pos = event.get("pos") or {}
        start = (pos.get("line"), pos.get("column")) if isinstance(pos, dict) else None
        independent = (
            not event.get("synthetic", False)
            and start is not None
            and start != (0, 0)
            and bool(event.get("text"))
        )
        merge_key: Any
        if independent:
            key = (start, normalize_goal(str(event.get("text", "")))[:120])
            merge_key = key
            if merge_key in index:
                target = merged[index[merge_key]]
                channels = set(target.get("channels", []))
                channels.add(event.get("channel", "unknown"))
                target["channels"] = sorted(channels)
                target.setdefault("extra_ids", []).append(event.get("id"))
                continue
        else:
            merge_key = ("synthetic-event", id(event))
        item = dict(event)
        item.setdefault("channels", [event.get("channel", "unknown")])
        if not independent:
            item["position_ambiguous"] = True
        index[merge_key] = len(merged)
        merged.append(item)
    return merged


@dataclass
class _TacEntry:
    path: tuple[int, ...]
    node: dict[str, Any]
    ancestor_kinds: frozenset[str]

    @property
    def info(self) -> dict[str, Any]:
        return self.node.get("node") or {}

    @property
    def stx(self) -> dict[str, Any]:
        return self.info.get("stx") or {}

    @property
    def tactic_name(self) -> str | None:
        return self.info.get("name")

    @property
    def range(self) -> Range | None:
        return Range.from_dict(self.stx.get("range"))


def _walk_tree(root: dict[str, Any]) -> Iterable[tuple[tuple[int, ...], dict[str, Any], frozenset[str]]]:
    """Yield ``(path, node, ancestor_kinds)`` in DFS preorder."""
    stack: list[tuple[tuple[int, ...], dict[str, Any], frozenset[str]]] = [((), root, frozenset())]
    while stack:
        path, node, ancestors = stack.pop()
        yield path, node, ancestors
        kind = node.get("kind")
        child_ancestors = ancestors | ({kind} if kind else set())
        children = node.get("children") or []
        for idx in range(len(children) - 1, -1, -1):
            stack.append((path + (idx,), children[idx], child_ancestors))


def _theorem_roots(raw: dict[str, Any]) -> list[tuple[int, dict[str, Any], str]]:
    roots = []
    theorem_by_start: dict[tuple[int, int], str] = {}
    for decl in raw.get("declarations") or []:
        if not isinstance(decl, dict) or decl.get("kind") != "theorem":
            continue
        rng = decl.get("range") or {}
        start = rng.get("start") or {}
        if isinstance(start, dict):
            theorem_by_start[(int(start.get("line", 0)), int(start.get("column", 0)))] = decl.get("name") or ""
    for root_index, root in enumerate(raw.get("infotree") or []):
        if not isinstance(root, dict) or root.get("kind") != "CommandInfo":
            continue
        node = root.get("node") or {}
        stx = node.get("stx") or {}
        pp = stx.get("pp") or ""
        rng = stx.get("range") or {}
        start = rng.get("start") or {}
        start_key = (int(start.get("line", 0)), int(start.get("column", 0))) if isinstance(start, dict) else None
        name = theorem_by_start.get(start_key) if start_key else None
        if name:
            roots.append((root_index, root, name))
            continue
        match = re.search(r"(?m)^\s*theorem\s+([A-Za-z_][A-Za-z0-9_']*)", pp)
        if match:
            roots.append((root_index, root, match.group(1)))
    return roots


def _parse_source_arms(code: str, combinator_range: Range | None, end_range: Range | None) -> list[dict[str, Any]]:
    """Parse ``| arm`` markers of the outermost `first` in a theorem source."""
    lines = code.splitlines()
    if combinator_range is None or combinator_range.start is None:
        return []
    first_line = combinator_range.start.line
    first_col = combinator_range.start.column
    end_line = end_range.finish.line if end_range and end_range.finish else len(lines)
    markers: list[dict[str, Any]] = []
    for line_no in range(first_line, min(end_line, len(lines)) + 1):
        line = lines[line_no - 1]
        match = re.match(r"^(\s*)\|(.*)$", line)
        if not match:
            continue
        pipe_col = len(match.group(1))
        if pipe_col != first_col:
            continue
        remainder = match.group(2)
        body = remainder.lstrip()
        body_col = pipe_col + 1 + (len(remainder) - len(remainder.lstrip()))
        markers.append(
            {
                "arm_index": len(markers),
                "marker_line": line_no,
                "marker_column": pipe_col,
                "body_start_line": line_no if body else line_no + 1,
                "body_start_column": body_col if body else 0,
                "first_body_line": body,
            }
        )
    arms = []
    for i, marker in enumerate(markers):
        next_marker_line = markers[i + 1]["marker_line"] if i + 1 < len(markers) else end_line + 1
        block_lines = lines[marker["marker_line"] - 1 : next_marker_line - 1]
        first = block_lines[0] if block_lines else ""
        after_pipe = re.sub(r"^\s*\|\s?", "", first)
        body_lines = [after_pipe] if after_pipe.strip() else []
        body_lines.extend(block_lines[1:])
        text = "\n".join(body_lines).strip("\n")
        arms.append(
            {
                "arm_index": marker["arm_index"],
                "marker_line": marker["marker_line"],
                "marker_column": marker["marker_column"],
                "body_start_line": marker["body_start_line"],
                "body_start_column": marker["body_start_column"],
                "start_line": marker["marker_line"],
                "end_line": next_marker_line - 1,
                "text": text,
                "block_text": "\n".join(block_lines),
                "source_range": {
                    "start": {"line": marker["marker_line"], "column": marker["marker_column"]},
                    "finish": {"line": next_marker_line - 1, "column": 0},
                    "synthetic": False,
                },
            }
        )
    return arms


def extract_theorem_signature(code: str, theorem: str) -> str | None:
    """Return the header text between `theorem <name>` and `:=`."""
    prefix = f"theorem {theorem}"
    for line in code.splitlines():
        if line.startswith(prefix) or re.match(rf"^theorem\s+{re.escape(theorem)}\b", line):
            rest = line[len(prefix):] if line.startswith(prefix) else re.sub(rf"^theorem\s+{re.escape(theorem)}\b", "", line)
            return rest.split(":=", 1)[0].strip()
    return None


def build_arm_replay_command(code: str, report: TraceReport, branch: BranchRecord) -> str | None:
    """Build a standalone REPL command that runs one aborted arm alone.

    The command is meant to be executed in the REPL environment that already
    contains the whole sample file (so all helper declarations and macros are
    in scope). It reproduces the theorem signature and wraps the verbatim arm
    block in a fresh `first`, preserving the original indentation.
    """
    signature = extract_theorem_signature(code, report.theorem)
    if signature is None:
        return None
    replay_name = f"__trace_replay_{report.theorem}_arm{branch.arm_index}"
    if branch.source_block.strip():
        body = f"theorem {replay_name} {signature} := by\n  first\n{branch.source_block}\n"
    else:
        body = branch.source_text
        indented = "\n".join(("  " + line if line.strip() else line) for line in body.splitlines())
        body = f"theorem {replay_name} {signature} := by\n{indented}\n"
    if report.namespace:
        return f"namespace {report.namespace}\n{body}end {report.namespace}\n"
    return body

def _declaration_index(raw: dict[str, Any]) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    by_short: dict[str, list[dict[str, Any]]] = {}
    by_full: dict[str, dict[str, Any]] = {}
    for decl in raw.get("declarations") or []:
        if not isinstance(decl, dict):
            continue
        full = decl.get("fullName") or decl.get("name") or ""
        short = decl.get("name") or full.split(".")[-1]
        by_full[full] = decl
        by_short.setdefault(short, []).append(decl)
    return by_short, by_full


def _collect_name_mentions(text: str) -> list[str]:
    names = []
    for match in IDENT_RE.finditer(text or ""):
        token = match.group(0)
        short = token.split(".")[-1]
        if short not in names:
            names.append(short)
    return names


def analyze_theorem(
    *,
    sample_id: str,
    source_file: str,
    code: str,
    raw: dict[str, Any],
    root_index: int,
    root: dict[str, Any],
    theorem: str,
    compile_ok: bool | None = None,
    raw_archive: str | None = None,
) -> TraceReport:
    command_valid = not any(
        isinstance(m, dict) and m.get("severity") == "error" for m in raw.get("messages") or []
    )
    report = TraceReport(
        sample_id=sample_id,
        theorem=theorem,
        source_file=source_file,
        code=code,
        command_valid=command_valid,
        compile_ok=compile_ok,
        outcome="direct",
        committed_branch_id=None,
        messages=[m for m in (raw.get("messages") or []) if isinstance(m, dict)],
        raw_archive=raw_archive,
    )

    # ---- index every TacticInfo node in this theorem root -----------------
    entries: list[_TacEntry] = []
    path_to_entry: dict[tuple[int, ...], _TacEntry] = {}
    for path, node, ancestors in _walk_tree(root):
        if node.get("kind") == "TacticInfo" and isinstance(node.get("node"), dict):
            entry = _TacEntry(path=path, node=node, ancestor_kinds=ancestors)
            entries.append(entry)
            path_to_entry[path] = entry

    root_stx = (root.get("node") or {}).get("stx") or {}
    theorem_range = Range.from_dict(root_stx.get("range"))

    target_namespace: str | None = None
    for decl in raw.get("declarations") or []:
        if not isinstance(decl, dict) or decl.get("name") != theorem or decl.get("kind") != "theorem":
            continue
        decl_start = (decl.get("range") or {}).get("start") or {}
        if (
            theorem_range
            and theorem_range.start
            and decl_start.get("line") == theorem_range.start.line
            and decl_start.get("column") == theorem_range.start.column
        ):
            full_name = decl.get("fullName") or theorem
            if "." in full_name:
                target_namespace = full_name.rsplit(".", 1)[0]
            break
    report.namespace = target_namespace

    # ---- flat allTactics stream for usedConstants enrichment ------------
    flat_by_pos: dict[tuple[int, int], dict[str, Any]] = {}
    for tac in raw.get("tactics") or []:
        if not isinstance(tac, dict):
            continue
        pos = tac.get("pos") or {}
        if isinstance(pos, dict):
            flat_by_pos[(int(pos.get("line", 0)), int(pos.get("column", 0)))] = tac

    # ---- locate combinators and their evaluated arms ---------------------
    combinators = [
        e for e in entries
        if (e.tactic_name in COMBINATOR_KINDS or e.stx.get("kind") in COMBINATOR_KINDS)
    ]
    tree_arms: list[dict[str, Any]] = []
    for comb in combinators:
        for entry in entries:
            if len(entry.path) != len(comb.path) + 1:
                continue
            if entry.path[: len(comb.path)] != comb.path:
                continue
            if entry.tactic_name != TACTIC_SEQ_KIND:
                continue
            tree_arms.append(
                {
                    "combinator_path": comb.path,
                    "path": entry.path,
                    "entry": entry,
                    "goals_before": entry.info.get("goalsBefore") or [],
                    "goals_after": entry.info.get("goalsAfter") or [],
                }
            )

    # Attribute each tactic entry to the deepest containing tree arm.
    arm_by_path: dict[tuple[int, ...], dict[str, Any]] = {}
    for arm in tree_arms:
        arm_by_path[arm["path"]] = arm

    def arm_for_entry(entry: _TacEntry) -> dict[str, Any] | None:
        best = None
        for arm in tree_arms:
            ap = arm["path"]
            if entry.path[: len(ap)] == ap and (best is None or len(ap) > len(best["path"])):
                best = arm
        return best

    # ---- source arms (includes arms never evaluated, e.g. fallback) -------
    source_arms: list[dict[str, Any]] = []
    if combinators:
        comb_range = combinators[0].range
        source_arms = _parse_source_arms(code, comb_range, theorem_range)

    # Match source arms to tree arms by body position, then by order.
    used_tree_arm_paths: set[tuple[int, ...]] = set()
    branch_records: list[BranchRecord] = []
    source_to_branch: dict[int, str] = {}

    def make_branch(arm_index: int, source: dict[str, Any] | None, tree_arm: dict[str, Any] | None) -> BranchRecord:
        branch_id = f"arm{arm_index}"
        if tree_arm is not None:
            gb = tree_arm["goals_before"]
            ga = tree_arm["goals_after"]
            tree_node_id = ".".join(str(i) for i in tree_arm["path"])
        else:
            gb, ga = [], []
            tree_node_id = None
        text = source["text"] if source else ""
        return BranchRecord(
            branch_id=branch_id,
            arm_index=arm_index,
            source_text=text,
            source_block=source["block_text"] if source else "",
            source_range=source["source_range"] if source else None,
            tree_node_id=tree_node_id,
            evaluated=tree_arm is not None,
            outcome="aborted",
            goals_before_count=len(gb),
            goals_after_count=len(ga),
            closed=bool(gb) and not ga,
        )

    for source in source_arms:
        match = None
        for tree_arm in tree_arms:
            if tree_arm["path"] in used_tree_arm_paths:
                continue
            rng = tree_arm["entry"].range
            if rng and rng.start and rng.start.line == source["body_start_line"] and rng.start.column == source["body_start_column"]:
                match = tree_arm
                break
        if match is None and source["arm_index"] < len(tree_arms):
            candidate = tree_arms[source["arm_index"]]
            if candidate["path"] not in used_tree_arm_paths:
                match = candidate
        if match is not None:
            used_tree_arm_paths.add(match["path"])
        branch = make_branch(source["arm_index"], source, match)
        branch_records.append(branch)
        source_to_branch[source["arm_index"]] = branch.branch_id

    # Tree arms with no source marker (defensive; still record them).
    next_index = len(branch_records)
    for tree_arm in tree_arms:
        if tree_arm["path"] in used_tree_arm_paths:
            continue
        branch = make_branch(next_index, None, tree_arm)
        branch_records.append(branch)
        next_index += 1

    branch_by_id = {b.branch_id: b for b in branch_records}
    path_to_branch_id: dict[tuple[int, ...], str] = {}
    for branch in branch_records:
        if branch.tree_node_id:
            path = tuple(int(part) for part in branch.tree_node_id.split("."))
            path_to_branch_id[path] = branch.branch_id

    def branch_id_for_entry(entry: _TacEntry) -> str | None:
        arm = arm_for_entry(entry)
        if arm is None:
            return None
        return path_to_branch_id.get(arm["path"])

    # ---- commit decision --------------------------------------------------
    committed_branch_id: str | None = None
    closed_branches = [b for b in branch_records if b.evaluated and b.closed]
    if closed_branches:
        # `first` stops at the first arm that closes the goal; the closing arm
        # is the one with empty goalsAfter. If several (nested combinators),
        # prefer the lowest-index source arm.
        closed_branches.sort(key=lambda b: b.arm_index)
        committed_branch_id = closed_branches[0].branch_id

    has_combinator = bool(combinators)
    if not has_combinator:
        outcome = "direct"
    else:
        aborted = [b for b in branch_records if b.evaluated and b.branch_id != committed_branch_id]
        if aborted:
            outcome = "budget_storm" if len(branch_records) >= 10 else "rollback"
        else:
            outcome = "first_success"
    report.outcome = outcome
    report.committed_branch_id = committed_branch_id

    for branch in branch_records:
        if not branch.evaluated:
            branch.outcome = "skipped"
        elif branch.branch_id == committed_branch_id:
            branch.outcome = "committed"
        else:
            branch.outcome = "aborted"

    # ---- build StepRecords in DFS order ----------------------------------
    ordinal = 0
    for entry in entries:
        ordinal += 1
        stx = entry.stx
        rng = entry.range
        pp = stx.get("pp") or ""
        tactic_name = entry.tactic_name
        syntax_kind = stx.get("kind")
        synthetic = bool(rng and rng.synthetic)
        inside_macro = any(k == "MacroExpansionInfo" for k in entry.ancestor_kinds)
        macro_generated = synthetic or inside_macro or (
            tactic_name is None and synthetic
        )
        if rng is None or rng.start is None:
            position_kind = "missing"
        elif rng.synthetic:
            position_kind = "synthetic"
        elif rng.start.line == 0 and rng.start.column == 0:
            position_kind = "missing"
        else:
            position_kind = "original"

        structural = (
            tactic_name in STRUCTURAL_TACTIC_KINDS
            or syntax_kind in STRUCTURAL_TACTIC_KINDS
            or (tactic_name is None and (syntax_kind in (None, "null", "by", "focus", "«;»") or pp.startswith("<failed")))
        )
        is_combinator = tactic_name in COMBINATOR_KINDS or syntax_kind in COMBINATOR_KINDS

        before = entry.info.get("goalsBefore") or []
        after = entry.info.get("goalsAfter") or []
        effect = goal_effect(before, after)
        advanced = effect in {"closed", "split", "advanced", "merged"}

        branch_id = branch_id_for_entry(entry)
        if not has_combinator:
            status = "committed" if not is_combinator else "glue"
        elif is_combinator or branch_id is None:
            status = "glue"
        elif branch_id == committed_branch_id:
            status = "committed"
        else:
            status = "failed_attempt"

        used_constants: list[str] = []
        if rng and rng.start and position_kind == "original":
            flat = flat_by_pos.get((rng.start.line, rng.start.column))
            if flat:
                used_constants = list(flat.get("usedConstants") or [])

        step = StepRecord(
            step_id=f"step-{ordinal:03d}",
            ordinal=ordinal,
            node_path=list(entry.path),
            tactic_name=tactic_name,
            syntax_kind=syntax_kind,
            text=pp,
            range=rng,
            position_kind=position_kind,
            macro_generated=macro_generated,
            is_structural=structural,
            is_combinator=is_combinator,
            goals_before=list(before),
            goals_after=list(after),
            goal_effect=effect,
            state_advanced=advanced,
            branch_id=branch_id,
            delivery_status=status,
            used_constants=used_constants,
            mentions=_collect_name_mentions(pp),
        )
        report.steps.append(step)

        if branch_id is not None:
            branch = branch_by_id[branch_id]
            branch.all_step_ids.append(step.step_id)
            if not structural and not is_combinator:
                branch.substantive_step_ids.append(step.step_id)
            if step.state_advanced or effect == "closed":
                branch.goal_progression.append(
                    {
                        "step_id": step.step_id,
                        "tactic": pp.splitlines()[0][:160],
                        "goals_before": len(before),
                        "goals_after": len(after),
                        "effect": effect,
                    }
                )
            for name in step.mentions:
                if name not in branch.fact_names:
                    branch.fact_names.append(name)

    # Branch fact names also from source text (captures dropped failing nodes).
    for branch in branch_records:
        for name in _collect_name_mentions(branch.source_text):
            if name not in branch.fact_names:
                branch.fact_names.append(name)

    report.branches = branch_records

    # ---- same-name auxiliary fact resolution -----------------------------
    by_short, by_full = _declaration_index(raw)
    report.same_name_resolutions = _resolve_same_names(
        report=report, code=code, by_short=by_short, by_full=by_full
    )
    return report


def _resolve_same_names(
    *,
    report: TraceReport,
    code: str,
    by_short: dict[str, list[dict[str, Any]]],
    by_full: dict[str, dict[str, Any]],
) -> list[SameNameResolution]:
    resolutions: list[SameNameResolution] = []
    committed_constants: set[str] = set()
    for step in report.steps:
        if step.delivery_status == "committed":
            committed_constants.update(step.used_constants)

    target_decl = by_full.get(report.theorem) or next(
        (d for d in by_short.get(report.theorem, [])), None
    )
    final_constants: set[str] = set()
    theorem_namespace = ""
    if target_decl:
        value = target_decl.get("value") or {}
        final_constants.update(value.get("constants") or [])
        full = target_decl.get("fullName") or ""
        if "." in full:
            theorem_namespace = full.rsplit(".", 1)[0]

    candidate_names: set[str] = set()
    for branch in report.branches:
        candidate_names.update(branch.fact_names)
    candidate_names.update(by_short.keys())

    for name in sorted(candidate_names):
        globals_candidates = by_short.get(name, [])
        local_bindings: list[BranchRecord] = []
        for branch in report.branches:
            if re.search(HAVE_NAME_RE_TEMPLATE.format(name=re.escape(name)), branch.source_text):
                local_bindings.append(branch)
        ambiguous_globals = len(globals_candidates) >= 2
        global_plus_local = bool(globals_candidates) and bool(local_bindings)
        if not ambiguous_globals and not global_plus_local:
            continue
        if name not in {m for b in report.branches for m in b.fact_names} and not ambiguous_globals:
            continue

        candidates: list[FactReference] = []
        selected: FactReference | None = None
        selected_score = -1
        evidence_notes: list[str] = []

        for decl in globals_candidates:
            full = decl.get("fullName") or name
            rng = decl.get("range") or {}
            location = rng.get("start") if isinstance(rng, dict) else None
            evidence: list[str] = []
            score = 0
            if full in committed_constants:
                evidence.append(f"committed step usedConstants references {full}")
                score += 10
            if name in final_constants or full in final_constants:
                evidence.append(f"final proof declaration {report.theorem} value constants include {name}")
                score += 8
            if theorem_namespace and full.startswith(theorem_namespace + "."):
                evidence.append(f"shares theorem namespace {theorem_namespace}")
                score += 2
            in_committed_branch = any(
                step.delivery_status == "committed" and name in step.mentions
                and any(c.endswith(name) for c in step.used_constants)
                for step in report.steps
            )
            if in_committed_branch:
                evidence.append("name appears in a committed-branch step with resolved constants")
                score += 4
            ref = FactReference(
                name=name,
                binding_kind="aux_lemma",
                qualified_name=full,
                branch_id=report.committed_branch_id,
                step_id=None,
                source_location=location,
                participates_in_final_proof=score >= 8,
                evidence=evidence,
            )
            candidates.append(ref)
            if score > selected_score:
                selected_score = score
                selected = ref

        for branch in local_bindings:
            in_final = branch.outcome == "committed"
            evidence = [
                f"local `have {name}` binding inside {branch.branch_id} "
                f"({branch.outcome}); rolled-back attempts are discarded by `first`"
            ]
            ref = FactReference(
                name=name,
                binding_kind="local_hypothesis",
                qualified_name=f"<local:{name}>",
                branch_id=branch.branch_id,
                step_id=None,
                source_location=branch.source_range,
                participates_in_final_proof=in_final,
                evidence=evidence,
            )
            candidates.append(ref)
            score = 6 if in_final else 0
            if score > selected_score:
                selected_score = score
                selected = ref

        if selected is None:
            continue
        note = (
            f"Name `{name}` resolves to {len(candidates)} candidate binding(s); "
            f"the report points to {selected.binding_kind} "
            f"`{selected.qualified_name}` as the one corroborated by the "
            "committed branch and the final proof term."
        )
        resolutions.append(SameNameResolution(name=name, selected=selected, candidates=candidates, note=note))
    return resolutions


def analyze_batch(
    code: str,
    raw: dict[str, Any],
    *,
    sample_id: str,
    source_file: str = "",
    compile_ok: bool | None = None,
    raw_archive: str | None = None,
) -> BatchTraceReport:
    """Analyze all theorem commands in one REPL batch (typically one file)."""
    batch = BatchTraceReport(sample_id=sample_id, source_file=source_file, raw=raw)
    for root_index, root, theorem in _theorem_roots(raw):
        report = analyze_theorem(
            sample_id=sample_id,
            source_file=source_file,
            code=code,
            raw=raw,
            root_index=root_index,
            root=root,
            theorem=theorem,
            compile_ok=compile_ok,
            raw_archive=raw_archive,
        )
        batch.reports[theorem] = report
    return batch
