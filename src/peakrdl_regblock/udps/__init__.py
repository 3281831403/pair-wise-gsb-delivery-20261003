from .rw_buffering import BufferWrites, WBufferTrigger
from .rw_buffering import BufferReads, RBufferTrigger
from .extended_swacc import ReadSwacc, WriteSwacc
from .fixedpoint import IntWidth, FracWidth
from .signed import IsSigned
from .queue_aliases import (
    QUEUE_BOOL_UDPS,
    QUEUE_CANCEL_UDPS,
    QUEUE_DEPTH_UDPS,
    QUEUE_REGISTER_BOOL_UDPS,
    QUEUE_SINGLEPULSE_DEPTH_UDPS,
)

ALL_UDPS = [
    BufferWrites,
    WBufferTrigger,
    BufferReads,
    RBufferTrigger,
    ReadSwacc,
    WriteSwacc,
    IntWidth,
    FracWidth,
    IsSigned,
]

ALL_UDPS.extend(QUEUE_BOOL_UDPS)
ALL_UDPS.extend(QUEUE_DEPTH_UDPS)
ALL_UDPS.extend(QUEUE_SINGLEPULSE_DEPTH_UDPS)
ALL_UDPS.extend(QUEUE_CANCEL_UDPS)
ALL_UDPS.extend(QUEUE_REGISTER_BOOL_UDPS)
