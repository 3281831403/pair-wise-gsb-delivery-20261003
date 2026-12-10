import pathlib

from ..lib.sim_testcase import SimTestCase
from ..lib.cpuifs.apb4 import APB4


class TestPartialWriteReceipt(SimTestCase):
    cpuif = APB4()
    write_receipt_ports = True

    def test_dut(self):
        run_dir = pathlib.Path(self.get_run_dir())
        rtl = (run_dir / "regblock.sv").read_text(encoding="utf-8")

        assert self.exporter.write_receipt.has_records
        assert len(self.exporter.write_receipt.records) == 2
        assert "output logic [3:0] write_receipt_data_protected_low_select_mask" in rtl
        assert "output logic [3:0] write_receipt_data_protected_high_select_mask" in rtl
        assert rtl.count("write_receipt_data_protected_low_select_mask <= (") == 1
        assert rtl.count("write_receipt_data_protected_high_select_mask <= (") == 1
        assert "decoded_wr_biten[3:0]" in rtl
        assert "decoded_wr_biten[11:8]" in rtl
        assert "field_storage.lock.group_enable.value" in rtl
        assert "always_latch" not in rtl

        self.run_test()
