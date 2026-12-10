from typing import TYPE_CHECKING, Optional

from systemrdl.node import FieldNode, RegNode, AddressableNode
from systemrdl.walker import WalkerAction

from ..forloop_generator import RDLForLoopGenerator
from ..utils import get_indexed_path
from . import STATUS_OUTPUT_NAMES, VALID_OUTPUT_NAMES

if TYPE_CHECKING:
    from . import SinglepulseQueue


class SPQLogicGenerator(RDLForLoopGenerator):
    i_type = "genvar"

    def __init__(self, spq: "SinglepulseQueue") -> None:
        super().__init__()
        self.spq = spq
        self.exp = spq.exp
        self.template = self.exp.jj_env.get_template(
            "singlepulse_queue/template.sv"
        )

    def enter_AddressableComponent(self, node: AddressableNode) -> Optional[WalkerAction]:
        if node.external:
            return WalkerAction.SkipDescendants
        return super().enter_AddressableComponent(node)

    def enter_Field(self, node: FieldNode) -> None:
        depth = self.spq.get_depth(node)
        if depth <= 1:
            return

        accesswidth = node.parent.get_property("accesswidth")
        sidx = node.low // accesswidth
        context = {
            "field": node,
            "prefix": self.spq.get_prefix(node),
            "combo_prefix": self.spq.get_combo_prefix(node),
            "output_path": "hwif_out." + get_indexed_path(self.spq.top_node, node),
            "depth": depth,
            "count_width": self.spq.get_count_width(node),
            "write_strobe": self.exp.dereferencer.get_access_strobe(node),
            "write_data": self.exp.field_logic.get_wr_data(node, sidx),
            "write_biten": self.exp.field_logic.get_wr_biten(node, sidx),
            "ready_input": self.spq.get_ready_input(node),
            "cancel_input": self.spq.get_cancel_input(node),
            "valid_output_names": VALID_OUTPUT_NAMES,
            "status_output_names": STATUS_OUTPUT_NAMES,
            "get_always_ff_event": self.exp.dereferencer.get_always_ff_event,
            "get_resetsignal": self.exp.dereferencer.get_resetsignal,
            "cpuif": self.exp.cpuif,
        }
        self.add_content(self.template.render(context))


class SPQOverflowGenerator(RDLForLoopGenerator):
    i_type = "int"

    def __init__(self, spq: "SinglepulseQueue") -> None:
        super().__init__()
        self.spq = spq
        self.exp = spq.exp
        self.template = self.exp.jj_env.get_template(
            "singlepulse_queue/overflow_template.sv"
        )

    def enter_AddressableComponent(self, node: AddressableNode) -> Optional[WalkerAction]:
        if node.external:
            return WalkerAction.SkipDescendants
        return super().enter_AddressableComponent(node)

    def enter_Field(self, node: FieldNode) -> None:
        if self.spq.get_depth(node) <= 1:
            return
        prefix = "spq_combo." + get_indexed_path(self.spq.top_node, node)
        self.add_content(f"spq_overflow = spq_overflow | {prefix}.push_overflow;")

    def get_content(self, node) -> Optional[str]:
        self.start()
        from systemrdl.walker import RDLWalker
        RDLWalker().walk(node, self, skip_top=True)
        body = self.finish()
        if body is None:
            return None
        return self.template.render({"body": body})
