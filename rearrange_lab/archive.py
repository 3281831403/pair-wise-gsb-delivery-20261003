"""Build the bounded extra-evidence archive (``evidence.zip``)."""

from __future__ import annotations
import json
import zipfile
from pathlib import Path
from typing import Any

from . import EVIDENCE_LIMIT_BYTES

EVIDENCE_MEMBERS = (
    "verified_relations.json",
    "batch_results.jsonl",
    "batch_summary.json",
    "set_only_diagnostics.json",
    "GeneratedBatch.lean",
    "RearrangeGuarantee.lean",
    "environment.json",
    "deep_verification.json",
    "consumer_checks.json",
)


def build_evidence_archive(output_dir: str | Path) -> dict[str, Any]:
    output = Path(output_dir)
    zip_path = output / "evidence.zip"
    manifest: dict[str, Any] = {
        "archive": "evidence.zip",
        "format": "zip-deflated",
        "limit_bytes": EVIDENCE_LIMIT_BYTES,
        "members": [],
    }

    if zip_path.exists():
        zip_path.unlink()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED,
                         compresslevel=6) as archive:
        for member in EVIDENCE_MEMBERS:
            source = output / member
            if not source.is_file():
                continue
            archive.write(source, arcname=f"rearrange-evidence/{member}")
            manifest["members"].append(
                {"name": member, "bytes": source.stat().st_size}
            )

    manifest["archive_bytes"] = zip_path.stat().st_size
    manifest["within_limit"] = manifest["archive_bytes"] <= EVIDENCE_LIMIT_BYTES
    manifest_path = output / "archive_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    with zipfile.ZipFile(zip_path, "a", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(manifest_path, arcname="rearrange-evidence/archive_manifest.json")

    final_bytes = zip_path.stat().st_size
    manifest["archive_bytes_with_manifest"] = final_bytes
    manifest["within_limit"] = final_bytes <= EVIDENCE_LIMIT_BYTES
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if final_bytes > EVIDENCE_LIMIT_BYTES:
        raise RuntimeError(
            f"evidence archive {final_bytes} bytes exceeds "
            f"{EVIDENCE_LIMIT_BYTES} byte limit"
        )
    return manifest
