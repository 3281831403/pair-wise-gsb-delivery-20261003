import struct
import os
import unittest
from io import BytesIO

from elftools.common.exceptions import ELFRelocationError
from elftools.elf.elffile import ELFFile
from elftools.elf.enums import (
    ENUM_E_MACHINE,
    ENUM_E_TYPE,
    ENUM_RELOC_TYPE_i386,
    ENUM_RELOC_TYPE_RISCV,
    ENUM_RELOC_TYPE_x64,
    ENUM_SH_TYPE_BASE,
    ENUM_ST_INFO_BIND,
    ENUM_ST_INFO_TYPE,
)
from elftools.elf.relocation import RelocationHandler


#-------------------------------------------------------------------------------
# Minimal in-memory relocatable ELF builders. Building tiny objects by hand
# keeps the tests independent of an external assembler while exercising the
# exact parsing and relocation code paths the library ships.
#-------------------------------------------------------------------------------

def _build_elf(elfclass, little, machine, rela, entries, target,
               note=b'NOTE\x00\x00\x00\x00'):
    """ Build a relocatable ELF with .text/.note sections, a three-symbol
        table (.symtab/.strtab) and one relocation section targeting .text.

        entries is a list of (r_offset, r_info_type, r_info_sym, r_addend);
        r_addend is ignored (but still laid out) for REL sections.
    """
    endian = '<' if little else '>'
    sht = ENUM_SH_TYPE_BASE
    shstr = (b'\x00.text\x00.note\x00.symtab\x00.strtab\x00'
             + (b'.rela.text\x00' if rela else b'.rel.text\x00')
             + b'.shstrtab\x00')
    names = {key: shstr.index(('.' + key).encode())
             for key in ('text', 'note', 'symtab', 'strtab', 'rel', 'shstrtab')}
    strtab = b'\x00foo\x00bar\x00'

    info = (ENUM_ST_INFO_BIND['STB_GLOBAL'] << 4
            | ENUM_ST_INFO_TYPE['STT_NOTYPE'])

    def one_symbol(st_name, st_value):
        if elfclass == 64:
            return struct.pack(endian + 'IBBHQQ', st_name, info, 0, 1,
                               st_value, 0)
        return struct.pack(endian + 'IIIBBH', st_name, st_value, 0, info, 0, 1)

    symtab = b'\x00' * (24 if elfclass == 64 else 16)
    symtab += one_symbol(1, 0x100)      # symbol 1: "foo"
    symtab += one_symbol(5, 0x200)      # symbol 2: "bar"

    def one_reloc(entry):
        offset, reloc_type, sym_index, addend = entry
        if elfclass == 64:
            r_info = (sym_index << 32) | reloc_type
            if rela:
                return struct.pack(endian + 'QQq', offset, r_info, addend)
            return struct.pack(endian + 'QQ', offset, r_info)
        r_info = (sym_index << 8) | reloc_type
        if rela:
            return struct.pack(endian + 'IIi', offset, r_info, addend)
        return struct.pack(endian + 'II', offset, r_info)

    relocs = b''.join(one_reloc(entry) for entry in entries)

    ehsize = 64 if elfclass == 64 else 52
    shentsize = 64 if elfclass == 64 else 40
    align = 8 if elfclass == 64 else 4

    def aligned(value):
        return (value + align - 1) // align * align

    cursor = ehsize

    def allocate(data):
        nonlocal cursor
        offset = aligned(cursor)
        cursor = offset + len(data)
        return offset

    text_off = allocate(target)
    note_off = allocate(note)
    strtab_off = allocate(strtab)
    symtab_off = allocate(symtab)
    rel_off = allocate(relocs)
    shstr_off = allocate(shstr)

    num_sections = 7
    shoff = aligned(cursor)
    cursor = shoff + num_sections * shentsize

    ident = (b'\x7fELF'
             + bytes([2 if elfclass == 64 else 1, 1 if little else 2, 1, 0])
             + b'\x00' * 8)
    if elfclass == 64:
        ehdr = struct.pack(endian + '16sHHIQQQIHHHHHH', ident,
                           ENUM_E_TYPE['ET_REL'], machine, 1, 0, 0, shoff, 0,
                           ehsize, 0, 0, shentsize, num_sections, 6)
    else:
        ehdr = struct.pack(endian + '16sHHIIIIIHHHHHH', ident,
                           ENUM_E_TYPE['ET_REL'], machine, 1, 0, 0, shoff, 0,
                           ehsize, 0, 0, shentsize, num_sections, 6)

    def section_header(name, sh_type, flags, addr, offset, size, link,
                       sh_info, sh_align, entsize):
        if elfclass == 64:
            return struct.pack(endian + 'IIQQQQIIQQ', name, sh_type, flags,
                               addr, offset, size, link, sh_info, sh_align,
                               entsize)
        return struct.pack(endian + 'IIIIIIIIII', name, sh_type, flags, addr,
                           offset, size, link, sh_info, sh_align, entsize)

    if elfclass == 64:
        rel_entsize = 24 if rela else 16
    else:
        rel_entsize = 12 if rela else 8

    headers = section_header(0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    headers += section_header(names['text'], sht['SHT_PROGBITS'], 7, 0,
                              text_off, len(target), 0, 0, 1, 0)
    headers += section_header(names['note'], sht['SHT_PROGBITS'], 0, 0,
                              note_off, len(note), 0, 0, 1, 0)
    headers += section_header(names['symtab'], sht['SHT_SYMTAB'], 0, 0,
                              symtab_off, len(symtab), 4, 1, align,
                              24 if elfclass == 64 else 16)
    headers += section_header(names['strtab'], sht['SHT_STRTAB'], 0, 0,
                              strtab_off, len(strtab), 0, 0, 1, 0)
    headers += section_header(names['rel'],
                              sht['SHT_RELA'] if rela else sht['SHT_REL'],
                              0, 0, rel_off, len(relocs), 3, 1, align,
                              rel_entsize)
    headers += section_header(names['shstrtab'], sht['SHT_STRTAB'], 0, 0,
                              shstr_off, len(shstr), 0, 0, 1, 0)

    blob = bytearray(cursor)
    blob[0:len(ehdr)] = ehdr
    for offset, data in (
        (text_off, target), (note_off, note), (strtab_off, strtab),
        (symtab_off, symtab), (rel_off, relocs), (shstr_off, shstr),
        (shoff, headers),
    ):
        blob[offset:offset + len(data)] = data
    return bytes(blob)


class TrackingStream(BytesIO):
    """ BytesIO that records write calls so a test can prove a planning pass
        never performs a write on the caller's stream.
    """
    def __init__(self, data):
        super().__init__(data)
        self.write_calls = 0

    def write(self, data):
        self.write_calls += 1
        return super().write(data)


def _open(blob):
    stream = BytesIO(blob)
    return stream, ELFFile(stream)


def _reloc_is_rela(elf):
    return elf.get_section_by_name('.rela.text') is not None


class TestRelocationPlan(unittest.TestCase):
    # Two legal entries both patch the same four-byte word; the second one
    # overwrites the first. A third entry cannot be explained by the handler.
    def _x64_rela_elf(self):
        r = ENUM_RELOC_TYPE_x64
        entries = [
            (0, r['R_X86_64_32'], 1, 5),
            (0, r['R_X86_64_32'], 2, 2),
        ]
        target = b'\x11\x00\x00\x00\x22\x00\x00\x00\xee'
        return _build_elf(64, True, ENUM_E_MACHINE['EM_X86_64'], True,
                          entries, target), target

    def _x64_rela_elf_with_unsupported_entry(self):
        r = ENUM_RELOC_TYPE_x64
        entries = [
            (0, r['R_X86_64_32'], 1, 5),
            (0, r['R_X86_64_32'], 2, 2),
            (4, r['R_X86_64_GLOB_DAT'], 1, 0),
        ]
        target = b'\x11\x00\x00\x00\x22\x00\x00\x00\xee'
        return _build_elf(64, True, ENUM_E_MACHINE['EM_X86_64'], True,
                          entries, target), target

    def _i386_rel_elf(self):
        r = ENUM_RELOC_TYPE_i386
        entries = [
            (4, r['R_386_NONE'], 0, 0),
            (0, r['R_386_32'], 1, 0),
            (0, r['R_386_32'], 2, 0),
        ]
        target = b'\x11\x00\x00\x00\x22\x00\x00\x00\xee'
        return _build_elf(32, True, ENUM_E_MACHINE['EM_386'], False,
                          entries, target), target

    def _setup(self, blob):
        _, elf = _open(blob)
        handler = RelocationHandler(elf)
        reloc_section = elf.get_section_by_name(
            '.rela.text' if _reloc_is_rela(elf) else '.rel.text')
        return elf, handler, reloc_section

    def test_rela_precheck_does_not_mutate_input(self):
        blob, target = self._x64_rela_elf()
        _, handler, reloc_section = self._setup(blob)
        caller = TrackingStream(target)
        caller.seek(3)  # planning must leave the caller's position alone

        plan = handler.plan_section_relocations(caller, reloc_section)

        # No precheck write ever reaches the caller's stream.
        self.assertEqual(caller.write_calls, 0)
        self.assertEqual(caller.getvalue(), target)
        self.assertEqual(caller.tell(), 3)
        self.assertFalse(plan.is_committed)
        self.assertTrue(plan.matches_stream(caller))

        # Both legal entries are recorded, in application order.
        self.assertEqual(len(plan), 2)
        first, second = plan
        self.assertTrue(first.is_write and second.is_write)
        self.assertEqual(first.offset, 0)
        self.assertEqual(first.bytesize, 4)
        self.assertEqual(first.original_value, 0x11)
        self.assertEqual(first.relocated_value, 0x100 + 5)  # S + A
        # The second entry reads the value the first step produced.
        self.assertEqual(second.offset, 0)
        self.assertEqual(second.original_value, 0x105)
        self.assertEqual(second.relocated_value, 0x200 + 2)

    def test_rel_precheck_none_and_rel_semantics(self):
        blob, target = self._i386_rel_elf()
        _, handler, reloc_section = self._setup(blob)
        caller = TrackingStream(target)

        plan = handler.plan_section_relocations(caller, reloc_section)

        self.assertEqual(caller.write_calls, 0)
        self.assertEqual(caller.getvalue(), target)
        none_result, first, second = plan
        self.assertFalse(none_result.is_write)
        self.assertEqual(none_result.status, 'none')
        self.assertEqual(none_result.bytesize, 0)
        # REL keeps no addend: value = S + the in-place value.
        self.assertEqual(first.original_value, 0x11)
        self.assertEqual(first.relocated_value, 0x100 + 0x11)
        self.assertEqual(second.original_value, 0x111)
        self.assertEqual(second.relocated_value, 0x200 + 0x111)

    def test_repeated_inspection_is_cached(self):
        blob, target = self._x64_rela_elf()
        _, handler, reloc_section = self._setup(blob)
        caller = TrackingStream(target)

        plan = handler.plan_section_relocations(caller, reloc_section)
        first_snapshot = plan.results
        # Re-inspect many times: no recomputation and the same list object.
        for _ in range(3):
            self.assertIs(plan.results, first_snapshot)
            self.assertEqual([r.relocated_value for r in plan],
                             [0x105, 0x202])
        self.assertEqual(caller.write_calls, 0)

    def test_commit_produces_final_result_and_keeps_order(self):
        blob, target = self._x64_rela_elf()
        _, handler, reloc_section = self._setup(blob)
        plan = handler.plan_section_relocations(BytesIO(target), reloc_section)

        commit_stream = BytesIO(target)
        results = plan.commit(commit_stream)

        self.assertTrue(plan.is_committed)
        self.assertEqual(results, plan.results)
        self.assertTrue(all(a is b for a, b in zip(results, plan.results)))
        # The later write wins at offset 0; the untouched word and tail remain.
        self.assertEqual(commit_stream.getvalue(),
                         struct.pack('<I', 0x202) + target[4:])

        # Identical outcome to a direct apply on a fresh copy.
        direct = BytesIO(target)
        handler.apply_section_relocations(direct, reloc_section)
        self.assertEqual(direct.getvalue(), commit_stream.getvalue())

    def test_commit_matches_baseline_check_and_double_commit(self):
        blob, target = self._i386_rel_elf()
        _, handler, reloc_section = self._setup(blob)
        plan = handler.plan_section_relocations(BytesIO(target), reloc_section)

        changed = bytearray(target)
        changed[0] ^= 0xFF
        stale = BytesIO(bytes(changed))
        self.assertFalse(plan.matches_stream(stale))
        with self.assertRaisesRegex(ELFRelocationError, 'changed since'):
            plan.commit(stale)
        # A refused commit changes nothing and leaves the plan uncommitted.
        self.assertEqual(stale.getvalue(), bytes(changed))
        self.assertFalse(plan.is_committed)

        good = BytesIO(target)
        plan.commit(good)
        with self.assertRaisesRegex(ELFRelocationError, 'already been committed'):
            plan.commit(BytesIO(target))

    def test_unsupported_entry_during_plan_leaves_input_untouched(self):
        blob, target = self._x64_rela_elf_with_unsupported_entry()
        _, handler, reloc_section = self._setup(blob)
        caller = TrackingStream(target)

        with self.assertRaisesRegex(ELFRelocationError, 'Unsupported'):
            handler.plan_section_relocations(caller, reloc_section)
        self.assertEqual(caller.write_calls, 0)
        self.assertEqual(caller.getvalue(), target)

    def test_unsupported_entry_context_and_uncommitted_state(self):
        # The unexplained third entry can be investigated through the entries
        # that precede it and the section's still-uncommitted state.
        blob, target = self._x64_rela_elf_with_unsupported_entry()
        _, elf = _open(blob)
        reloc_section = elf.get_section_by_name('.rela.text')
        entries = list(reloc_section.iter_relocations())
        self.assertEqual([entry['r_info_type'] for entry in entries],
                         [ENUM_RELOC_TYPE_x64['R_X86_64_32'],
                          ENUM_RELOC_TYPE_x64['R_X86_64_32'],
                          ENUM_RELOC_TYPE_x64['R_X86_64_GLOB_DAT']])
        # The two legal predecessors both target the same four-byte position.
        self.assertEqual([entry['r_offset'] for entry in entries[:2]], [0, 0])
        # A fresh plan over the legal-only object starts uncommitted.
        legal_blob, legal_target = self._x64_rela_elf()
        _, handler, legal_section = self._setup(legal_blob)
        plan = handler.plan_section_relocations(BytesIO(legal_target),
                                                legal_section)
        self.assertFalse(plan.is_committed)

    def test_independent_section_keeps_original_bytes(self):
        for blob, target in (self._x64_rela_elf(), self._i386_rel_elf()):
            with self.subTest(blob=len(blob)):
                _, elf = _open(blob)
                note = elf.get_section_by_name('.note').data()
                handler = RelocationHandler(elf)
                reloc_section = elf.get_section_by_name(
                    '.rela.text' if _reloc_is_rela(elf) else '.rel.text')
                plan = handler.plan_section_relocations(BytesIO(target),
                                                        reloc_section)
                stream = BytesIO(target)
                plan.commit(stream)
                # The relocation section only targets .text; the independent
                # .note section stays byte-for-byte identical and bytes outside
                # the patched word in .text are preserved.
                self.assertEqual(elf.get_section_by_name('.note').data(), note)
                self.assertEqual(note, b'NOTE\x00\x00\x00\x00')
                self.assertEqual(stream.getvalue()[4:], target[4:])

    def test_uleb128_paired_relocations_replay_same_as_direct(self):
        # RISC-V SET_ULEB128/SUB_ULEB128 pairs patch one variable-length field
        # in place; the planner must keep each encoding's byte length and the
        # commit must reproduce a direct application byte-for-byte.
        path = os.path.join('test', 'testfiles_for_readelf',
                            'riscv-relocs.o.elf')
        set_type = ENUM_RELOC_TYPE_RISCV['R_RISCV_SET_ULEB128']
        sub_type = ENUM_RELOC_TYPE_RISCV['R_RISCV_SUB_ULEB128']
        with open(path, 'rb') as f:
            elf = ELFFile(f)
            handler = RelocationHandler(elf)
            reloc_section = elf.get_section_by_name('.rela.debug_loclists')
            data = elf.get_section(reloc_section['sh_info']).data()

            plan = handler.plan_section_relocations(BytesIO(data),
                                                    reloc_section)
            uleb = [r for r in plan
                    if r.reloc['r_info_type'] in (set_type, sub_type)]
            self.assertTrue(uleb)
            # A ULEB128 field is not one of the fixed-width sizes.
            self.assertTrue(all(r.bytesize >= 1 for r in uleb))

            committed = BytesIO(data)
            plan.commit(committed)
            direct = BytesIO(data)
            handler.apply_section_relocations(direct, reloc_section)
            self.assertEqual(committed.getvalue(), direct.getvalue())


if __name__ == '__main__':
    unittest.main()
