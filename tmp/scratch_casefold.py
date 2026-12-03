from __future__ import annotations

import textwrap
from pathlib import Path
from io import BytesIO
import hashlib

from installer import install
from installer._core import build_installation_plan
from installer.destinations import SchemeDictionaryDestination
from installer.exceptions import WheelInternalCollision
from installer.sources import WheelSource


class FakeWheelSource(WheelSource):
    def __init__(self, distribution, version, regular_files, dist_info_files):
        super().__init__(distribution, version)
        self.dist_info_files = dict(dist_info_files)
        self.regular_files = {k: textwrap.dedent(v.decode()).encode() for k, v in regular_files.items()}
        recs = [r for r, _, _ in self.get_contents()]
        self.dist_info_files["RECORD"] = "\n".join(
            sorted(",".join([f, "sha256=" + h, str(s)]) for f, h, s in recs)
        )

    @property
    def dist_info_filenames(self):
        return list(self.dist_info_files)

    def read_dist_info(self, filename):
        return self.dist_info_files[filename]

    def validate_record(self):
        return

    def get_contents(self):
        for file, content in sorted(self.regular_files.items()):
            h = hashlib.sha256(content).hexdigest()
            with BytesIO(content) as st:
                yield (file, f"sha256={h}", str(len(content))), st, False
        for file, text in sorted(self.dist_info_files.items()):
            content = text.encode()
            h = hashlib.sha256(content).hexdigest()
            with BytesIO(content) as st:
                yield (f"{self.dist_info_dir}/{file}", f"sha256={h}", str(len(content))), st, False


WHEEL = "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
METADATA = "Metadata-Version: 2.1\nName: fancy\nVersion: 1.0.0\n"


def wheel():
    # Two differently-cased members, both land in purelib.
    return FakeWheelSource(
        "fancy",
        "1.0.0",
        {"pkg/a.py": b"# lower\n", "pkg/A.py": b"# upper\n"},
        {"WHEEL": WHEEL, "METADATA": METADATA},
    )


def schemes(base):
    return {s: str(base / s) for s in
            ("purelib", "platlib", "headers", "scripts", "data")}


def main(tmp):
    base = Path(tmp)
    for p in schemes(base).values():
        Path(p).mkdir(parents=True, exist_ok=True)

    # Target explicitly declared case-INSENSITIVE -> collision.
    insensitive = SchemeDictionaryDestination(
        schemes(base), "/py", "posix", case_sensitive=False
    )
    try:
        build_installation_plan(wheel(), insensitive, {})
    except WheelInternalCollision as exc:
        print("insensitive target collision:")
        print(" ", exc.collisions)
    else:
        raise SystemExit("expected collision on case-insensitive target")

    # Target explicitly declared case-SENSITIVE -> both install fine.
    sensitive = SchemeDictionaryDestination(
        schemes(base), "/py", "posix", case_sensitive=True
    )
    # Preflight must not flag a case-sensitive target. Physical coexistence of
    # a.py/A.py can't be demonstrated on this case-insensitive Windows box, so
    # assert against the validated plan rather than the filesystem.
    plan = build_installation_plan(wheel(), sensitive, {})
    names = sorted(e.destination_path for e in plan.files)
    print("sensitive target planned files:", names)
    assert "pkg/A.py" in names and "pkg/a.py" in names
    print("CASEFOLD CHECKS PASSED")


if __name__ == "__main__":
    import sys

    main(sys.argv[1])
