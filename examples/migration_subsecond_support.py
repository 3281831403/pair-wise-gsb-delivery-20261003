"""Importable business function used by the deterministic migration demo."""

from __future__ import annotations

from rq import get_current_job

BUSINESS_SEEN_KEY = 'demo:business-seen'


def record_business_sighting(label: str) -> str:
    """Records the label in the same Redis double used by the demo."""
    current_job = get_current_job()
    current_job.connection.rpush(BUSINESS_SEEN_KEY, label)
    return label
