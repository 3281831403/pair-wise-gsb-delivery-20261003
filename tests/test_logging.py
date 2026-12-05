from __future__ import annotations

import logging
import os
import time

import pytest

from hypercorn.config import Config
from hypercorn.logging import AccessLogAtoms, Logger
from hypercorn.typing import HTTPScope, ResponseEndPhase, ResponseSummary


@pytest.mark.parametrize(
    "target, expected_name, expected_handler_type",
    [
        ("-", "hypercorn.access", logging.StreamHandler),
        ("/tmp/path", "hypercorn.access", logging.FileHandler),
        (logging.getLogger("test_special"), "test_special", None),
        (None, None, None),
    ],
)
def test_access_logger_init(
    target: logging.Logger | str | None,
    expected_name: str | None,
    expected_handler_type: type[logging.Handler] | None,
) -> None:
    config = Config()
    config.accesslog = target
    config.access_log_format = "%h"
    logger = Logger(config)
    assert logger.access_log_format == "%h"
    assert logger.getEffectiveLevel() == logging.INFO
    if target is None:
        assert logger.access_logger is None
    elif expected_name is None:
        assert logger.access_logger.handlers == []
    else:
        assert logger.access_logger.name == expected_name
        if expected_handler_type is None:
            assert logger.access_logger.handlers == []
        else:
            assert isinstance(logger.access_logger.handlers[0], expected_handler_type)


@pytest.mark.parametrize(
    "level, expected",
    [
        (logging.getLevelName(level_name), level_name)
        for level_name in range(logging.DEBUG, logging.CRITICAL + 1, 10)
    ],
)
def test_loglevel_option(level: str | None, expected: int) -> None:
    config = Config()
    config.loglevel = level
    logger = Logger(config)
    assert logger.error_logger.getEffectiveLevel() == expected


@pytest.fixture(name="response")
def _response_scope() -> dict:
    return {"status": 200, "headers": [(b"Content-Length", b"5"), (b"X-Hypercorn", b"Hypercorn")]}


def test_access_log_standard_atoms(http_scope: HTTPScope, response: ResponseSummary) -> None:
    atoms = AccessLogAtoms(http_scope, response, 0.000_023)
    assert atoms["h"] == "127.0.0.1:80"
    assert atoms["l"] == "-"
    assert time.strptime(atoms["t"], "[%d/%b/%Y:%H:%M:%S %z]")
    assert int(atoms["s"]) == 200
    assert atoms["m"] == "GET"
    assert atoms["U"] == "/"
    assert atoms["q"] == "a=b"
    assert atoms["H"] == "2"
    assert int(atoms["b"]) == 5
    assert int(atoms["B"]) == 5
    assert atoms["f"] == "hypercorn"
    assert atoms["a"] == "Hypercorn"
    assert atoms["p"] == f"<{os.getpid()}>"
    assert atoms["not-atom"] == "-"
    assert int(atoms["T"]) == 0
    assert int(atoms["D"]) == 23
    assert atoms["L"] == "0.000023"
    assert atoms["r"] == "GET / 2"
    assert atoms["R"] == "GET /?a=b 2"
    assert atoms["Uq"] == "/?a=b"
    assert atoms["st"] == "OK"


def test_access_log_header_atoms(http_scope: HTTPScope, response: ResponseSummary) -> None:
    atoms = AccessLogAtoms(http_scope, response, 0)
    assert atoms["{X-Hypercorn}i"] == "Hypercorn"
    assert atoms["{X-HYPERCORN}i"] == "Hypercorn"
    assert atoms["{not-atom}i"] == "-"
    assert atoms["{X-Hypercorn}o"] == "Hypercorn"
    assert atoms["{X-HYPERCORN}o"] == "Hypercorn"


def test_access_no_log_header_atoms(http_scope: HTTPScope) -> None:
    atoms = AccessLogAtoms(http_scope, {"status": 200, "headers": []}, 0)
    assert atoms["{X-Hypercorn}i"] == "Hypercorn"
    assert atoms["{X-HYPERCORN}i"] == "Hypercorn"
    assert atoms["{not-atom}i"] == "-"
    assert not any(key.startswith("{") and key.endswith("}o") for key in atoms.keys())


def test_access_log_environ_atoms(http_scope: HTTPScope, response: ResponseSummary) -> None:
    os.environ["Random"] = "Environ"
    atoms = AccessLogAtoms(http_scope, response, 0)
    assert atoms["{random}e"] == "Environ"


def test_nonstandard_status_code(http_scope: HTTPScope) -> None:
    atoms = AccessLogAtoms(http_scope, {"status": 441, "headers": []}, 0)
    assert atoms["st"] == "<???441???>"


def test_access_log_response_evidence_atoms(http_scope: HTTPScope) -> None:
    response: ResponseSummary = {
        "status": 200,
        "headers": [],
        "response_attempted_body_bytes": 7,
        "response_sent_body_bytes": 2,
        "response_end_phase": ResponseEndPhase.PARTIAL_BODY,
    }
    atoms = AccessLogAtoms(http_scope, response, 0.000_023)
    assert atoms["s"] == "200"  # app status is preserved
    assert atoms["ab"] == "7"
    assert atoms["sb"] == "2"
    assert atoms["ev"] == "partial-body"
    assert atoms["su"] == "-"
    # Descriptive brace atoms expose the same evidence.
    assert atoms["{resp-attempted-body-bytes}v"] == "7"
    assert atoms["{resp-sent-body-bytes}v"] == "2"
    assert atoms["{resp-end-phase}v"] == "partial-body"


def test_access_log_body_suppression_atom(http_scope: HTTPScope) -> None:
    response: ResponseSummary = {
        "status": 200,
        "headers": [],
        "response_attempted_body_bytes": 7,
        "response_sent_body_bytes": 0,
        "response_end_phase": ResponseEndPhase.COMPLETE,
        "response_body_suppression": "head",
    }
    atoms = AccessLogAtoms(http_scope, response, 0)
    assert atoms["ab"] == "7"
    assert atoms["sb"] == "0"
    assert atoms["ev"] == "complete"
    assert atoms["su"] == "head"
    assert atoms["{resp-body-suppression}v"] == "head"


def test_access_log_evidence_defaults_when_absent(
    http_scope: HTTPScope, response: ResponseSummary
) -> None:
    # Summaries built without evidence keep the original behaviour and atoms.
    atoms = AccessLogAtoms(http_scope, response, 0)
    assert atoms["ab"] == "-"
    assert atoms["sb"] == "-"
    assert atoms["ev"] == "-"
    assert atoms["su"] == "-"


def test_access_log_evidence_not_resettled(http_scope: HTTPScope) -> None:
    response: ResponseSummary = {
        "status": 200,
        "headers": [],
        "response_attempted_body_bytes": 5,
        "response_sent_body_bytes": 5,
        "response_end_phase": ResponseEndPhase.COMPLETE,
    }
    first = AccessLogAtoms(http_scope, response, 0)
    second = AccessLogAtoms(http_scope, response, 0)
    # Re-reading an existing record must not mutate or double count the totals.
    assert first["sb"] == second["sb"] == "5"
    assert first["ab"] == second["ab"] == "5"
    assert response["response_sent_body_bytes"] == 5
    assert response["response_attempted_body_bytes"] == 5
