from __future__ import annotations

import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from conftest import mock_wheel  # noqa: E402

from installer import install  # noqa: E402
from installer.destinations import SchemeDictionaryDestination  # noqa: E402
from installer.utils import SCHEME_NAMES  # noqa: E402


def main(tmp):
    base = Path(tmp)
    base.mkdir(parents=True, exist_ok=True)
    wheel = mock_wheel(base, "fancy")
    scheme_dict = {s: str(base / s) for s in SCHEME_NAMES}
    for p in scheme_dict.values():
        Path(p).mkdir(parents=True, exist_ok=True)
    dest = SchemeDictionaryDestination(scheme_dict, "/my/python", "posix")

    from installer.sources import WheelFile

    with WheelFile.open(wheel) as source:
        install(source, dest, {"INSTALLER": b"scratch 1.0\n"})

    record = Path(scheme_dict["purelib"]) / "fancy-1.0.0.dist-info" / "RECORD"
    lines = sorted(record.read_text().splitlines())
    print("RECORD entries:")
    for line in lines:
        print(" ", line.split(",")[0])
    names = {line.split(",")[0] for line in lines}
    def ends_with(suffix):
        return any(name.replace("\\", "/").endswith(suffix) for name in names)

    for suffix in (
        "fancy/__init__.py",
        "fancy/__main__.py",
        "data/fancy/data.py",
        "fancy-1.0.0.dist-info/top_level.txt",
        "fancy-1.0.0.dist-info/entry_points.txt",
        "fancy-1.0.0.dist-info/WHEEL",
        "fancy-1.0.0.dist-info/METADATA",
        "fancy-1.0.0.dist-info/INSTALLER",
        "fancy-1.0.0.dist-info/RECORD",
        "scripts/fancy",
        "scripts/fancy-gui",
    ):
        assert ends_with(suffix), suffix
    assert len(names) == 11, names
    assert (Path(scheme_dict["purelib"]) / "fancy-1.0.0.dist-info" /
            "INSTALLER").read_bytes() == b"scratch 1.0\n"
    print("RECORD + additional metadata OK")


if __name__ == "__main__":
    main(sys.argv[1])
