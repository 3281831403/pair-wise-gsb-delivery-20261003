from typing import TYPE_CHECKING, Optional
from collections import namedtuple

from systemrdl.node import RegNode, AddressableNode
from systemrdl.walker import WalkerAction

from ..forloop_generator import RDLForLoopGenerator

if TYPE_CHECKING:
    from . import WriteBuffering

class WBufLogicGenerator(RDLForLoopGenerator):
    i_type = "genvar"
    def __init__(self, wbuf: 'WriteBuffering') -> None:
        super().__init__()
        self.wbuf = wbuf
        self.exp = wbuf.exp
        self.template = self.exp.jj_env.get_template(
            "write_buffering/template.sv"
        )

    def enter_AddressableComponent(self, node: AddressableNode) -> Optional[WalkerAction]:
        if node.external:
            return WalkerAction.SkipDescendants
        return super().enter_AddressableComponent(node)

    def enter_Reg(self, node: 'RegNode') -> None:
        super().enter_Reg(node)

        if not node.get_property('buffer_writes') or node.external:
            return

        regwidth = node.get_property('regwidth')
        accesswidth = node.get_property('accesswidth')
        strb_prefix = self.exp.dereferencer.get_access_strobe(node, reduce_substrobes=False)
        Segment = namedtuple("Segment", ["strobe", "bslice", "biten", "index"])
        segments = []
        if accesswidth < regwidth:
            n_subwords = regwidth // accesswidth
            for i in range(n_subwords):
                strobe = strb_prefix + f"[{i}]"
                if node.is_msb0_order:
                    bslice = f"[{regwidth - (accesswidth * i) - 1}: {regwidth - (accesswidth * (i+1))}]"
                    biten = "decoded_wr_biten_bswap"
                else:
                    bslice = f"[{(accesswidth * (i + 1)) - 1}:{accesswidth * i}]"
                    biten = "decoded_wr_biten"
                segments.append(Segment(strobe, bslice, biten, i))
        else:
            segments.append(Segment(strb_prefix, "", "decoded_wr_biten", 0))

        trigger = node.get_property('wbuffer_trigger')
        is_own_trigger = (isinstance(trigger, RegNode) and trigger == node)

        context = {
            'wbuf': self.wbuf,
            'wbuf_prefix': self.wbuf.get_wbuf_prefix(node),
            'segments': segments,
            'node': node,
            'cpuif': self.exp.cpuif,
            'get_resetsignal': self.exp.dereferencer.get_resetsignal,
            'get_always_ff_event': self.exp.dereferencer.get_always_ff_event,
            'is_own_trigger': is_own_trigger,
            'n_segments': len(segments),
            'coverage_group': is_own_trigger and len(segments) > 1,
            'highest_segment_mask': 1 << (len(segments) - 1),
        }
        self.add_content(self.template.render(context))
