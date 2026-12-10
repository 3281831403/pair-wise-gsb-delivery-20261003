#
# This file is part of LiteICLink.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

"""Reference clock monitoring.

The implementation lives in :mod:`liteiclink.serdes.common`; this module gives it a dedicated
import path.
"""

from liteiclink.serdes.common import (
    ClockReferenceMonitor,
    DualClockMonitor,
    DualReferenceClockMonitor,
    RefClockMonitor,
    ReferenceClockMonitor,
    ReferenceMonitor,
)

__all__ = [
    "ReferenceClockMonitor",
    "RefClockMonitor",
    "ReferenceMonitor",
    "DualReferenceClockMonitor",
    "DualClockMonitor",
    "ClockReferenceMonitor",
]
