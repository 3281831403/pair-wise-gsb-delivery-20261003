#-------------------------------------------------------------------------------
# elftools example: dwarf_decode_address.py
#
# Decode an address in an ELF file to find out which function it belongs to
# and from which filename/line it comes in the original source file.
#
# An address is only attributed to a function or source line when the debug
# information actually covers it:
#
# * A subprogram optimized into disjoint address intervals describes them
#   with DW_AT_ranges; only the listed [begin, end) intervals count as
#   covered, never the gaps between them. Otherwise the single
#   [DW_AT_low_pc, DW_AT_high_pc) interval is used.
# * A line-program row covers addresses up to the next row of its sequence;
#   rows are terminated by an end_sequence row, so addresses past it or
#   between sequences are not covered. Two sequences may describe the same
#   source line with independent intervals.
# * CUs without a line program still provide function (symbol) names, but
#   no file/line is reported for them.
#
# Anything not covered is reported as ?? rather than guessed from the
# closest record.
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
import sys

from elftools.common.utils import bytes2str
from elftools.dwarf.descriptions import describe_form_class
from elftools.dwarf.ranges import BaseAddressEntry
from elftools.elf.elffile import ELFFile


def process_file(filename, address):
    print('Processing file:', filename)
    with open(filename, 'rb') as f:
        elffile = ELFFile(f)

        if not elffile.has_dwarf_info():
            print('  file has no DWARF info')
            return

        # get_dwarf_info returns a DWARFInfo context object, which is the
        # starting point for all DWARF-based processing in pyelftools.
        dwarfinfo = elffile.get_dwarf_info()

        funcname = decode_funcname(dwarfinfo, address)
        file, line = decode_file_line(dwarfinfo, address)

        # Explicit unknown markers for addresses the debug information
        # doesn't cover, instead of crashing or guessing.
        print('Function:', bytes2str(funcname) if funcname is not None else '??')
        print('File:', bytes2str(file) if file is not None else '??')
        print('Line:', line if line is not None else '??')


def decode_funcname(dwarfinfo, address):
    # Go over all DIEs in the DWARF information, looking for a subprogram
    # entry with an address range that includes the given address.
    for CU in dwarfinfo.iter_CUs():
        for DIE in CU.iter_DIEs():
            try:
                if DIE.tag == 'DW_TAG_subprogram':
                    if 'DW_AT_ranges' in DIE.attributes:
                        # The ranges alone define this subprogram's coverage;
                        # a low/high PC pair may also be present as a mere
                        # bounding box and must not cover the gaps.
                        if _ranges_cover_address(dwarfinfo, CU, DIE, address):
                            return DIE.attributes['DW_AT_name'].value
                        continue

                    lowpc = DIE.attributes['DW_AT_low_pc'].value

                    # DWARF v4 in section 2.17 describes how to interpret the
                    # DW_AT_high_pc attribute based on the class of its form.
                    # For class 'address' it's taken as an absolute address
                    # (similarly to DW_AT_low_pc); for class 'constant', it's
                    # an offset from DW_AT_low_pc.
                    highpc_attr = DIE.attributes['DW_AT_high_pc']
                    highpc_attr_class = describe_form_class(highpc_attr.form)
                    if highpc_attr_class == 'address':
                        highpc = highpc_attr.value
                    elif highpc_attr_class == 'constant':
                        highpc = lowpc + highpc_attr.value
                    else:
                        print('Error: invalid DW_AT_high_pc class:',
                              highpc_attr_class)
                        continue

                    if lowpc <= address < highpc:
                        return DIE.attributes['DW_AT_name'].value
            except KeyError:
                continue
    return None


def _ranges_cover_address(dwarfinfo, CU, DIE, address):
    # Only the [begin, end) intervals listed in the subprogram's
    # DW_AT_ranges are covered; the gaps between them belong to other code.
    ranges_attr = DIE.attributes['DW_AT_ranges']
    range_lists = dwarfinfo.range_lists()
    if range_lists is None:
        # No range data to confirm coverage with - don't claim the address.
        return False

    # Relative entries are resolved against a base address: the CU's
    # DW_AT_low_pc by default, replaced by any base-address selection
    # entries appearing in the list itself.
    lowpc_attr = CU.get_top_DIE().attributes.get('DW_AT_low_pc')
    base = lowpc_attr.value if lowpc_attr is not None else None
    for entry in range_lists.get_range_list_at_offset(ranges_attr.value, CU):
        if isinstance(entry, BaseAddressEntry):
            base = entry.base_address
        elif entry.is_absolute:
            if entry.begin_offset <= address < entry.end_offset:
                return True
        elif base is not None:
            begin = base + entry.begin_offset
            if begin <= address < base + entry.end_offset:
                return True
    # No listed interval contains the address.
    return False


def decode_file_line(dwarfinfo, address):
    # Go over all the line programs in the DWARF information, looking for
    # one that describes the given address.
    for CU in dwarfinfo.iter_CUs():
        # First, look at line programs to find the file/line for the address
        lineprog = dwarfinfo.line_program_for_CU(CU)
        if lineprog is None:
            # A CU without a line program is a valid build; it just has no
            # file/line information to confirm, so don't attribute any.
            continue
        delta = 1 if lineprog.header.version < 5 else 0
        prevstate = None
        for entry in lineprog.get_entries():
            # We're interested in those entries where a new state is assigned
            if entry.state is None:
                continue
            # Looking for a range of addresses in two consecutive states that
            # contain the required address.
            if prevstate and prevstate.address <= address < entry.state.address:
                filename = lineprog['file_entry'][prevstate.file - delta].name
                line = prevstate.line
                return filename, line
            if entry.state.end_sequence:
                # For the state with `end_sequence`, `address` means the address
                # of the first byte after the target machine instruction
                # sequence and other information is meaningless. We clear
                # prevstate so that it's not used in the next iteration. Address
                # info is used in the above comparison to see if we need to use
                # the line information for the prevstate.
                prevstate = None
            else:
                prevstate = entry.state
    return None, None


if __name__ == '__main__':
    if sys.argv[1] == '--test':
        process_file(sys.argv[2], 0x400503)
        sys.exit(0)

    if len(sys.argv) < 3:
        sys.exit(f'Expected usage: {sys.argv[0]} <address> <executable>')
    addr = int(sys.argv[1], 0)
    process_file(sys.argv[2], addr)
