#-------------------------------------------------------------------------------
# test/ifunc_elf_builder.py
#
# Minimal ELF64 little-endian builder used only by the ifunc_diag tests. It
# constructs a dynamic object containing an STT_GNU_IFUNC symbol, an ordinary
# imported function symbol and the matching relocations, without invoking any
# external assembler or linker (the sandbox toolchain cannot link ELF here).
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
import struct

STT_GNU_IFUNC = 10
STT_FUNC = 2
STB_GLOBAL = 1


class ELFBuilder:
    def __init__(self) -> None:
        self.symbols: list[dict[str, object]] = []
        self.relocations: list[dict[str, int]] = []

    def add_symbol(
        self,
        name: str,
        value: int,
        stype: int,
        bind: int = STB_GLOBAL,
        shndx: int | str = 1,
        size: int = 0,
    ) -> None:
        self.symbols.append({
            'name': name,
            'value': value,
            'type': stype,
            'bind': bind,
            'shndx': shndx,
            'size': size,
        })

    def add_relocation(self, symbol_name: str, offset: int, reltype: int) -> None:
        self.relocations.append({'symbol': symbol_name, 'offset': offset, 'type': reltype})

    def build(self, path: str) -> str:
        dynstr = self._dynstr_blob()
        name_offsets = self._name_offsets(dynstr)
        dynsym = self._dynsym_blob(name_offsets)
        rela = self._rela_blob(name_offsets)

        # Section data blobs and their headers are assembled with simple,
        # non-overlapping file offsets after the 64-byte ELF header.
        header_size = 64
        shstr = (
            b'\x00.shstrtab\x00.dynstr\x00.dynsym\x00.rela.dyn\x00.text\x00'
        )
        shstr_offsets = {
            '.shstrtab': 1,
            '.dynstr': 11,
            '.dynsym': 19,
            '.rela.dyn': 27,
            '.text': 37,
        }
        text = b'\xc3' * 16  # one short executable region

        blobs = [dynstr, dynsym, rela, text, shstr]
        offsets: list[int] = []
        cursor = header_size
        for blob in blobs:
            offsets.append(cursor)
            cursor += len(blob)
        section_header_offset = cursor

        # e_shnum = null + 5 sections.
        e_shnum = 6
        e_shentsize = 64
        header = self._elf_header(section_header_offset, e_shnum, e_shentsize)

        sections = [
            self._section_header(0, 0, 0, 0, 0, 0, 0, 0, 0, 0),  # SHN_UNDEF
            self._section_header(
                shstr_offsets['.dynstr'], 3, 0x11, 0,
                offsets[0], len(dynstr), 0, 0, 1, 0),
            self._section_header(
                shstr_offsets['.dynsym'], 11, 0x6, 0,
                offsets[1], len(dynsym), 1, 0, 8, 24),
            self._section_header(
                shstr_offsets['.rela.dyn'], 4, 0x4, 0,
                offsets[2], len(rela), 2, 0, 8, 24),
            self._section_header(
                shstr_offsets['.text'], 1, 0x6, 0x10,
                offsets[3], len(text), 0, 0, 16, 0),
            self._section_header(
                shstr_offsets['.shstrtab'], 3, 0, 0,
                offsets[4], len(shstr), 0, 0, 1, 0),
        ]

        with open(path, 'wb') as handle:
            handle.write(header)
            for blob in blobs:
                handle.write(blob)
            for section in sections:
                handle.write(section)
        return path

    def _dynstr_blob(self) -> bytes:
        names = [''] + [str(item['name']) for item in self.symbols]
        blob = b''
        for name in names:
            blob += name.encode('ascii') + b'\x00'
        return blob

    @staticmethod
    def _name_offsets(dynstr: bytes) -> dict[str, int]:
        offsets: dict[str, int] = {}
        cursor = 0
        while cursor < len(dynstr):
            end = dynstr.index(0, cursor)
            offsets[dynstr[cursor:end].decode('ascii')] = cursor
            cursor = end + 1
        return offsets

    def _dynsym_blob(self, name_offsets: dict[str, int]) -> bytes:
        # Symbol index 0 is the mandatory null symbol.
        # Elf64_Sym: st_name(I), st_info(B), st_other(B), st_shndx(H),
        # st_value(Q), st_size(Q).
        blob = struct.pack('<IBBHQQ', 0, 0, 0, 0, 0, 0)
        for item in self.symbols:
            stype = item['type']
            type_value = int(stype)
            bind = item['bind']
            bind_value = int(bind)
            info = (bind_value << 4) | (type_value & 0xF)
            shndx = item['shndx']
            if isinstance(shndx, str):
                shndx = 0 if shndx == 'SHN_UNDEF' else 1
            blob += struct.pack(
                '<IBBHQQ',
                name_offsets[str(item['name'])],
                info,
                0,
                int(shndx),
                int(item['value']),
                int(item['size']),
            )
        return blob

    def _rela_blob(self, name_offsets: dict[str, int]) -> bytes:
        sym_index = {
            str(item['name']): index + 1
            for index, item in enumerate(self.symbols)
        }
        blob = b''
        for relocation in self.relocations:
            symbol_index = sym_index[relocation['symbol']]
            info = (symbol_index << 32) | (relocation['type'] & 0xFFFFFFFF)
            blob += struct.pack('<QQq', relocation['offset'], info, 0)
        return blob

    @staticmethod
    def _elf_header(
        shoff: int, shnum: int, shentsize: int
    ) -> bytes:
        e_ident = b'\x7fELF' + bytes([2, 1, 1, 0]) + bytes(8)
        return e_ident + struct.pack(
            '<HHIQQQIHHHHHH',
            3,           # ET_DYN
            62,          # EM_X86_64
            1,           # EV_CURRENT
            0,           # e_entry
            0,           # e_phoff
            shoff,       # e_shoff
            0,           # e_flags
            64,          # e_ehsize
            0, 0,        # e_phentsize, e_phnum
            shentsize,
            shnum,
            5,           # e_shstrndx
        )

    @staticmethod
    def _section_header(
        name: int,
        stype: int,
        flags: int,
        addr: int,
        offset: int,
        size: int,
        link: int,
        info: int,
        addralign: int,
        entsize: int,
    ) -> bytes:
        return struct.pack(
            '<IIQQQQIIQQ',
            name, stype, flags, addr, offset, size, link, info, addralign, entsize
        )


def build_sample_ifunc_elf(path: str) -> str:
    """A reusable dynamic object: one IFUNC, one plain imported control."""
    builder = ELFBuilder()
    # IFUNC resolver and the two candidate implementations live in .text.
    builder.add_symbol('resolve_memcpy', 0x10, STT_FUNC, shndx=4)
    builder.add_symbol('memcpy_avx', 0x20, STT_FUNC, shndx=4)
    builder.add_symbol('memcpy_sse', 0x30, STT_FUNC, shndx=4)
    builder.add_symbol(
        'memcpy', 0x10, STT_GNU_IFUNC, bind=STB_GLOBAL, shndx=4
    )
    # Ordinary imported control symbol (undefined in this object).
    builder.add_symbol('puts', 0, STT_FUNC, shndx='SHN_UNDEF')

    # R_X86_64_GLOB_DAT == 6, R_X86_64_JUMP_SLOT == 7.
    builder.add_relocation('memcpy', offset=0x2010, reltype=6)
    builder.add_relocation('puts', offset=0x2018, reltype=7)
    return builder.build(path)
