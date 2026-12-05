#-------------------------------------------------------------------------------
# elftools tests
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
import unittest
from io import BytesIO

from elftools.construct import Container
from elftools.dwarf.constants import DW_LNS
from elftools.dwarf.lineprogram import LineProgram
from elftools.dwarf.structs import DWARFStructs


class TestLineProgram(unittest.TestCase):
    def _make_program_in_stream(self, stream):
        """ Create a LineProgram from the given program encoded in a stream
        """
        ds = DWARFStructs(little_endian=True, dwarf_format=32, address_size=4)
        header = ds.Dwarf_lineprog_header.parse(
            b'\x04\x10\x00\x00'    # initial length
            b'\x03\x00'            # version
            b'\x20\x00\x00\x00'    # header length
            b'\x01\x01\x01\x0F'    # flags
            b'\x0A'                # opcode_base
            b'\x00\x01\x04\x08\x0C\x01\x01\x01\x00' # standard_opcode_lengths
            # 2 dir names followed by a NULL
            b'\x61\x62\x00\x70\x00\x00'
            # a file entry
            b'\x61\x72\x00\x0C\x0D\x0F'
            # and another entry
            b'\x45\x50\x51\x00\x86\x12\x07\x08'
            # followed by NULL
            b'\x00')

        lp = LineProgram(header, stream, ds, 0, len(stream.getvalue()))
        return lp

    def assertLineState(self, state, **kwargs):
        """ Assert that the state attributes specified in kwargs have the given
            values (the rest are default).
        """
        for k, v in kwargs.items():
            self.assertEqual(getattr(state, k), v)

    def test_spec_sample_59(self):
        # Sample in figure 59 of DWARFv3
        s = BytesIO(
            b'\x02\xb9\x04'
            b'\x0b'
            b'\x38'
            b'\x82'
            b'\x73'
            b'\x02\x02'
            b'\x00\x01\x01')

        lp = self._make_program_in_stream(s)
        linetable = lp.get_entries()

        self.assertEqual(len(linetable), 7)
        self.assertIs(linetable[0].state, None)  # doesn't modify state
        self.assertEqual(linetable[0].command, DW_LNS.advance_pc)
        self.assertEqual(linetable[0].args, [0x239])
        self.assertLineState(linetable[1].state, address=0x239, line=3)
        self.assertEqual(linetable[1].command, 0xb)
        self.assertEqual(linetable[1].args, [2, 0, 0])
        self.assertLineState(linetable[2].state, address=0x23c, line=5)
        self.assertLineState(linetable[3].state, address=0x244, line=6)
        self.assertLineState(linetable[4].state, address=0x24b, line=7, end_sequence=False)
        self.assertEqual(linetable[5].command, DW_LNS.advance_pc)
        self.assertEqual(linetable[5].args, [2])
        self.assertLineState(linetable[6].state, address=0x24d, line=7, end_sequence=True)

    def test_spec_sample_60(self):
        # Sample in figure 60 of DWARFv3
        s = BytesIO(
            b'\x09\x39\x02'
            b'\x0b'
            b'\x09\x03\x00'
            b'\x0b'
            b'\x09\x08\x00'
            b'\x0a'
            b'\x09\x07\x00'
            b'\x0a'
            b'\x09\x02\x00'
            b'\x00\x01\x01')

        lp = self._make_program_in_stream(s)
        linetable = lp.get_entries()

        self.assertEqual(len(linetable), 10)
        self.assertIs(linetable[0].state, None)  # doesn't modify state
        self.assertEqual(linetable[0].command, DW_LNS.fixed_advance_pc)
        self.assertEqual(linetable[0].args, [0x239])
        self.assertLineState(linetable[1].state, address=0x239, line=3)
        self.assertLineState(linetable[3].state, address=0x23c, line=5)
        self.assertLineState(linetable[5].state, address=0x244, line=6)
        self.assertLineState(linetable[7].state, address=0x24b, line=7, end_sequence=False)
        self.assertLineState(linetable[9].state, address=0x24d, line=7, end_sequence=True)

    def test_lne_set_discriminator(self):
        """
        Tests the handling of DWARFv4's new DW_LNE.set_discriminator opcode.
        """
        s = BytesIO()
        s.write(
            b'\x00\x02\x04\x05' +  # DW_LNE.set_discriminator (discriminator=0x05)
            b'\x01' +              # DW_LNS.copy
            b'\x00\x01\x01'        # DW_LNE.end_sequence
        )

        lp = self._make_program_in_stream(s)
        linetable = lp.get_entries()

        # We expect two entries, since DW_LNE.set_discriminator does not add
        # an entry of its own.
        self.assertEqual(len(linetable), 2)
        self.assertEqual(linetable[0].command, DW_LNS.copy)
        self.assertLineState(linetable[0].state, discriminator=0x05)
        self.assertLineState(linetable[1].state, discriminator=0x00, end_sequence=True)

    def test_sequences_preserve_gaps_and_end_sequence_boundaries(self):
        # Two independent sequences: [10, 14) and [30, 36).
        s = BytesIO(
            b'\x02\x0a'        # advance_pc 10
            b'\x01'            # copy -> address 10, line 1
            b'\x02\x04'        # advance_pc 4
            b'\x00\x01\x01'    # end_sequence at 14
            b'\x02\x1e'        # advance_pc 30
            b'\x03\x05'        # advance_line +5 -> line 6
            b'\x01'            # copy -> address 30, line 6
            b'\x02\x06'        # advance_pc 6
            b'\x00\x01\x01')   # end_sequence at 36

        lp = self._make_program_in_stream(s)

        # The old execution-trace view remains unchanged.
        states = [entry.state for entry in lp.get_entries()
                  if entry.state is not None]
        self.assertEqual(
            [(state.address, state.line, state.end_sequence)
             for state in states],
            [(10, 1, False), (14, 1, True), (30, 6, False), (36, 6, True)])

        sequences = lp.get_entries_by_sequence()
        self.assertEqual(
            [(seq.start_address, seq.end_address, len(seq))
             for seq in sequences],
            [(10, 14, 1), (30, 36, 1)])

        self.assertEqual(
            [result.state.line if result.state is not None else None
             for result in (lp.lookup_address(address)
                            for address in (11, 14, 20, 31))],
            [1, None, None, 6])
        self.assertEqual(lp.lookup_address(11).state.line, 1)
        self.assertIsNone(lp.lookup_address(14).state)
        self.assertIsNone(lp.lookup_address(20).state)
        self.assertEqual(lp.lookup_address(31).state.line, 6)
        self.assertEqual(len(lp.lookup_address(11)), 1)
        self.assertEqual(len(lp.lookup_address(14)), 0)
        self.assertEqual(len(lp.lookup_address(20)), 0)

    def test_source_position_lookup_returns_true_sequence_ranges(self):
        s = BytesIO(
            b'\x02\x0a'
            b'\x01'
            b'\x02\x04'
            b'\x00\x01\x01'
            b'\x02\x1e'
            b'\x03\x05'
            b'\x01'
            b'\x02\x06'
            b'\x00\x01\x01')
        lp = self._make_program_in_stream(s)

        self.assertEqual(lp.get_address_ranges_for_source(1, 1), [(10, 14)])
        self.assertEqual(lp.get_address_ranges_for_line(6), [(30, 36)])
        # Ranges are clipped to the caller's address window.
        self.assertEqual(
            lp.get_address_ranges_for_source(
                1, 1, start_address=12, end_address=20),
            [(12, 14)])
        self.assertEqual(lp.get_address_ranges_for_source(
            line=999, file=1), [])

    def _make_fake_program(
        self, program_bytes, *, file_entries, maximum_operations=1,
    ):
        ds = DWARFStructs(little_endian=True, dwarf_format=32, address_size=4)
        header = Container(
            version=4,
            minimum_instruction_length=1,
            maximum_operations_per_instruction=maximum_operations,
            default_is_stmt=1,
            line_base=1,
            line_range=15,
            opcode_base=10,
            include_directory=[b'dir'],
            file_entry=file_entries,
        )
        stream = BytesIO(program_bytes)
        return LineProgram(header, stream, ds, 0, len(stream.getvalue()))

    def test_lookup_preserves_same_address_operation_candidates(self):
        # VLIW (max_ops=2): two rows share address 10 at op_index 0 and 1.
        program = (
            b'\x00\x05\x02\x0a\x00\x00\x00'  # DW_LNE.set_address 10
            b'\x01'                          # copy -> address 10, op 0
            b'\x19'                          # special -> address 10, op 1
            b'\x02\x01'                      # advance_pc 1 -> address 11
            b'\x00\x01\x01')                 # end_sequence at 11
        lp = self._make_fake_program(
            program,
            file_entries=[Container(name=b'only.c', dir_index=0, mtime=0, length=0)],
            maximum_operations=2)

        result = lp.lookup_address(10)
        self.assertEqual([entry.state.op_index for entry in result], [0, 1])
        self.assertEqual(result.selected.state.op_index, 1)
        self.assertEqual(result.candidates_by_op_index[0].state.op_index, 0)
        self.assertEqual(result.selected_op_index, 1)
        self.assertEqual(result.state.file, 1)
        self.assertEqual(result.file_entry.name, b'only.c')

        self.assertEqual(
            lp.lookup_address(10, op_index=0).selected.state.op_index, 0)
        self.assertEqual(
            lp.lookup_address(10, op_index=1).selected.state.op_index, 1)

    def test_file_index_cache_is_local_to_each_line_program(self):
        def make_program(filename, start, end):
            program = (
                b'\x00\x05\x02' + start.to_bytes(4, 'little') +
                b'\x01' +
                b'\x02' + bytes([end - start]) +
                b'\x00\x01\x01')
            return self._make_fake_program(
                program,
                file_entries=[Container(
                    name=filename, dir_index=0, mtime=0, length=0)],
                maximum_operations=1)

        first = make_program(b'first.c', 10, 14)
        second = make_program(b'second.c', 10, 14)

        for _ in range(3):
            self.assertEqual(
                first.lookup_address(10).file_entry.name, b'first.c')
            self.assertEqual(
                second.lookup_address(10).file_entry.name, b'second.c')
            self.assertEqual(
                first.lookup_address(14).file_entry, None)
            self.assertEqual(
                second.lookup_address(14).file_entry, None)
            self.assertEqual(
                first.get_address_ranges_for_source(1, 1)[0].file_entry.name,
                b'first.c')
            self.assertEqual(
                second.get_address_ranges_for_source(1, 1)[0].file_entry.name,
                b'second.c')


if __name__ == '__main__':
    unittest.main()
