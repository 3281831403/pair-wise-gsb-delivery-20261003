from typing import TYPE_CHECKING

from systemrdl.node import AddressableNode, FieldNode, RegNode
from systemrdl.walker import WalkerAction

from ..struct_generator import RDLStructGenerator
from ..identifier_filter import kw_filter as kwf

if TYPE_CHECKING:
    from . import SinglepulseQueue


class _SPQStructGenerator(RDLStructGenerator):
    def __init__(self, spq: "SinglepulseQueue") -> None:
        super().__init__()
        self.spq = spq

    def enter_AddressableComponent(self, node: AddressableNode) -> WalkerAction:
        if node.external:
            return WalkerAction.SkipDescendants
        return WalkerAction.Continue

    def enter_Reg(self, node: RegNode) -> None:
        super().enter_Reg(node)

    def _start_field(self, node: FieldNode) -> bool:
        if self.spq.get_depth(node) <= 1:
            return False
        self.push_struct(kwf(node.inst_name))
        return True


class SPQStorageStructGenerator(_SPQStructGenerator):
    def enter_Field(self, node: FieldNode) -> None:
        if not self._start_field(node):
            return

        depth = self.spq.get_depth(node)
        self.add_member("head", self.spq.get_pointer_width(node))
        self.add_member("tail", self.spq.get_pointer_width(node))
        self.add_member("count", self.spq.get_count_width(node))
        self.add_member("data", node.width, array_dimensions=[depth])
        self.add_member("cancel_q")
        self.pop_struct()


class SPQComboStructGenerator(_SPQStructGenerator):
    def enter_Field(self, node: FieldNode) -> None:
        if not self._start_field(node):
            return

        self.add_member("push")
        self.add_member("pop")
        self.add_member("cancel")
        self.add_member("push_ok")
        self.add_member("push_overflow")
        # One extra bit prevents intermediate overflow when the queue is full
        # and an entry is simultaneously removed.
        self.add_member("count_next", self.spq.get_count_width(node) + 1)
        self.pop_struct()
