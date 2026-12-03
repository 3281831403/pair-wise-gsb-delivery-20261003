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
        self.dist_info_files = {
            k: textwrap.dedent(v.decode() if isinstance(v, bytes) else v)
            for k, v in dist_info_files.items()
        }
        self.regular_files = {
            k: textwrap.dedent(v.decode()).encode() for k, v in regular_files.items()
        }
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


def main(tmp):
    base = Path(tmp)
    sd = {s: str(base / s) for s in
          ("purelib", "platlib", "headers", "scripts", "data")}
    for p in sd.values():
        Path(p).mkdir(parents=True, exist_ok=True)

    # A data/scripts file named "mytool" collides with the generated console
    # script of the same name in the scripts scheme.
    src = FakeWheelSource(
        "fancy",
        "1.0.0",
        {"fancy-1.0.0.data/scripts/mytool": b"#!python\n# hand-written\n"},
        {
            "WHEEL": WHEEL,
            "METADATA": METADATA,
            "entry_points.txt": (
                "[console_scripts]\nmytool = fancy:main\n"
            ),
        },
    )
    dest = SchemeDictionaryDestination(sd, "/py", "posix")
    try:
        build_installation_plan(src, dest, {})
    except WheelInternalCollision as exc:
        print("script/file collision:")
        for pair in exc.collisions:
            print(" ", pair)
    else:
        raise SystemExit("expected script collision")
    print("SCRIPT INDEX CHECK PASSED")


if __name__ == "__main__":
    import sys

    main(sys.argv[1])
