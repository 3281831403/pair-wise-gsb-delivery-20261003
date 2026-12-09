"""Compute real Coq sentence ranges and goals for the repartition exercise.

Run directly to (re)generate the checked-in golden annotation::

    python _ground_truth.py

The driver (VsRocq) can be slow on a loaded machine, so this script is kept
separate from the fast unit tests; the tests consume the JSON it produces.
"""

import json
import os
import sys
from pathlib import Path

from alectryon.json import PlainSerializer
from alectryon.serapi import SerAPI

HERE = Path(__file__).resolve().parent


def annotate_file(name: str):
    source = (HERE / name).read_text(encoding="utf-8")
    # This toolchain ships SerAPI without a compiled-in default Coq library
    # path, so pass ``--coqlib`` explicitly (it starts far faster than the
    # VsRocq LSP server on a loaded machine).
    coqlib = os.environ.get(
        "COQLIB",
        str(Path(__import__("shutil").which("coqc")).parent.parent
            / "lib" / "coq"))
    with SerAPI(args=(f"--coqlib={coqlib}",), fpath=HERE / name) as api:
        return api.run(source)


def main():
    out = {}
    for name in ("list_lemma.v", "list_lemma_unfinished.v"):
        out[name] = PlainSerializer.encode(annotate_file(name))
    target = HERE / "ground_truth.json"
    target.write_text(json.dumps(out, indent=2, ensure_ascii=False),
                      encoding="utf-8")
    print(f"Wrote {target}")


if __name__ == "__main__":
    sys.exit(main())
