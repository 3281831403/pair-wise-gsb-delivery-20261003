#-------------------------------------------------------------------------------
# ifunc_diag/elfstatic.py
#
# Static-only view of an ELF image, built on the in-tree pyelftools. Nothing in
# here observes a running process: every value it returns is labelled as static
# evidence and can be reproduced offline from the file bytes.

# It answers the "declaration" half of the problem:
#   * is the symbol a GNU indirect function (STT_GNU_IFUNC)?
#   * is it an imported (undefined, dynamically resolved) symbol?
#   * where is its resolver / GOT slot in this image?
# It deliberately does not, and cannot, say which implementation a given CPU
# selected at runtime.
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from elftools.elf.dynamic import DynamicSection
from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection
from elftools.elf.sections import SymbolTableSection

from .model import EvidenceKind, ModuleInfo, StaticSymbolEvidence

STT_GNU_IFUNC = 10


@dataclass
class _SymbolHit:
    name: str
    static_vaddr: Optional[int]
    symbol_type: str
    bind: str
    is_ifunc: bool
    is_undefined: bool
    defined_here: bool


class StaticELF:
    """Lazy, read-only wrapper around one ELF file."""

    def __init__(self, path: str):
        self.path = path
        self._file = open(path, 'rb')
        try:
            self.elf = ELFFile(self._file)
        except Exception:
            self._file.close()
            raise
        self._soname = self._read_soname()
        self._build_id = self._read_build_id()

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> 'StaticELF':
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def soname(self) -> str:
        return self._soname

    @property
    def build_id(self) -> Optional[str]:
        return self._build_id

    @property
    def is_dynamic(self) -> bool:
        return self.elf.has_dynamic_info()

    def vaddr_base(self) -> int:
        """Lowest p_vaddr of any PT_LOAD segment (the image's vaddr origin)."""
        bases = [
            segment['p_vaddr']
            for segment in self.elf.iter_segments()
            if segment['p_type'] == 'PT_LOAD'
        ]
        return min(bases) if bases else 0

    def module_info(
        self,
        load_bias: int,
        start_vaddr: int,
        end_vaddr: int,
        loaded: bool,
    ) -> ModuleInfo:
        return ModuleInfo(
            soname=self._soname,
            path=self.path,
            build_id=self._build_id,
            load_bias=load_bias,
            vaddr_base=self.vaddr_base(),
            start_vaddr=start_vaddr,
            end_vaddr=end_vaddr,
            loaded=loaded,
            evidence=EvidenceKind.TRACE,
        )

    def symbol_evidence(self, name: str, owning_soname: str) -> Optional[StaticSymbolEvidence]:
        """Collect the static declaration of ``name``.

        Both the static (``.symtab``) and dynamic (``.dynsym``) tables are
        consulted. The first matching symbol wins, but relocations are always
        scanned so an undefined import still gets its GOT/PLT information.
        """
        hit = self._find_symbol(name)
        reloc = self._find_relocation(name)

        if hit is None and reloc is None:
            return None

        if hit is None:
            # Undefined import that only appears through a dynamic relocation.
            hit = _SymbolHit(
                name=name,
                static_vaddr=None,
                symbol_type='STT_NOTYPE',
                bind='STB_GLOBAL',
                is_ifunc=False,
                is_undefined=True,
                defined_here=False,
            )

        resolver_vaddr = hit.static_vaddr if hit.is_ifunc and hit.defined_here else None
        got_plt_vaddr = reloc['offset'] if reloc is not None else None
        reloc_type = reloc['type'] if reloc is not None else None

        return StaticSymbolEvidence(
            name=name,
            soname=owning_soname,
            is_ifunc=hit.is_ifunc,
            is_import=hit.is_undefined,
            symbol_type=hit.symbol_type,
            bind=hit.bind,
            static_vaddr=hit.static_vaddr,
            resolver_vaddr=resolver_vaddr,
            got_plt_vaddr=got_plt_vaddr,
            relocation_type=reloc_type,
            defined_here=hit.defined_here,
        )

    def _find_symbol(self, name: str) -> Optional[_SymbolHit]:
        for section in self.elf.iter_sections():
            if not isinstance(section, SymbolTableSection):
                continue
            for symbol in section.iter_symbols():
                if symbol.name != name:
                    continue
                info = symbol['st_info']
                raw_type = info['type']
                is_ifunc = self._is_gnu_ifunc(raw_type)
                return _SymbolHit(
                    name=name,
                    static_vaddr=symbol['st_value'] or None,
                    symbol_type=str(raw_type),
                    bind=str(info['bind']),
                    is_ifunc=is_ifunc,
                    is_undefined=symbol['st_shndx'] == 'SHN_UNDEF',
                    defined_here=symbol['st_shndx'] != 'SHN_UNDEF',
                )
        return None

    @staticmethod
    def _is_gnu_ifunc(raw_type: object) -> bool:
        # Explicit name, or the numeric/range rendering of value 10. On the
        # architectures that use GNU IFUNC (x86, aarch64, ...) STT_GNU_IFUNC
        # equals 10, which pyelftools may render as the range name STT_LOOS.
        return raw_type in ('STT_GNU_IFUNC', 'STT_LOOS', STT_GNU_IFUNC)

    def _find_relocation(self, name: str) -> Optional[dict[str, object]]:
        # Map symbol table -> symbol index -> name, then match relocations.
        for section in self.elf.iter_sections():
            if not isinstance(section, RelocationSection):
                continue
            symtab = self.elf.get_section(section['sh_link'])
            index_to_name: dict[int, str] = {}
            if isinstance(symtab, SymbolTableSection):
                for index, symbol in enumerate(symtab.iter_symbols()):
                    index_to_name[index] = symbol.name
            for relocation in section.iter_relocations():
                sym_index = relocation['r_info_sym']
                if index_to_name.get(sym_index) != name:
                    continue
                return {
                    'offset': relocation['r_offset'],
                    'type': str(relocation['r_info_type']),
                }
        return None

    def _read_soname(self) -> str:
        for section in self.elf.iter_sections():
            if not isinstance(section, DynamicSection):
                continue
            for tag in section.iter_tags():
                if tag.entry['d_tag'] == 'DT_SONAME':
                    return tag.soname
        import os

        return os.path.basename(self.path)

    def _read_build_id(self) -> Optional[str]:
        for section in self.elf.iter_sections():
            if not hasattr(section, 'iter_notes'):
                continue
            for note in section.iter_notes():
                if note['n_type'] != 'NT_GNU_BUILD_ID':
                    continue
                desc = note['n_desc']
                if isinstance(desc, bytes):
                    return desc.hex()
                return str(desc)
        return None
