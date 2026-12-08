"""Convenience entry point for the Coq Exercise Lab acceptance verification.

Usage:
    .venv\\Scripts\\python.exe verify_exercises.py

Equivalent to ``python -m coqexercise verify``.  Writes
``exercise_evidence/exercise_report.json`` and
``exercise_evidence/EXERCISE_EVIDENCE.md`` and exits non-zero if any
acceptance check fails.
"""

from coqexercise.cli import main


if __name__ == "__main__":
    raise SystemExit(main(["verify"]))
