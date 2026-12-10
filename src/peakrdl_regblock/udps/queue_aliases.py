from typing import Any

from systemrdl.udp import UDPDefinition
from systemrdl.component import Field, Reg
from systemrdl.node import Node

from ..singlepulse_queue import (
    REGISTER_QUEUE_BOOL_PROPS,
    REGISTER_QUEUE_DEPTH_PROPS,
    SINGLEPULSE_QUEUE_BOOL_PROPS,
    SINGLEPULSE_QUEUE_CANCEL_PROPS,
    SINGLEPULSE_QUEUE_DEPTH_PROPS,
)


def _make_bool_udp(udp_name: str):
    class QueueBoolUDP(UDPDefinition):
        name = udp_name
        valid_components = {Field, Reg}
        valid_type = bool

        def get_unassigned_default(self, node: Node) -> Any:
            return False

    QueueBoolUDP.__name__ = "QueueBool_" + udp_name
    return QueueBoolUDP


def _make_depth_udp(udp_name: str):
    class QueueDepthUDP(UDPDefinition):
        name = udp_name
        valid_components = {Field, Reg}
        valid_type = int

        def validate(self, node: Node, value: Any) -> None:
            if isinstance(value, int) and value < 0:
                self.msg.error(
                    f"'{self.name}' shall be a non-negative queue depth.",
                    self.get_src_ref(node),
                )

        def get_unassigned_default(self, node: Node) -> Any:
            return 0

    QueueDepthUDP.__name__ = "QueueDepth_" + udp_name
    return QueueDepthUDP


QUEUE_BOOL_UDPS = [
    _make_bool_udp(name)
    for name in (
        SINGLEPULSE_QUEUE_BOOL_PROPS
    )
]

QUEUE_DEPTH_UDPS = [
    _make_depth_udp(name)
    for name in (
        REGISTER_QUEUE_DEPTH_PROPS
    )
]

QUEUE_SINGLEPULSE_DEPTH_UDPS = [
    _make_depth_udp(name)
    for name in (
        SINGLEPULSE_QUEUE_DEPTH_PROPS
    )
]

QUEUE_CANCEL_UDPS = [
    _make_bool_udp(name)
    for name in (
        SINGLEPULSE_QUEUE_CANCEL_PROPS
    )
]

QUEUE_REGISTER_BOOL_UDPS = [
    _make_bool_udp(name)
    for name in (
        REGISTER_QUEUE_BOOL_PROPS
    )
]
