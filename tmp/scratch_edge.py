from __future__ import annotations

from pathlib import Path

from installer._core import FilePlan, build_installation_plan
from installer.destinations import SchemeDictionaryDestination
from installer.exceptions import WheelInternalCollision


def main(tmp):
    base = Path(tmp)
    sd = {s: str(base / s) for s in
          ("purelib", "platlib", "headers", "scripts", "data")}
    for p in sd.values():
        Path(p).mkdir(parents=True, exist_ok=True)

    # 1) Multiple collisions are all collected in one report.
    shared = base / "shared"
    shared.mkdir(exist_ok=True)
    sd2 = dict(sd)
    sd2["purelib"] = str(shared)
    sd2["platlib"] = str(shared)
    dest = SchemeDictionaryDestination(sd2, "/py", "posix")
    files = (
        FilePlan("a.py", "purelib", "a.py", False),
        FilePlan("d.data/platlib/a.py", "platlib", "a.py", False),
        FilePlan("b.py", "purelib", "b.py", False),
        FilePlan("d.data/platlib/b.py", "platlib", "b.py", False),
    )
    try:
        dest.preflight(
            root_scheme="purelib",
            record_file_path="d-1.0.dist-info/RECORD",
            scripts=(),
            files=files,
            additional_metadata={},
        )
    except WheelInternalCollision as exc:
        print("multi-collision count:", len(exc.collisions))
        assert len(exc.collisions) == 2
    else:
        raise SystemExit("expected 2 collisions")

    # 2) additional_metadata colliding with a wheel member is detected.
    dest3 = SchemeDictionaryDestination(sd, "/py", "posix")
    files3 = (FilePlan("d-1.0.dist-info/INSTALLER", "purelib",
                       "d-1.0.dist-info/INSTALLER", False),)
    try:
        dest3.preflight(
            root_scheme="purelib",
            record_file_path="d-1.0.dist-info/RECORD",
            scripts=(),
            files=files3,
            additional_metadata={"INSTALLER": b"tool"},
        )
    except WheelInternalCollision as exc:
        print("metadata collision:", exc.collisions)
    else:
        raise SystemExit("expected metadata collision")

    # 3) destdir: distinct scheme roots but same absolute path after destdir
    #    staging still collides.
    staging = base / "staging"
    staging.mkdir(exist_ok=True)
    sd4 = dict(sd)
    sd4["purelib"] = str(base / "root1" / "lib")
    sd4["platlib"] = str(base / "root1" / "lib")  # same real lib dir
    Path(sd4["purelib"]).mkdir(parents=True, exist_ok=True)
    dest4 = SchemeDictionaryDestination(sd4, "/py", "posix", destdir=str(staging))
    files4 = (
        FilePlan("a.py", "purelib", "a.py", False),
        FilePlan("d.data/platlib/a.py", "platlib", "a.py", False),
    )
    try:
        dest4.preflight(
            root_scheme="purelib",
            record_file_path="d-1.0.dist-info/RECORD",
            scripts=(),
            files=files4,
            additional_metadata={},
        )
    except WheelInternalCollision as exc:
        print("destdir collision target:", exc.collisions[0][2])
        assert str(staging) in exc.collisions[0][2]
    else:
        raise SystemExit("expected destdir collision")

    print("EDGE CHECKS PASSED")


if __name__ == "__main__":
    import sys

    main(sys.argv[1])
