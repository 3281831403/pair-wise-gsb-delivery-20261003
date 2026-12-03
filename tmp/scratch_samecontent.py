from __future__ import annotations

import textwrap
from pathlib import Path
from io import BytesIO
import hashlib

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
IDENTICAL = b"# exactly the same bytes\n"


def main(tmp):
    base = Path(tmp)
    sd = {s: str(base / s) for s in
          ("purelib", "platlib", "headers", "scripts", "data")}
    for p in sd.values():
        Path(p).mkdir(parents=True, exist_ok=True)
    # purelib and platlib intentionally the same; two members, identical bytes.
    sd["platlib"] = sd["purelib"]

    src = FakeWheelSource(
        "fancy",
        "1.0.0",
        {"a.py": IDENTICAL, "fancy-1.0.0.data/platlib/a.py": IDENTICAL},
        {"WHEEL": WHEEL, "METADATA": METADATA},
    )
    dest = SchemeDictionaryDestination(sd, "/py", "posix")
    try:
        build_installation_plan(src, dest, {})
    except WheelInternalCollision as exc:
        print("identical-content collision still reported:")
        print(" ", exc.collisions)
    else:
        raise SystemExit("expected collision even for identical content")
    print("SAME-CONTENT POLICY CHECK PASSED")


if __name__ == "__main__":
    import sys

    main(sys.argv[1])
