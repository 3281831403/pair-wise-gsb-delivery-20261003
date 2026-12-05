from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from hypercorn.asyncio.worker_context import WorkerContext
from hypercorn.config import Config
from hypercorn.protocol.early_hints import (
    BUDGET_EXCEEDED,
    DELIVERY_UNCONFIRMED,
    DUPLICATE_REPRESENTATION,
    EarlyHintLedger,
    parse_link_representation,
)
from hypercorn.protocol.events import InformationalResponse, Request, Response
from hypercorn.protocol.http_stream import HTTPStream
from hypercorn.typing import ConnectionState


STYLE = b"</skin.css>; rel=preload; as=style"
STYLE_REORDERED = b"</skin.css>; as=style; rel=preload"
STYLE_PRINT = b"</skin.css>; rel=preload; as=style; media=print"
STYLE_SCREEN = b"</skin.css>; rel=preload; as=style; media=screen"
STYLE_SCRIPT = b"</skin.css>; rel=preload; as=script"
STYLE_CROSS_ORIGIN = b"https://cdn.example/skin.css; rel=preload; as=style"
LARGE = b"</large.css>; rel=preload; " + b"padding" * 30
FAIL_LINK = b"</fail.css>; rel=preload; as=style"


class FakeSender:
    """Local pseudo transport recording the events actually received."""

    def __init__(self, *, fail_once: bool = False) -> None:
        self.events: list[Any] = []
        self.fail_once = fail_once
        self._failed = False

    async def __call__(self, event: Any) -> None:
        if (
            self.fail_once
            and not self._failed
            and isinstance(event, InformationalResponse)
            and any(value == FAIL_LINK for _name, value in event.headers)
        ):
            self._failed = True
            raise ConnectionError("simulated transport failure")
        self.events.append(event)


async def _open_stream(sender: FakeSender, config: Config | None = None) -> HTTPStream:
    stream = HTTPStream(
        AsyncMock(),
        config if config is not None else Config(),
        WorkerContext(None),
        AsyncMock(),
        True,
        None,
        None,
        sender,
        1,
    )
    await stream.handle(
        Request(
            stream_id=1,
            headers=[],
            http_version="2",
            method="GET",
            raw_path=b"/doc",
            state=ConnectionState({}),
        )
    )
    return stream


def _hint_blocks(sender: FakeSender) -> list[list[str]]:
    return [
        [value.decode() for _name, value in event.headers]
        for event in sender.events
        if isinstance(event, InformationalResponse)
    ]


@pytest.mark.parametrize(
    ("left", "right", "equal"),
    [
        (STYLE, STYLE_REORDERED, True),
        (STYLE, STYLE_PRINT, False),
        (STYLE_PRINT, STYLE_SCREEN, False),
        (STYLE, STYLE_SCRIPT, False),
        (STYLE, STYLE_CROSS_ORIGIN, False),
        (b"</x.css>; REL=preload; AS=style", b"</x.css>; rel=preload; as=style", True),
        (b'</x.css>; rel=preload; media="print"', b"</x.css>; rel=preload; media=print", True),
        (
            b"</x.css>; rel=preload; as=style; crossorigin",
            b"</x.css>; rel=preload; as=style",
            False,
        ),
    ],
)
def test_link_identity_preserves_meaningful_parameters(
    left: bytes, right: bytes, equal: bool
) -> None:
    assert (parse_link_representation(left).key == parse_link_representation(right).key) is equal


def test_ledger_dedupes_and_charges_only_confirmed() -> None:
    ledger = EarlyHintLedger(merge=True, max_bytes=100)
    batch = ledger.submit([STYLE, STYLE_REORDERED, STYLE_PRINT, STYLE])

    assert [representation.raw for representation in batch.links] == [STYLE, STYLE_PRINT]
    assert [record.reason for record in ledger.records if record.reason] == [
        DUPLICATE_REPRESENTATION,
        DUPLICATE_REPRESENTATION,
    ]
    assert ledger.used_bytes == 0

    ledger.confirm(batch)
    assert ledger.used_bytes == len(STYLE) + len(STYLE_PRINT)
    assert set(ledger.sent) == {
        parse_link_representation(STYLE).key,
        parse_link_representation(STYLE_PRINT).key,
    }

    retry = ledger.submit([STYLE_REORDERED])
    assert retry.links == []
    assert ledger.duplicate_records[-1].reason == DUPLICATE_REPRESENTATION


