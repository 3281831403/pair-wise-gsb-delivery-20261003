"""Observable stages and delivery evidence for asynchronous publishes.

The JetStream async publisher uses these values to decide whether a failed
send is known not to have reached the transport or may still produce a late
acknowledgement for the same attempt.
"""

from __future__ import annotations

import contextvars
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional, Tuple


class PublishStage(str, Enum):
    """Lifecycle stage of one asynchronous publish attempt."""

    WAITING_FOR_SLOT = "waiting_for_slot"
    REGISTERED = "registered"
    DISPATCHING = "dispatching"
    WRITE_STARTED = "write_started"
    WRITE_COMPLETED = "write_completed"
    FLUSH_COMPLETED = "flush_completed"
    REJECTED_BEFORE_WRITE = "rejected_before_write"
    INTERRUPTED_AFTER_WRITE = "interrupted_after_write"
    ACK_PENDING = "ack_pending"
    ACKED = "acked"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class PublishSendEvidence:
    """Boundary evidence collected while one publish is written."""

    stage: PublishStage = PublishStage.REGISTERED
    write_attempted: bool = False
    write_completed: bool = False
    flush_completed: bool = False
    error: Optional[BaseException] = None

    def mark(self, stage: PublishStage | str, **changes: Any) -> "PublishSendEvidence":
        if not isinstance(stage, PublishStage):
            stage = PublishStage(stage)
        self.stage = stage
        for name, value in changes.items():
            setattr(self, name, value)
        return self


_send_evidence: contextvars.ContextVar[Optional[PublishSendEvidence]] = contextvars.ContextVar(
    "nats_publish_send_evidence",
    default=None,
)


def begin_send_evidence() -> Tuple[PublishSendEvidence, contextvars.Token[Optional[PublishSendEvidence]]]:
    evidence = PublishSendEvidence(stage=PublishStage.DISPATCHING)
    token = _send_evidence.set(evidence)
    return evidence, token


def reset_send_evidence(token: contextvars.Token[Optional[PublishSendEvidence]]) -> None:
    _send_evidence.reset(token)


def record_send_stage(stage: PublishStage | str, **changes: Any) -> Optional[PublishSendEvidence]:
    evidence = _send_evidence.get()
    if evidence is not None:
        evidence.mark(stage, **changes)
    return evidence


def annotate_send_error(
    error: BaseException,
    stage: PublishStage | str,
    **changes: Any,
) -> BaseException:
    record_send_stage(stage, error=error, **changes)
    stage_value = stage.value if isinstance(stage, PublishStage) else str(stage)
    annotations = {
        "nats_publish_stage": stage_value,
        "nats_write_attempted": bool(changes.get("write_attempted", False)),
        "nats_write_completed": bool(changes.get("write_completed", False)),
        "nats_flush_completed": bool(changes.get("flush_completed", False)),
    }
    for name, value in annotations.items():
        try:
            setattr(error, name, value)
        except (AttributeError, TypeError):
            pass
    return error
