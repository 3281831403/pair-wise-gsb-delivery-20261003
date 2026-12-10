from typing import TYPE_CHECKING, List, Optional, Tuple, Union

from systemrdl.node import FieldNode, RegNode

from ..utils import clog2, get_indexed_path

if TYPE_CHECKING:
    from ..exporter import RegblockExporter


# A singlepulse command queue can be enabled with any of these property names.
# The aliases are intentionally accepted here so that designs can use the
# spelling that best matches their local conventions.
SINGLEPULSE_QUEUE_BOOL_PROPS = (
    "singlepulse_buffer",
    "singlepulse_buffered",
    "singlepulse_queue",
    "singlepulse_fifo",
    "singlepulse_handshake",
    "singlepulse_ready_valid",
    "buffer_singlepulse",
    "buffered_singlepulse",
    "queued_singlepulse",
    "queue_singlepulse",
    "pulse_buffer",
    "pulse_queue",
    "command_buffer",
    "command_queue",
    "cmd_buffer",
    "cmd_queue",
    "sp_buffer",
    "sp_queue",
)

SINGLEPULSE_QUEUE_DEPTH_PROPS = (
    "singlepulse_capacity",
    "singlepulse_depth",
    "singlepulse_buffer_depth",
    "singlepulse_buffer_size",
    "singlepulse_fifo_depth",
    "singlepulse_fifo_size",
    "singlepulse_queue_depth",
    "singlepulse_queue_size",
    "command_buffer_depth",
    "command_capacity",
    "command_queue_depth",
    "command_queue_size",
    "cmd_buffer_depth",
    "cmd_capacity",
    "cmd_queue_depth",
    "cmd_queue_size",
    "pulse_buffer_depth",
    "pulse_capacity",
    "pulse_queue_depth",
    "pulse_queue_size",
    "sp_buffer_depth",
    "sp_queue_depth",
)

SINGLEPULSE_QUEUE_CANCEL_PROPS = (
    "singlepulse_cancel",
    "singlepulse_queue_cancel",
    "buffer_cancel",
    "command_cancel",
    "cmd_cancel",
    "pulse_cancel",
    "queue_cancel",
)

REGISTER_QUEUE_BOOL_PROPS = (
    "wbuffer_queue",
    "wbuffer_fifo",
    "write_buffer_queue",
    "write_buffer_fifo",
    "buffer_write_queue",
    "buffered_write_queue",
)

REGISTER_QUEUE_DEPTH_PROPS = (
    "wbuffer_capacity",
    "wbuffer_depth",
    "wbuffer_queue_depth",
    "wbuffer_queue_size",
    "wbuffer_size",
    "write_buffer_capacity",
    "write_buffer_depth",
    "write_buffer_queue_depth",
    "write_buffer_queue_size",
    "write_buffer_size",
    "buffer_writes_capacity",
    "buffer_writes_depth",
    "buffer_writes_queue_depth",
)

REGISTER_QUEUE_CANCEL_PROPS = (
    "wbuffer_cancel",
    "write_buffer_cancel",
    "buffer_writes_cancel",
    "queue_cancel",
)

# Names of the handshake members added to the field's hardware interface.
READY_INPUT_NAMES = (
    "ready",
    "accept",
    "ack",
    "advance",
)
CANCEL_INPUT_NAMES = (
    "cancel",
    "flush",
)
VALID_OUTPUT_NAMES = (
    "valid",
    "req",
)
STATUS_OUTPUT_NAMES = (
    "accepted",
    "enqueued",
    "full",
    "pending",
    "data",
    "count",
)

DEFAULT_QUEUE_DEPTH = 2


def _get_property(owner: Union[FieldNode, RegNode], names: Tuple[str, ...]) -> Tuple[Optional[str], object]:
    for name in names:
        value = owner.get_property(name)
        if value not in (None, False):
            return name, value
    return None, None