def test_ledger_budget_rejection_is_queryable() -> None:
    ledger = EarlyHintLedger(merge=True, max_bytes=40)
    batch = ledger.submit([STYLE, LARGE])

    assert [representation.raw for representation in batch.links] == [STYLE]
    rejected = ledger.rejected_records
    assert len(rejected) == 1
    assert rejected[0].raw == LARGE
    assert rejected[0].reason == BUDGET_EXCEEDED
    assert str(len(LARGE)) in (rejected[0].detail or "")
    assert ledger.reason_counts() == {BUDGET_EXCEEDED: 1}


def test_ledger_failed_delivery_is_not_sent() -> None:
    ledger = EarlyHintLedger(merge=True, max_bytes=None)
    batch = ledger.submit([FAIL_LINK])
    ledger.mark_delivery_failed(batch, ConnectionError("boom"))

    assert ledger.sent == {}
    assert ledger.used_bytes == 0
    assert len(ledger.failed_records) == 1
    assert ledger.failed_records[0].reason == DELIVERY_UNCONFIRMED

    retry = ledger.submit([FAIL_LINK])
    assert [representation.raw for representation in retry.links] == [FAIL_LINK]


@pytest.mark.asyncio
async def test_deciding_scenario_merges_budgets_and_keeps_final_link() -> None:
    sender = FakeSender()
    stream = await _open_stream(sender)

    await stream.app_send({"type": "http.response.early_hint", "links": [STYLE, STYLE]})
    await stream.app_send(
        {"type": "http.response.early_hint", "links": [STYLE_REORDERED, STYLE_PRINT, LARGE]}
    )
    final_headers = [(b"link", STYLE)]
    await stream.app_send(
        {"type": "http.response.start", "status": 200, "headers": final_headers}
    )

    assert _hint_blocks(sender) == [
        [STYLE.decode()],
        [STYLE_PRINT.decode()],
    ]

    responses = [event for event in sender.events if isinstance(event, Response)]
    assert len(responses) == 1
    assert responses[0].headers == [(b"link", STYLE)]
    assert final_headers == [(b"link", STYLE)]

    ledger = stream.early_hints
    assert [record.raw for record in ledger.sent_records] == [STYLE, STYLE_PRINT]
    assert ledger.used_bytes == len(STYLE) + len(STYLE_PRINT)
    assert [record.raw for record in ledger.duplicate_records] == [STYLE, STYLE_REORDERED]
    assert [record.raw for record in ledger.rejected_records] == [LARGE]
    assert ledger.rejected_records[0].reason == BUDGET_EXCEEDED
    assert ledger.reason_counts() == {
        DUPLICATE_REPRESENTATION: 2,
        BUDGET_EXCEEDED: 1,
    }


@pytest.mark.asyncio
async def test_within_message_duplicate_is_sent_once() -> None:
    sender = FakeSender()
    stream = await _open_stream(sender)

    await stream.app_send({"type": "http.response.early_hint", "links": [STYLE, STYLE]})

    assert _hint_blocks(sender) == [[STYLE.decode()]]
    info_events = [event for event in sender.events if isinstance(event, InformationalResponse)]
    assert len(info_events) == 1
    assert info_events[0].headers == [(b"link", STYLE)]


