from __future__ import annotations

import logging

from uvicorn.logging import AccessFormatter


def _record(args: tuple[object, ...]) -> logging.LogRecord:
    return logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=" ".join(["%s"] * len(args)),
        args=args,
        exc_info=None,
    )


def test_access_formatter_keeps_original_five_argument_output() -> None:
    formatter = AccessFormatter(fmt="%(client_addr)s - %(request_line)s %(status_code)s", use_colors=False)
    record = _record(("127.0.0.1:8001", "GET", "/", "1.1", 200))

    assert formatter.format(record) == '127.0.0.1:8001 - GET / HTTP/1.1 200 OK'


def test_access_formatter_renders_seven_argument_end_record() -> None:
    formatter = AccessFormatter(fmt="%(message)s", use_colors=False)
    record = _record(("127.0.0.1:8001", "GET", "/", "1.1", 200, 0.125, "complete"))

    formatted = formatter.format(record)
    assert '127.0.0.1:8001 - "GET / HTTP/1.1" 200 elapsed=0.125000s reason=complete' in formatted


def test_access_formatter_end_record_unknown_status() -> None:
    formatter = AccessFormatter(fmt="%(message)s", use_colors=False)
    record = _record(("127.0.0.1:8001", "GET", "/", "1.1", 599, 0.0, "disconnected"))

    formatted = formatter.format(record)
    assert '599 elapsed=0.000000s reason=disconnected' in formatted


def test_access_formatter_end_record_zero_status() -> None:
    formatter = AccessFormatter(fmt="%(message)s", use_colors=False)
    record = _record(("127.0.0.1:8001", "POST", "/", "1.1", 0, 0.001, "disconnected"))

    formatted = formatter.format(record)
    assert '127.0.0.1:8001 - "POST / HTTP/1.1" 0 elapsed=0.001000s reason=disconnected' in formatted
