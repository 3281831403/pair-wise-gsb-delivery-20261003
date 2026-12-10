import re
from typing import TYPE_CHECKING, List, NamedTuple, Optional

from systemrdl.walker import RDLWalker, RDLListener, WalkerAction
from systemrdl.node import FieldNode, AddressableNode

from ..utils import get_indexed_path

if TYPE_CHECKING:
    from ..exporter import RegblockExporter


SEQ_WIDTH = 32


class ReceiptRecord(NamedTuple):
    name: str
    field: FieldNode
    path: str
    width: int
    select_mask: str
    grant_mask: str
    deny_mask: str
    before_value: str
    after_value: str
    changed_mask: str


class ReceiptCollector(RDLListener):
    def __init__(self, write_receipt: "WriteReceipt") -> None:
        self.write_receipt = write_receipt

    def enter_AddressableComponent(
        self, node: AddressableNode
    ) -> Optional[WalkerAction]:
        if node.external:
            return WalkerAction.SkipDescendants
        return WalkerAction.Continue

    def enter_Field(self, field: FieldNode) -> None:
        if not self.write_receipt.is_receipt_field(field):
            return
        self.write_receipt.add_record(field)


class WriteReceipt:
    """
    Generate O(number-of-controlled-fields) write outcome records.

    Each record tracks the exact bit slice selected by the bus strobe and the
    sampled software-write qualifier. Masks are data vectors, so no possible
    write mask is decoded or stored as a separate state.
    """

    def __init__(self, exp: "RegblockExporter", ports: bool = False):
        self.exp = exp
        self.ports = ports
        self.records: List[ReceiptRecord] = []

        collector = ReceiptCollector(self)
        RDLWalker().walk(self.exp.ds.top_node, collector, skip_top=True)

    @property
    def has_records(self) -> bool:
        return bool(self.records)

    def get_port_declaration(self) -> str:
        lines = [
            "output logic write_receipt_event",
            f"output logic [{SEQ_WIDTH - 1}:0] write_receipt_seq",
        ]
        for record in self.records:
            lines.extend([
                f"output logic {record.name}_valid",
                f"output logic [{SEQ_WIDTH - 1}:0] {record.name}_seq",
                f"output logic [{record.width - 1}:0] {record.name}_select_mask",
                f"output logic [{record.width - 1}:0] {record.name}_grant_mask",
                f"output logic [{record.width - 1}:0] {record.name}_deny_mask",
                f"output logic [{record.width - 1}:0] {record.name}_before_value",
                f"output logic [{record.width - 1}:0] {record.name}_after_value",
                f"output logic [{record.width - 1}:0] {record.name}_changed_mask",
            ])
        return ",\n".join(lines)

    def is_receipt_field(self, field: FieldNode) -> bool:
        parent = field.parent
        return (
            field.implements_storage
            and field.is_sw_writable
            and not parent.external
            and not parent.get_property("buffer_writes")
            and bool(field.get_property("swwe") or field.get_property("swwel"))
        )

    def add_record(self, field: FieldNode) -> None:
        exp = self.exp
        width = field.width
        path = get_indexed_path(exp.ds.top_node, field)
        name = "write_receipt_" + re.sub(r"[^A-Za-z0-9_]+", "_", path)
        accesswidth = field.parent.get_property("accesswidth")
        subword_index = field.low // accesswidth

        access_strobe = exp.dereferencer.get_access_strobe(field)
        biten = exp.field_logic.get_wr_biten(field, subword_index)
        write_target = f"({access_strobe} && decoded_req_is_wr)"

        select_mask = (
            f"({biten} & {{{width} {{{write_target}}}}})"
        )

        # Reuse the exact active-high qualifier expression used by the field's
        # software write conditional, including swwel complement handling.
        permission = exp.dereferencer.get_field_propref_value(field, "swwe")
        grant_mask = f"({select_mask} & {{{width} {{{permission}}}}})"
        deny_mask = f"({select_mask} & {{{width} {{!({permission})}}}})"

        record = ReceiptRecord(
            name=name,
            field=field,
            path=path,
            width=width,
            select_mask=select_mask,
            grant_mask=grant_mask,
            deny_mask=deny_mask,
            before_value=exp.field_logic.get_storage_identifier(field),
            after_value=exp.field_logic.get_field_combo_identifier(field, "next"),
            changed_mask=f"({exp.field_logic.get_storage_identifier(field)} ^ "
                         f"{exp.field_logic.get_field_combo_identifier(field, 'next')})",
        )
        self.records.append(record)

    def get_implementation(self) -> str:
        template = self.exp.jj_env.get_template("write_receipt/template.sv")
        return template.render(
            records=self.records,
            seq_width=SEQ_WIDTH,
            ports=self.ports,
            get_always_ff_event=self.exp.dereferencer.get_always_ff_event,
            get_resetsignal=self.exp.dereferencer.get_resetsignal,
        )
