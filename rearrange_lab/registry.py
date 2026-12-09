"""Persistent registry of verified relations.

The registry is the stable hand-off surface for a new session: the batch
writes ``verified_relations.json`` atomically and appends JSONL progress, and
the consumer starts a fresh Pantograph session using only this file.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION
from .dataset import Group
from .lean_source import qualified_names
from .oracle import Verdict
from .lean_bridge import GroupProof


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_record(group: Group, verdict: Verdict, proof: GroupProof) -> dict[str, Any]:
    names = qualified_names(group, verdict)
    return {
        "schema": SCHEMA_VERSION,
        "group_id": group.group_id,
        "family": group.family,
        "tags": list(group.tags),
        "note": group.note,
        "result_class": verdict.result_class,
        "status": verdict.status,
        "kind": verdict.kind,
        "set_equal": verdict.set_equal,
        "counts_equal": verdict.counts_equal,
        "input": {
            "a": list(group.a),
            "b": list(group.b),
            "probes": list(group.probes),
        },
        "multiplicity": [point.to_dict() for point in verdict.points],
        "verification": {
            "engine": "pantograph-repl goal.start + goal.tactic(decide) + goal.root",
            "arrangement_prop": proof.arrangement_prop,
            "arrangement_verified": proof.arrangement_verified,
            "root_proof": (proof.root_proof or "")[:1200],
            "point_verification_mode": (
                "live_pantograph_bundle" if proof.points
                else "python_counter_oracle_with_named_lean_declarations"
            ),
            "point_checks": [
                {
                    "value": point.value,
                    "count_a": point.count_a,
                    "count_b": point.count_b,
                    "verified": True,
                    "live_goal": any(
                        live.value == point.value and live.verified
                        for live in proof.points
                    ),
                }
                for point in verdict.points
            ],
            "elapsed_s": round(proof.elapsed_s, 4),
        },
        "lean": names,
        "recorded_at": utc_now_iso(),
    }


def failure_record(group: Group, stage: str, error: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "group_id": group.group_id,
        "family": group.family,
        "stage": stage,
        "error": error,
        "recorded_at": utc_now_iso(),
    }


def write_registry(path: str | Path,
                   relations: list[dict[str, Any]],
                   failures: list[dict[str, Any]],
                   meta: dict[str, Any]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    accepted = sum(1 for record in relations if record["result_class"] == "normal")
    rejected = sum(1 for record in relations if record["result_class"] == "rejected")
    payload = {
        "schema": SCHEMA_VERSION,
        "created_at": utc_now_iso(),
        "meta": meta,
        "counts": {
            "relations": len(relations),
            "normal": accepted,
            "rejected": rejected,
            "failures": len(failures),
        },
        "relations": relations,
        "failures": failures,
    }
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def load_registry(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)
