from __future__ import annotations

import textwrap
from pathlib import Path

from installer import install
from installer.destinations import SchemeDictionaryDestination
from installer.exceptions import WheelInternalCollision
from installer.sources import WheelSource
from io import BytesIO
import hashlib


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


def schemes(base):
    return {
        "purelib": str(base / "purelib"),
        "platlib": str(base / "platlib"),
        "headers": str(base / "headers"),
        "scripts": str(base / "scripts"),
        "data": str(base / "data"),
    }


def main(tmp):
    base = Path(tmp)
    for p in schemes(base).values():
        Path(p).mkdir(parents=True, exist_ok=True)

    # Single, non-conflicting member.
    def wheel():
        return FakeWheelSource(
            "fancy",
            "1.0.0",
            {"only.py": b"# new contents\n"},
            {"WHEEL": WHEEL, "METADATA": METADATA},
        )

    target = Path(schemes(base)["purelib"]) / "only.py"
    target.write_text("PRE-EXISTING")

    # overwrite_existing=False -> FileExistsError preserved
    strict = SchemeDictionaryDestination(schemes(base), "/py", "posix", overwrite_existing=False)
    try:
        install(wheel(), strict, {})
    except FileExistsError:
        print("strict: FileExistsError preserved")
    assert target.read_text() == "PRE-EXISTING"

    # overwrite_existing=True -> existing file replaced (old behaviour kept)
    lax = SchemeDictionaryDestination(schemes(base), "/py", "posix", overwrite_existing=True)
    install(wheel(), lax, {})
    assert target.read_text() == "# new contents\n"
    print("overwrite_existing=True: existing file replaced")

    # Internal collision still fatal even with overwrite_existing=True
    colliding = FakeWheelSource(
        "fancy",
        "1.0.0",
        {
            "a.py": b"# root\n",
            "fancy-1.0.0.data/platlib/a.py": b"# plat\n",
        },
        {"WHEEL": WHEEL, "METADATA": METADATA},
    )
    # point purelib and platlib at the same folder
    sd = schemes(base)
    sd["platlib"] = sd["purelib"]
    lax2 = SchemeDictionaryDestination(sd, "/py", "posix", overwrite_existing=True)
    try:
        install(colliding, lax2, {})
    except WheelInternalCollision:
        print("internal collision still fatal with overwrite_existing=True")
    else:
        raise SystemExit("expected collision")
    print("OVERWRITE CHECKS PASSED")


if __name__ == "__main__":
    import sys

    main(sys.argv[1])
