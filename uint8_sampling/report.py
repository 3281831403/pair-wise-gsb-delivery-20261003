"""Public report assembly and evidence archiving."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

from .cases import dual_group_definitions
from .model import ARCHIVE_LIMIT_BYTES
from .storage import sha256_file


class ArchiveSizeError(RuntimeError):
    pass


def _source_from_record(record: dict[str, Any], collection: str) -> dict[str, Any]:
    record_id = record.get("case_id") or record.get("witness_id")
    return {
        "collection": collection,
        "record_id": record_id,
        "status": record.get("status"),
        "source": record.get("source"),
        "observation": record.get("observation"),
        "provenance": record.get("provenance") or record.get("description"),
        "invariant_checks": record.get("invariant_checks"),
        "record_sha256": record.get("record_sha256"),
    }


def build_dual_provenance_groups(
    case_records: list[dict[str, Any]],
    witness_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    cases_by_id = {record["case_id"]: record for record in case_records}
    witnesses_by_id = {record["witness_id"]: record for record in witness_records}
    groups: list[dict[str, Any]] = []

    for definition in dual_group_definitions():
        sources: list[dict[str, Any]] = []
        missing: list[str] = []
        for reference in definition["source_refs"]:
            collection = reference["collection"]
            record_id = reference["id"]
            if collection == "cases":
                record = cases_by_id.get(record_id)
            else:
                record = witnesses_by_id.get(record_id)
            if record is None:
                missing.append(f"{collection}:{record_id}")
                continue
            sources.append(_source_from_record(record, collection))

        observations = [source["observation"] or {} for source in sources]
        readings = {observation.get("reading") for observation in observations}
        carries = {observation.get("carry") for observation in observations}
        totals = {observation.get("total") for observation in observations}
        all_verified = all(source["status"] == "verified" for source in sources)

        if definition["kind"] == "carry_ambiguity":
            distinguishable = (
                all_verified
                and len(readings) == 1
                and len(carries) >= 2
                and len(totals) >= 2
            )
            check_description = (
                "Same machine reading has independent no-carry and carry origins; "
                "the reconstructed natural totals differ by 256."
            )
        else:
            distinguishable = (
                all_verified
                and len(readings) == 1
                and carries == {False}
            )
            check_description = (
                "The maximum UInt8 reading 255 is a unique no-carry boundary for "
                "addition of two UInt8 values."
            )

        groups.append(
            {
                "group_id": definition["group_id"],
                "kind": definition["kind"],
                "reading": definition["reading"],
                "title_zh": definition["title_zh"],
                "check_description": definition.get("description_zh", check_description),
                "status": "verified" if distinguishable and not missing else "incomplete",
                "distinguishable": distinguishable and not missing,
                "missing_references": missing,
                "shared_reading": sorted(
                    value for value in readings if value is not None
                ),
                "carry_values": sorted(
                    value for value in carries if value is not None
                ),
                "total_values": sorted(
                    value for value in totals if value is not None
                ),
                "sources": sources,
                "independent_verification": [
                    "pure-Python oracle and invariant reconstruction",
                    "generated Lean checkObservation theorems by decide",
                    "generic Lean theorem over arbitrary UInt8 inputs",
                ],
            }
        )
    return groups


def _archive_members(
    output_dir: Path,
    case_record_dir: Path | None = None,
    witness_record_dir: Path | None = None,
) -> list[tuple[str, Path]]:
    members: list[tuple[str, Path]] = []
    standard_files = [
        ("report.json", output_dir / "report.json"),
        ("report.md", output_dir / "report.md"),
        ("dual-provenance.json", output_dir / "dual-provenance.json"),
        ("cases.csv", output_dir / "cases.csv"),
        ("results.jsonl", output_dir / "results.jsonl"),
        ("witness-results.jsonl", output_dir / "witness-results.jsonl"),
        ("exhaustive-check.json", output_dir / "exhaustive-check.json"),
        ("lean/Certificate.lean", output_dir / "lean" / "Certificate.lean"),
        ("lean/lean-check.log", output_dir / "lean" / "lean-check.log"),
        ("pantograph-check.json", output_dir / "pantograph-check.json"),
        ("run-manifest.json", output_dir / "run-manifest.json"),
        (
            "UINT8_SAMPLING.md",
            Path(__file__).resolve().parents[1] / "UINT8_SAMPLING.md",
        ),
        (
            "source/Uint8SamplingWrap.lean",
            Path(__file__).resolve().parents[1]
            / "formal"
            / "Uint8SamplingWrap.lean",
        ),
    ]
    for arcname, path in standard_files:
        if path.is_file():
            members.append((arcname, path))

    record_roots = (
        (case_record_dir, "case-records"),
        (witness_record_dir, "witness-records"),
    )
    for root, archive_prefix in record_roots:
        if root is not None and root.is_dir():
            for path in sorted(root.rglob("*.json")):
                relative = path.relative_to(root).as_posix()
                members.append((f"{archive_prefix}/{relative}", path))
    return members


def create_evidence_archive(
    output_dir: str | Path,
    case_record_dir: str | Path | None = None,
    witness_record_dir: str | Path | None = None,
) -> dict[str, Any]:
    output = Path(output_dir)
    archive_path = output / "evidence.zip"
    if archive_path.exists():
        archive_path.unlink()

    members = _archive_members(
        output,
        Path(case_record_dir) if case_record_dir is not None else None,
        Path(witness_record_dir) if witness_record_dir is not None else None,
    )
    with zipfile.ZipFile(
        archive_path,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
    ) as archive:
        for arcname, path in members:
            archive.write(path, arcname)

    size = archive_path.stat().st_size
    if size > ARCHIVE_LIMIT_BYTES:
        raise ArchiveSizeError(
            f"evidence archive is {size} bytes, exceeds {ARCHIVE_LIMIT_BYTES}"
        )

    file_manifest = [
        {
            "name": arcname,
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        }
        for arcname, path in members
    ]
    return {
        "path": str(archive_path),
        "file_name": archive_path.name,
        "bytes": size,
        "kibibytes": round(size / 1024, 2),
        "limit_bytes": ARCHIVE_LIMIT_BYTES,
        "limit_mebibytes": ARCHIVE_LIMIT_BYTES // (1024 * 1024),
        "within_limit": True,
        "sha256": sha256_file(archive_path),
        "member_count": len(members),
        "files": file_manifest,
    }