def get_singlepulse_queue_depth(field: FieldNode) -> int:
    """
    Return the configured queue depth for a singlepulse field.

    A depth of zero means that the field keeps its legacy one-cycle pulse
    behavior.
    """
    if not isinstance(field, FieldNode):
        return 0
    if not field.get_property("singlepulse"):
        return 0

    # A field-local setting takes precedence over a register-local setting.
    for owner in (field, field.parent):
        _, value = _get_property(owner, SINGLEPULSE_QUEUE_DEPTH_PROPS)
        if isinstance(value, bool):
            return DEFAULT_QUEUE_DEPTH if value else 0
        if isinstance(value, int) and value > 0:
            return value

        name, value = _get_property(owner, SINGLEPULSE_QUEUE_BOOL_PROPS)
        if name is not None and bool(value):
            return DEFAULT_QUEUE_DEPTH

    return 0


def get_register_queue_depth(reg: RegNode) -> int:
    if not isinstance(reg, RegNode):
        return 0

    for name in REGISTER_QUEUE_DEPTH_PROPS:
        value = reg.get_property(name)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value

    for name in REGISTER_QUEUE_BOOL_PROPS:
        if bool(reg.get_property(name)):
            return DEFAULT_QUEUE_DEPTH

    return 0


class SinglepulseQueue:
    def __init__(self, exp: "RegblockExporter") -> None:
        self.exp = exp
        self.VALID_OUTPUT_NAMES = VALID_OUTPUT_NAMES
        self.STATUS_OUTPUT_NAMES = STATUS_OUTPUT_NAMES

    @property
    def top_node(self):
        return self.exp.ds.top_node

    def get_depth(self, field: FieldNode) -> int:
        return get_singlepulse_queue_depth(field)

    def is_queued(self, field: FieldNode) -> bool:
        return self.get_depth(field) > 1

    def get_prefix(self, field: FieldNode) -> str:
        return "spq_storage." + get_indexed_path(self.top_node, field)

    def get_combo_prefix(self, field: FieldNode) -> str:
        return "spq_combo." + get_indexed_path(self.top_node, field)

    def get_valid_identifier(self, field: FieldNode) -> str:
        return f"({self.get_prefix(field)}.count != '0)"

    def get_full_identifier(self, field: FieldNode) -> str:
        depth = self.get_depth(field)
        return f"({self.get_prefix(field)}.count == {depth}'d{depth})"

    def get_count_width(self, field: FieldNode) -> int:
        return max(clog2(self.get_depth(field) + 1), 1)

    def get_pointer_width(self, field: FieldNode) -> int:
        return max(clog2(self.get_depth(field)), 1)

    def get_value_expression(self, field: FieldNode) -> str:
        prefix = self.get_prefix(field)
        return (
            f"({prefix}.count != '0) ? "
            f"{prefix}.data[{prefix}.head] : {field.width}'d0"
        )

    def get_cancel_input(self, field: FieldNode) -> str:
        path = get_indexed_path(self.top_node, field)
        terms = [f"hwif_in.{path}.{name}" for name in CANCEL_INPUT_NAMES]
        return " || ".join(terms)

    def get_ready_input(self, field: FieldNode) -> str:
        path = get_indexed_path(self.top_node, field)
        terms = [f"hwif_in.{path}.{name}" for name in READY_INPUT_NAMES]
        return " || ".join(terms)

    def get_storage_struct(self) -> str:
        from .storage_generator import SPQStorageStructGenerator
        gen = SPQStorageStructGenerator(self)
        s = gen.get_struct(self.top_node, "spq_storage_t")
        if s is None:
            return ""
        return s + "\nspq_storage_t spq_storage;"

    def get_combo_struct(self) -> str:
        from .storage_generator import SPQComboStructGenerator
        gen = SPQComboStructGenerator(self)
        s = gen.get_struct(self.top_node, "spq_combo_t")
        if s is None:
            return ""
        return s + "\nspq_combo_t spq_combo;"

    def get_implementation(self) -> str:
        from .implementation_generator import SPQLogicGenerator
        gen = SPQLogicGenerator(self)
        s = gen.get_content(self.top_node)
        if s is None:
            return ""
        return s

    def get_overflow_implementation(self) -> str:
        from .implementation_generator import SPQOverflowGenerator
        gen = SPQOverflowGenerator(self)
        s = gen.get_content(self.top_node)
        if s is None:
            return ""
        return s