@pytest.mark.asyncio
async def test_quota_exhaustion_does_not_send_empty_block() -> None:
    config = Config()
    config.early_hint_max_bytes = 10
    sender = FakeSender()
    stream = await _open_stream(sender, config)

    await stream.app_send({"type": "http.response.early_hint", "links": [STYLE]})

    assert _hint_blocks(sender) == []
    assert not [event for event in sender.events if isinstance(event, InformationalResponse)]

    config = Config()
    config.early_hint_max_bytes = 40
    sender = FakeSender()
    stream = await _open_stream(sender, config)

    await stream.app_send({"type": "http.response.early_hint", "links": [STYLE]})
    await stream.app_send({"type": "http.response.early_hint", "links": [STYLE_PRINT]})

    assert _hint_blocks(sender) == [[STYLE.decode()]]


@pytest.mark.asyncio
async def test_streams_do_not_share_budget() -> None:
    config = Config()
    config.early_hint_max_bytes = 50
    sender_one, sender_two = FakeSender(), FakeSender()
    stream_one = await _open_stream(sender_one, config)
    stream_two = await _open_stream(sender_two, config)

    assert stream_one.early_hints is not stream_two.early_hints

    await stream_one.app_send({"type": "http.response.early_hint", "links": [STYLE]})
    await stream_one.app_send({"type": "http.response.early_hint", "links": [STYLE_PRINT]})
    await stream_two.app_send({"type": "http.response.early_hint", "links": [STYLE_PRINT]})

    assert _hint_blocks(sender_one) == [[STYLE.decode()]]
    assert _hint_blocks(sender_two) == [[STYLE_PRINT.decode()]]
    assert stream_one.early_hints.used_bytes == len(STYLE)
    assert stream_two.early_hints.used_bytes == len(STYLE_PRINT)
    assert [record.raw for record in stream_one.early_hints.rejected_records] == [STYLE_PRINT]
    assert stream_one.early_hints.sent.keys().isdisjoint(stream_two.early_hints.sent.keys())


@pytest.mark.asyncio
async def test_transport_failure_is_not_recorded_sent() -> None:
    config = Config()
    config.early_hint_max_bytes = None
    sender = FakeSender(fail_once=True)
    stream = await _open_stream(sender, config)

    with pytest.raises(ConnectionError):
        await stream.app_send({"type": "http.response.early_hint", "links": [FAIL_LINK]})

    assert _hint_blocks(sender) == []
    assert stream.early_hints.sent == {}
    assert stream.early_hints.used_bytes == 0
    assert stream.early_hints.failed_records[0].reason == DELIVERY_UNCONFIRMED

    await stream.app_send({"type": "http.response.early_hint", "links": [STYLE]})
    await stream.app_send({"type": "http.response.early_hint", "links": [FAIL_LINK]})

    assert _hint_blocks(sender) == [[STYLE.decode()], [FAIL_LINK.decode()]]
    assert [record.raw for record in stream.early_hints.sent_records] == [STYLE, FAIL_LINK]


@pytest.mark.asyncio
async def test_disabled_controls_keep_legacy_passthrough_contract() -> None:
    config = Config()
    config.early_hint_merge = False
    config.early_hint_max_bytes = None
    sender = FakeSender()
    stream = await _open_stream(sender, config)

    assert stream.early_hints.passthrough is True

    await stream.app_send({"type": "http.response.early_hint", "links": [STYLE, STYLE]})
    await stream.app_send(
        {"type": "http.response.early_hint", "links": [STYLE_REORDERED, STYLE_PRINT, LARGE]}
    )

    assert _hint_blocks(sender) == [
        [STYLE.decode(), STYLE.decode()],
        [STYLE_REORDERED.decode(), STYLE_PRINT.decode(), LARGE.decode()],
    ]
    assert stream.early_hints.records == []


@pytest.mark.asyncio
async def test_single_hint_keeps_legacy_wire_shape() -> None:
    sender = FakeSender()
    stream = await _open_stream(sender)

    await stream.app_send(
        {
            "type": "http.response.early_hint",
            "links": [b'  </style.css>; rel="preload"; as="style"  '],
        }
    )

    expected = b'</style.css>; rel="preload"; as="style"'.decode()
    assert _hint_blocks(sender) == [[expected]]
