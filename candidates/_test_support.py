"""Shared helpers for the candidate-checker test suite."""

from __future__ import annotations

import os
from pathlib import Path

# The sandbox may not allow writes to the OS default temp directory, so tests
# create temporary files under the repository's writable ``tmp`` folder.
WORKSPACE_TMP = Path(__file__).resolve().parents[1] / "tmp"
WORKSPACE_TMP.mkdir(parents=True, exist_ok=True)

# Absolute path to the Rocq/Coq installation shipped with this environment, if
# it can be located.  Tests skip real-driver cases when it is unavailable.
_CANDIDATES_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_TOOLCHAIN = _CANDIDATES_ROOT.parents[2] / "tools" / "rocq"
ROCQ_ROOT = Path(os.environ.get("ALECTRYON_ROCQ_ROOT", _DEFAULT_TOOLCHAIN))
COQC = ROCQ_ROOT / "bin" / "coqc.exe"
COQLIB = ROCQ_ROOT / "lib" / "coq"

HAVE_ROCQ = COQC.exists() and COQLIB.exists()
