from __future__ import annotations

import hashlib
import textwrap
from io import BytesIO
from pathlib import Path

from installer import install
from installer._core import build_installation_plan
from installer.destinations import SchemeDictionaryDestination
from installer.exceptions import WheelInternalCollision
from installer.sources import WheelSource


def hash_and_size(data):
    digest = hashlib.sha256(data).hexdigest()
    return digest, len(data)


class FakeWheelSource(WheelSource):
    def __init__(self, *, distribution, version, regular_files, dist_info_files):
        super().__init__(distribution, version)
        self.dist_info_files = {
            file: textwrap.dedent(content.decode("utf-8"))
            for file, content in dist_info_files.items()
        }
        self.regular_files = {
            file: textwrap.dedent(content.decode("utf-8")).encode("utf-8")
            for file, content in regular_files.items()
        }
        _records = [record for record, _, _ in self.get_contents()]
        self.dist_info_files["RECORD"] = "\n".join(
            sorted(
                ",".join([file, "sha256=" + h, str(size)])
                for file, h, size in _records
            )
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
            h, size = hash_and_size(content)
            with BytesIO(content) as stream:
                yield (file, f"sha256={h}", str(size)), stream, False
        for file, text in sorted(self.dist_info_files.items()):
            content = text.encode("utf-8")
            h, size = hash_and_size(content)
            record = (
                self.dist_info_dir + "/" + file,
                f"sha256={h}",
                str(size),
            )
            with BytesIO(content) as stream:
                yield record, stream, False


WHEEL = b"""\
Wheel-Version: 1.0
Generator: magic (1.0.0)
Root-Is-Purelib: true
Tag: py3-none-any
"""

METADATA = b"""\
Metadata-Version: 2.1
Name: fancy
Version: 1.0.0
"""


def make_source():
    return FakeWheelSource(
        distribution="fancy",
        version="1.0.0",
        regular_files={
            # package-root member -> purelib (root scheme is purelib)
            "a.py": b"# root member, lands in purelib\n",
            # .data/platlib member -> platlib
            "fancy-1.0.0.data/platlib/a.py": b"# platlib member\n",
        },
        dist_info_files={"WHEEL": WHEEL, "METADATA": METADATA},
    )


def main(tmp: str):
    base = Path(tmp)
    shared = base / "shared"
    other = base / "other"
    for p in (shared, other):
        p.mkdir(parents=True, exist_ok=True)

    # Case 1: purelib and platlib intentionally point at the SAME location.
    dest_same = SchemeDictionaryDestination(
        scheme_dict={
            "purelib": str(shared),
            "platlib": str(shared),
            "headers": str(base / "headers"),
            "scripts": str(base / "scripts"),
            "data": str(base / "data"),
        },
        interpreter="/my/python",
        script_kind="posix",
    )

    source = make_source()
    try:
        build_installation_plan(source, dest_same, {})
    except WheelInternalCollision as exc:
        print("COLLISION REPORT:")
        print(str(exc))
        print("collisions attr:", exc.collisions)
    else:
        raise SystemExit("expected WheelInternalCollision")

    # Nothing should have been created inside the shared target.
    written = list(shared.rglob("*"))
    print("entries created under shared target:", written)
    assert written == [], written

    # install() must also raise before writing.
    source2 = make_source()
    try:
        install(source2, dest_same, {})
    except WheelInternalCollision:
        print("install() raised WheelInternalCollision as expected")
    assert list(shared.rglob("*")) == []

    # Case 2: distinct targets -> full install succeeds.
    dest_diff = SchemeDictionaryDestination(
        scheme_dict={
            "purelib": str(shared),
            "platlib": str(other),
            "headers": str(base / "headers2"),
            "scripts": str(base / "scripts2"),
            "data": str(base / "data2"),
        },
        interpreter="/my/python",
        script_kind="posix",
    )
    source3 = make_source()
    install(source3, dest_diff, {})
    print("shared/a.py:", (shared / "a.py").exists())
    print("other/a.py:", (other / "a.py").exists())
    assert (shared / "a.py").is_file()
    assert (other / "a.py").is_file()
    print("ALL SCRATCH CHECKS PASSED")


if __name__ == "__main__":
    import sys

    main(sys.argv[1])
