from pathlib import Path

from systemrdl import RDLCompiler

from peakrdl_regblock import RegblockExporter
from peakrdl_regblock.cpuif.passthrough import PassthroughCpuif
from peakrdl_regblock.udps import ALL_UDPS


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_receipt_scales_with_controlled_fields(tmp_path):
    field_count = 8
    field_declarations = []
    permission_references = []

    for index in range(field_count):
        low = 2 * index
        high = low + 1
        field_declarations.append(
            f"field {{ sw = rw; hw = na; }} f{index}[{high}:{low}] = 0;"
        )
        permission_references.append(f"group.f{index}->swwe = lock.enable;")

    rdl_text = f"""
addrmap receipt_scale {{
    reg lock_reg {{
        field {{ sw = rw; hw = na; }} enable[0:0] = 0;
    }} lock;

    reg group_reg {{
        {' '.join(field_declarations)}
    }} group;

    {' '.join(permission_references)}
}};
"""

    rdl_file = tmp_path / "receipt_scale.rdl"
    rdl_file.write_text(rdl_text, encoding="utf-8")

    rdlc = RDLCompiler()
    for udp in ALL_UDPS:
        rdlc.register_udp(udp)
    rdlc.compile_file(str(REPO_ROOT / "hdl-src" / "regblock_udps.rdl"))
    rdlc.compile_file(str(rdl_file))
    root = rdlc.elaborate()

    output_dir = tmp_path / "regblock"
    output_dir.mkdir()
    exporter = RegblockExporter()
    exporter.export(
        root,
        str(output_dir),
        module_name="regblock",
        package_name="regblock_pkg",
        cpuif_cls=PassthroughCpuif,
        write_receipt_ports=True,
    )

    rtl = (output_dir / "regblock.sv").read_text(encoding="utf-8")

    assert len(exporter.write_receipt.records) == field_count
    for index in range(field_count):
        record_name = f"write_receipt_group_f{index}"
        assert f"output logic [1:0] {record_name}_select_mask" in rtl
        assert f"{record_name}_select_mask <= (" in rtl

    receipt_section = rtl.split("// Per-field write receipts", 1)[1]
    receipt_section = receipt_section.split("// Write response", 1)[0]
    assert "case" not in receipt_section
    assert "always_ff @(posedge clk)" in receipt_section
