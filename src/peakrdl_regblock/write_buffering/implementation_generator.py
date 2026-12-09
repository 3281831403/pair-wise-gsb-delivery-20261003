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
        Segment = namedtuple("Segment", ["strobe", "bslice", "full_enable", "mask"])
        segments = []
        if accesswidth < regwidth:
            n_subwords = regwidth // accesswidth
            for i in range(n_subwords):
                strobe = strb_prefix + f"[{i}]"
                mask = f"{n_subwords}'b" + format(1 << i, f"0{n_subwords}b")
                if node.is_msb0_order:
                    bslice = f"[{regwidth - (accesswidth * i) - 1}: {regwidth - (accesswidth * (i+1))}]"
                    full_enable = f"(&decoded_wr_biten_bswap[{accesswidth-1}:0] == 1'b1)"
                else:
                    bslice = f"[{(accesswidth * (i + 1)) - 1}:{accesswidth * i}]"
                    full_enable = f"(&decoded_wr_biten[{accesswidth-1}:0] == 1'b1)"
                segments.append(Segment(strobe, bslice, full_enable, mask))
        else:
            n_subwords = 1
            segments.append(Segment(strb_prefix, "", "", ""))

        required_subwords = 0
        for field in node.fields():
            if field.is_sw_writable:
                lo = min(field.low, field.high) // accesswidth
                hi = max(field.low, field.high) // accesswidth
                for subword in range(lo, hi + 1):
                    required_subwords |= 1 << subword
        required_mask = f"{n_subwords}'b" + format(required_subwords, f"0{n_subwords}b")

        trigger = node.get_property('wbuffer_trigger')
        is_own_trigger = (isinstance(trigger, RegNode) and trigger == node)
        is_subword_group = self.wbuf.is_subword_group(node)

        context = {
            'wbuf': self.wbuf,
            'wbuf_prefix': self.wbuf.get_wbuf_prefix(node),
            'segments': segments,
            'n_subwords': n_subwords,
            'required_mask': required_mask,
            'node': node,
            'cpuif': self.exp.cpuif,
            'get_resetsignal': self.exp.dereferencer.get_resetsignal,
            'get_always_ff_event': self.exp.dereferencer.get_always_ff_event,
            'is_own_trigger': is_own_trigger,
            'is_subword_group': is_subword_group,
        }
        self.add_content(self.template.render(context))
