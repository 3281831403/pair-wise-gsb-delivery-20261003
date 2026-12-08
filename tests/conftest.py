"""Shared pytest fixtures for the Coq Exercise Lab tests.

The Coq-backed tests share one persistent ``coqtop`` process for the whole
pytest session, mirroring the tool's own session-reuse requirement.  Tests
that only exercise the lexer/parser do not need Coq.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def toolchain():
    from coqexercise.discovery import discover_toolchain

    try:
        return discover_toolchain()
    except FileNotFoundError as exc:  # pragma: no cover - environment without Coq
        pytest.skip(f"Coq toolchain unavailable: {exc}")


@pytest.fixture(scope="session")
def coq_session(toolchain):
    from coqexercise.session import CoqSession

    session = CoqSession(toolchain=toolchain, timeout=45.0)
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(scope="session")
def exercise_root() -> Path:
    return ROOT
