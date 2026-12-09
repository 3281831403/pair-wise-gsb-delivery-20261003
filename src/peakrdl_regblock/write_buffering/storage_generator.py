from typing import TYPE_CHECKING

from systemrdl.node import FieldNode, RegNode, AddressableNode
from systemrdl.walker import WalkerAction

from ..struct_generator import RDLStructGenerator

if TYPE_CHECKING:
    from . import WriteBuffering

class WBufStorageStructGenerator(RDLStructGenerator):
    def __init__(self, wbuf: 'WriteBuffering') -> None:
        super().__init__()
        self.wbuf = wbuf

    def enter_AddressableComponent(self, node: AddressableNode) -> WalkerAction:
        if node.external :
            return WalkerAction.SkipDescendants
        return WalkerAction.Continue

    def enter_Field(self, node: FieldNode) -> None:
        # suppress parent class's field behavior
        pass

    def enter_Reg(self, node: RegNode) -> None:
        super().enter_Reg(node)

        if not node.get_property('buffer_writes') or node.external:
            return

        regwidth = node.get_property('regwidth')
        self.add_member("data", regwidth)
        self.add_member("biten", regwidth)
        self.add_member("pending")

        trigger = node.get_property('wbuffer_trigger')
        if isinstance(trigger, RegNode) and trigger == node:
            self.add_member("trigger_q")

            if self.wbuf.is_subword_group(node):
                accesswidth = node.get_property('accesswidth')
                n_subwords = regwidth // accesswidth
                self.add_member("subwords", n_subwords)
                self.add_member("partial_data", regwidth)
                self.add_member("partial_biten", regwidth)
                self.add_member("partial_pending")
                self.add_member("partial_trigger_q")
