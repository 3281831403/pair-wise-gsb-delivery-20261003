"""New-session consumer for persisted verified relations.

This module loads ``verified_relations.json`` without re-running the batch and
starts a fresh Pantograph session. For every accepted relation it performs an
independent count-equality check for an arbitrary caller-chosen target value
(including values absent from the original samples).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from .lean_bridge import PantographVerifier
from .registry import load_registry


def consume_registry(
    registry_path: str | Path,
    targets: Iterable[int] = (7,),
    group_ids: Iterable[str] | None = None,
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    registry = load_registry(registry_path)
    wanted = set(group_ids) if group_ids else None
    relations = [
        record
        for record in registry.get("relations", [])
        if record.get("result_class") == "normal"
        and (wanted is None or record["group_id"] in wanted)
    ]
    target_list = [int(target) for target in targets]

    verifier = PantographVerifier(timeout=120)
    checks: list[dict[str, Any]] = []
    try:
        for target in target_list:
            for record in relations:
                result = verifier.check_count_equality(
                    record["input"]["a"], record["input"]["b"], target
                )
                checks.append(
                    {
                        "group_id": record["group_id"],
                        "family": record.get("family"),
                        "target": target,
                        "mode": "independent_arbitrary_target_count",
                        **result,
                    }
                )
            verifier.gc()
    finally:
        verifier.close()

    verified = sum(1 for check in checks if check["verified"])
    report: dict[str, Any] = {
        "schema": "rearrange-lab/consumer-checks/1",
        "registry": str(Path(registry_path).resolve()),
        "registry_counts": registry.get("counts", {}),
        "targets": target_list,
        "group_filter": sorted(wanted) if wanted else None,
        "check_total": len(checks),
        "check_verified": verified,
        "check_failed": len(checks) - verified,
        "all_verified": verified == len(checks),
        "checks": checks,
    }
    if output_path is not None:
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return report
