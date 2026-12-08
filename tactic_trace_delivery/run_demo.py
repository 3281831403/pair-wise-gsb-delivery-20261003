#!/usr/bin/env python3
"""End-to-end verification for the 74875 tactic-trace delivery.

Run with the workspace virtualenv Python:

    .venv\\Scripts\\python.exe tactic_trace_delivery\\run_demo.py

What it does:
  1. Independently compiles every delivered Lean sample with `lean.exe`
     (separate processes, no REPL).
  2. Starts the real LeanInteract REPL and runs the goal-only entry once
     (detailed tracing disabled).
  3. Runs the three samples with full InfoTree tracing, builds the branch-aware
     short records, replays the first failed arm of each rollback sample to
     capture the exact Lean diagnostic, and archives the raw REPL responses.
  4. Checks every requirement from the task prompt and writes
     `reports/demo_summary.json` and `reports/SUMMARY.md`.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

DELIVERY_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(DELIVERY_DIR))

from tracekit.analyzer import analyze_batch, strip_hash_commands  # noqa: E402
from tracekit.lean_runner import DeliveryPaths, LeanTraceRunner, compile_delivery_lean_files  # noqa: E402
from tracekit.viewer import view_failed_attempt  # noqa: E402


REPORTS_DIR = DELIVERY_DIR / "reports"
RAW_DIR = REPORTS_DIR / "raw"
LEAN_DIR = DELIVERY_DIR / "lean"

SAMPLES = [
    {
        "sample_id": "Equivalence",
        "file": "Equivalence.lean",
        "budget": None,
        "primary_theorem": "isEven_reverse",
        "replay": [("isEven_reverse", "arm0")],
    },
    {
        "sample_id": "TraceSamples",
        "file": "TraceSamples.lean",
        "budget": None,
        "primary_theorem": "sample_rollback",
        "replay": [("sample_rollback", "arm0"), ("sample_first_success", None)],
    },
    {
        "sample_id": "BudgetStorm",
        "file": "BudgetStorm.lean",
        "budget": 12,
        "primary_theorem": "storm_demo",
        "replay": [("storm_demo", "arm0")],
    },
]


class CheckList:
    def __init__(self) -> None:
        self.checks: list[dict] = []

    def add(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""))
        return ok

    @property
    def all_ok(self) -> bool:
        return all(c["ok"] for c in self.checks)


def check_one_condition_pair(code: str, checks: CheckList) -> None:
    lines = code.splitlines()

    def first_block(theorem: str) -> str:
        theorem_idx = next(i for i, line in enumerate(lines) if re.match(rf"^theorem\s+{re.escape(theorem)}\b", line))
        first_idx = next(
            i for i in range(theorem_idx, len(lines))
            if re.match(r"^\s*first\b", lines[i])
        )
        end = len(lines)
        for j in range(first_idx + 1, len(lines)):
            if lines[j] and not lines[j][0].isspace():
                end = j
                break
        return "\n".join(lines[first_idx:end]).rstrip()

    rb_first = first_block("sample_rollback")
    ok_first = first_block("sample_first_success")
    bodies_equal = rb_first == ok_first
    checks.add(
        "pair: identical tactic body except the one condition",
        bodies_equal,
        f"the two `first` blocks are byte-identical ({len(rb_first)} chars)",
    )
    rb_header = next(line for line in lines if re.match(r"^theorem\s+sample_rollback\b", line))
    ok_header = next(line for line in lines if re.match(r"^theorem\s+sample_first_success\b", line))
    cond_rb = "hcond : n % 2 = 1" in rb_header
    cond_ok = "hcond : n % 2 = 0" in ok_header
    normalized_rb = rb_header.replace("sample_rollback", "SAMPLE").replace("n % 2 = 1", "n % 2 = C")
    normalized_ok = ok_header.replace("sample_first_success", "SAMPLE").replace("n % 2 = 0", "n % 2 = C")
    only_condition_diff = normalized_rb == normalized_ok
    checks.add(
        "pair: the single differing condition is hcond parity",
        cond_rb and cond_ok and only_condition_diff,
        "rollback has hcond : n % 2 = 1; first-success has hcond : n % 2 = 0",
    )


def main() -> int:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    checks = CheckList()
    started = time.time()
    paths = DeliveryPaths.resolve(delivery_dir=DELIVERY_DIR)
    print(f"GSB root: {paths.gsb_root}")
    print(f"lean:     {paths.lean_exe} (exists={paths.lean_exe.exists()})")
    print(f"repl:     {paths.repl_dir} (exists={paths.repl_dir.exists()})")

    # ---- 1. independent Lean compilation of every delivered sample --------
    compile_results = compile_delivery_lean_files(LEAN_DIR, paths)
    (REPORTS_DIR / "compile_report.json").write_text(
        json.dumps(compile_results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for result in compile_results:
        name = Path(result["file"]).name
        checks.add(
            f"lean compile: {name}",
            result["ok"],
            f"exit={result['returncode']} {result['duration_s']}s"
            + (f" stderr={result['stderr'].strip().splitlines()[-1][:160]}" if result["stderr"].strip() else ""),
        )

    summary: dict = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "compile": compile_results, "samples": {}}

    with LeanTraceRunner(paths) as runner:
        # ---- 2. goal-only entry with detailed tracing disabled -----------
        equiv_code = (LEAN_DIR / "Equivalence.lean").read_text(encoding="utf-8")
        equiv_repl_code = strip_hash_commands(equiv_code)
        goal_only = runner.goal_only(equiv_repl_code)
        (REPORTS_DIR / "goal_only.json").write_text(
            json.dumps(goal_only.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        checks.add(
            "goal-only entry (tracing off) valid",
            goal_only.valid,
            f"{goal_only.elapsed_s}s, errors={len(goal_only.errors)}, warnings={len(goal_only.warnings)}",
        )

        # ---- 3. traced analyses ------------------------------------------
        primary_reports: dict[str, object] = {}
        for spec in SAMPLES:
            sample_id = spec["sample_id"]
            code = (LEAN_DIR / spec["file"]).read_text(encoding="utf-8")
            repl_code = strip_hash_commands(code)
            compile_ok = next(r["ok"] for r in compile_results if Path(r["file"]).name == spec["file"])

            raw, env_id = runner.traced(repl_code)
            raw_path = RAW_DIR / f"{sample_id}.raw.json"
            raw_path.write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")

            batch = analyze_batch(
                repl_code,
                raw,
                sample_id=sample_id,
                source_file=spec["file"],
                compile_ok=compile_ok,
                raw_archive=str(raw_path.relative_to(DELIVERY_DIR)),
            )

            for theorem, branch_id in spec["replay"]:
                report = batch.get(theorem)
                if report is None or branch_id is None:
                    continue
                view = runner.replay_failed_arm(repl_code, report, branch_id, env_id)
                if view is not None:
                    (RAW_DIR / f"{sample_id}.{theorem}.{branch_id}.replay.json").write_text(
                        json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8"
                    )

            for theorem, report in batch.reports.items():
                report.compile_ok = compile_ok
                report.write_json(REPORTS_DIR / f"{sample_id}.{theorem}.full.json", short=False)
                budget = spec["budget"] if theorem == spec["primary_theorem"] else None
                report.write_json(REPORTS_DIR / f"{sample_id}.{theorem}.short.json", short=True, trace_budget=budget)

            summary["samples"][sample_id] = {
                "theorems": list(batch.reports.keys()),
                "env": env_id,
                "short_records": {
                    theorem: str((REPORTS_DIR / f"{sample_id}.{theorem}.short.json").relative_to(DELIVERY_DIR))
                    for theorem in batch.reports
                },
            }
            primary_reports[sample_id] = batch.get(spec["primary_theorem"])

        # ---- 4. requirement-specific assertions -------------------------
        equiv = primary_reports["Equivalence"]
        assert equiv is not None
        checks.add("Equivalence: reverse theorem analyzed", equiv.theorem == "isEven_reverse")
        checks.add(
            "Equivalence: rollback detected",
            equiv.outcome == "rollback" and equiv.committed_branch_id == "arm1",
            f"outcome={equiv.outcome} committed={equiv.committed_branch_id}",
        )
        committed_texts = [s.text for s in equiv.steps if s.delivery_status == "committed" and not s.is_structural]
        checks.add(
            "Equivalence: winning branch applies the top-level parity_bridge",
            any("exact parity_bridge n h" in t for t in committed_texts),
            "committed closing step is `exact parity_bridge n h`",
        )
        arm0 = equiv.branch("arm0")
        decomposition_steps = [
            s
            for s in equiv.steps
            if s.branch_id == "arm0"
            and s.tactic_name in {"Lean.Parser.Tactic.constructor", "Lean.Parser.Tactic.refine"}
        ]
        split_ok = any(s.goal_effect == "split" and len(s.goals_after) == 2 for s in decomposition_steps)
        witness_bullet_steps = [s for s in equiv.steps if s.branch_id == "arm0" and "exact n / 2" in s.text]
        witness_bullet_ok = any(
            s.goal_effect == "advanced" and len(s.goals_before) == 2 and len(s.goals_after) == 1
            for s in witness_bullet_steps
        )
        witness_exact_steps = [
            s
            for s in equiv.steps
            if s.branch_id == "arm0"
            and s.tactic_name == "Lean.Parser.Tactic.exact"
            and s.text.strip() == "exact n / 2"
        ]
        witness_closed_ok = any(s.goal_effect == "closed" and not s.goals_after for s in witness_exact_steps)
        witness_ok = witness_bullet_ok and witness_closed_ok
        checks.add("Equivalence: failed arm really produced two subgoals", split_ok, "decomposition goalsBefore=1 goalsAfter=2")
        checks.add("Equivalence: failed arm advanced the witness goal 2->1", witness_ok)
        resolution = next((r for r in equiv.same_name_resolutions if r.name == "parity_bridge"), None)
        selected_fq = resolution.selected.qualified_name if resolution else None
        checks.add(
            "Equivalence: same-name fact resolves to the real top-level helper",
            resolution is not None and selected_fq == "TacticTraceDelivery.parity_bridge" and resolution.selected.participates_in_final_proof,
            f"selected={selected_fq}; candidates={[c.qualified_name for c in resolution.candidates] if resolution else []}",
        )
        replay_view = arm0.replay if arm0 else None
        replay_error = (replay_view or {}).get("failure") or {}
        replay_text = "\n".join(m.get("data", "") for m in (replay_view or {}).get("all_messages", []))
        checks.add(
            "Equivalence: failed attempt replay captures the type-mismatch error",
            bool(replay_error) and "Type mismatch" in (replay_error.get("message") or ""),
            (replay_error.get("message") or "").splitlines()[0][:160] if replay_error else "no replay error",
        )
        checks.add(
            "Equivalence: replay names the shadowing local parity_bridge mismatch",
            "parity_bridge" in replay_text
            and "n = 2 * (n / 2)" in replay_text
            and ("Type mismatch" in replay_text or "type mismatch" in replay_text),
            "the rolled-back arm fails while using its local same-named parity_bridge against the equality goal",
        )
        short_view = view_failed_attempt(equiv.short_record(), "arm0")
        checks.add(
            "Python short record reopens the preserved failed attempt",
            bool(short_view["observations"]) and bool(short_view["goal_progression"]),
            f"observations={len(short_view['observations'])} progression={len(short_view['goal_progression'])}",
        )
        checks.add(
            "Equivalence: completion corresponds to the passing reverse proof",
            equiv.compile_ok is True and equiv.command_valid and equiv.branch("arm1").closed,
            "standalone lean compile exit=0; REPL command has no errors; arm1 goalsAfter=[]",
        )

        traces = primary_reports["TraceSamples"]
        assert traces is not None
        rb = traces  # primary is sample_rollback
        checks.add("TraceSamples: rollback sample outcome", rb.outcome == "rollback" and rb.committed_branch_id == "arm1", f"outcome={rb.outcome} commit={rb.committed_branch_id}")
        rb_replay = rb.branch("arm0").replay if rb.branch("arm0") else None
        rb_err = (rb_replay or {}).get("failure") or {}
        checks.add(
            "TraceSamples: rollback gated arm fails on the odd condition",
            bool(rb_err) and ("Type mismatch" in (rb_err.get("message") or "") or "has type" in (rb_err.get("message") or "")),
            (rb_err.get("message") or "").splitlines()[0][:160] if rb_err else "no replay",
        )

        storm = primary_reports["BudgetStorm"]
        assert storm is not None
        checks.add(
            "BudgetStorm: 40 short attempts + winner branches",
            len(storm.branches) == 41 and storm.committed_branch_id == "arm40",
            f"branches={len(storm.branches)} committed={storm.committed_branch_id}",
        )
        budgeted = storm.short_record(trace_budget=12)
        checks.add(
            "BudgetStorm: budget emits explicit omission marker",
            budgeted["truncated"] and any(o["omitted_count"] == 28 for o in budgeted["omissions"]),
            f"omissions={budgeted['omissions']}",
        )
        winner_steps = [s for s in storm.steps if s.branch_id == "arm40" and not s.is_structural]
        checks.add(
            "BudgetStorm: committed winner branch fully retained under budget",
            any("omega" in s.text for s in winner_steps) and any(c["branch_id"] == "arm40" for c in budgeted["committed_steps"]),
            f"winner steps={[s.text for s in winner_steps]}",
        )
        checks.add(
            "BudgetStorm: every short attempt keeps a branch summary",
            len(budgeted["branches"]) == 41 and len(budgeted["failed_attempts"]) == 40,
            f"branch summaries={len(budgeted['branches'])} failed_attempts={len(budgeted['failed_attempts'])}",
        )
        full = storm.to_full_dict()
        checks.add(
            "BudgetStorm: full record keeps all 40 failed substantive observations",
            sum(1 for s in storm.steps if s.delivery_status == "failed_attempt" and not s.is_structural) == 40
            and len(full["steps"]) >= len(storm.steps),
            f"total tree steps={len(storm.steps)}",
        )

    # TraceSamples first-success checks need the sibling report; load from JSON.
    fs_path = REPORTS_DIR / "TraceSamples.sample_first_success.short.json"
    fs_record = json.loads(fs_path.read_text(encoding="utf-8"))
    checks.add(
        "TraceSamples: first-success completes on the first arm",
        fs_record["outcome"] == "first_success" and fs_record["committed_branch_id"] == "arm0",
        f"outcome={fs_record['outcome']} commit={fs_record['committed_branch_id']}",
    )
    skipped = [b for b in fs_record["branches"] if b["outcome"] == "skipped"]
    checks.add("TraceSamples: fallback arm is never evaluated (skipped)", len(skipped) == 1 and skipped[0]["branch_id"] == "arm1", str(skipped))
    macro_steps = [
        s for s in fs_record["committed_steps"]
        if s.get("macro_generated") and ("hmod" in s["tactic"] or s["tactic"].startswith("exact hmod") or "have hmod" in s["tactic"])
    ]
    macro_ids = {s["step_id"] for s in macro_steps}
    shared_range = len({json.dumps(s["position"], sort_keys=True) for s in macro_steps if s["position"]}) == 1 if macro_steps else False
    checks.add(
        "TraceSamples: macro expands to two distinct adjacent committed steps",
        len(macro_steps) >= 2 and len(macro_ids) == len(macro_steps),
        f"macro_steps={[(s['step_id'], s['tactic'][:60], s['position_kind']) for s in macro_steps]}",
    )
    checks.add(
        "TraceSamples: macro steps share synthetic position but are not merged",
        len(macro_steps) >= 2 and all(s["position_kind"] in ("synthetic", "missing") for s in macro_steps) and shared_range,
        "distinct step ids preserve adjacent macro steps with one shared synthetic range",
    )
    pair_code = (LEAN_DIR / "TraceSamples.lean").read_text(encoding="utf-8")
    check_one_condition_pair(pair_code, checks)

    elapsed = time.time() - started
    summary["elapsed_s"] = round(elapsed, 2)
    summary["checks"] = checks.checks
    summary["all_ok"] = checks.all_ok
    (REPORTS_DIR / "demo_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    write_summary_markdown(summary)

    print(f"\nDemo finished in {elapsed:.1f}s; all_ok={checks.all_ok}")
    print(f"Reports: {REPORTS_DIR}")
    return 0 if checks.all_ok else 1


def write_summary_markdown(summary: dict) -> None:
    lines = [
        "# Tactic trace delivery - verification summary (74875)",
        "",
        f"Generated: {summary['started_at']} (elapsed {summary['elapsed_s']}s)",
        "",
        "## Lean independent compilation",
        "",
        "| File | Exit | OK | Duration |",
        "| --- | --- | --- | --- |",
    ]
    for result in summary["compile"]:
        lines.append(
            f"| `{Path(result['file']).name}` | {result['returncode']} | {result['ok']} | {result['duration_s']}s |"
        )
    lines += ["", "## Requirement checks", "", "| Check | Result | Detail |", "| --- | --- | --- |"]
    for check in summary["checks"]:
        detail = (check["detail"] or "").replace("|", "\\|").replace("\n", " ")[:220]
        lines.append(f"| {check['name']} | {'PASS' if check['ok'] else 'FAIL'} | {detail} |")
    lines += [
        "",
        "## Records",
        "",
        "- `reports/*.short.json` - compact branch-aware records returned to Python users",
        "- `reports/*.full.json` - complete parsed step traces",
        "- `reports/raw/*.raw.json` - untouched REPL responses",
        "- `reports/raw/*.replay.json` - preserved failed-attempt replays with Lean diagnostics",
        "- `reports/compile_report.json` - independent `lean.exe` compilation results",
        "- `reports/goal_only.json` - plain goal-only entry with tracing off",
    ]
    (REPORTS_DIR / "SUMMARY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
