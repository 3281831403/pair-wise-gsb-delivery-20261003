"""
ELF template information for a module's thread-local storage.

Everything in this module comes straight out of the ELF file via pyelftools:
the ``PT_TLS`` program header and the ``STT_TLS`` dynamic symbols.  It can
therefore only answer "what does the template look like?" - the initial image
copied when a thread first instantiates the block.  It can never answer "what
does this thread see right now?", which is the sample log's job.
"""
from __future__ import annotations

import os
from typing import Iterator, Optional, Union

from elftools.elf.elffile import ELFFile
from elftools.elf.sections import SymbolTableSection

from .model import TlsSymbolInfo


PathLike = Union[str, os.PathLike]


class TlsTemplateError(Exception):
    """Raised when an ELF file cannot yield the requested TLS metadata."""


class TlsTemplate:
    """Read-only view of the TLS layout declared by one ELF module."""

    def __init__(self, path: PathLike):
        self._path = os.fspath(path)
        self._file = open(self._path, 'rb')
        try:
            self._elf = ELFFile(self._file)
            self._little_endian = self._elf.little_endian
            self._tls_segment = self._find_tls_segment()
            self._symbols = self._parse_tls_symbols()
        except BaseException:
            self._file.close()
            raise

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> 'TlsTemplate':
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def path(self) -> str:
        return self._path

    @property
    def little_endian(self) -> bool:
        return self._little_endian

    @property
    def has_tls(self) -> bool:
        return self._tls_segment is not None

    @property
    def tls_file_size(self) -> int:
        """``p_filesz`` of PT_TLS: bytes carrying an initial value (.tdata)."""
        if self._tls_segment is None:
            raise TlsTemplateError(f'{self._path}: module has no PT_TLS')
        return self._tls_segment['p_filesz']

    @property
    def tls_memory_size(self) -> int:
        """``p_memsz`` of PT_TLS: total per-thread block size (.tdata+.tbss)."""
        if self._tls_segment is None:
            raise TlsTemplateError(f'{self._path}: module has no PT_TLS')
        return self._tls_segment['p_memsz']

    def initial_block(self) -> bytes:
        """Template image of the whole TLS block, zero-padded to p_memsz.

        The on-disk PT_TLS image only covers ``p_filesz``; the remaining
        ``p_memsz - p_filesz`` bytes are .tbss and start at zero.
        """
        if self._tls_segment is None:
            raise TlsTemplateError(f'{self._path}: module has no PT_TLS')
        image = self._tls_segment.data()
        padding = self.tls_memory_size - len(image)
        if padding > 0:
            image = image + b'\x00' * padding
        return image

    def variable_names(self) -> list[str]:
        return list(self._symbols)

    def get_symbol(self, name: str) -> Optional[TlsSymbolInfo]:
        info = self._symbols.get(name)
        if info is None:
            return None
        block = self.initial_block()
        end = min(info.offset + info.size, len(block))
        initial = block[info.offset:end]
        if len(initial) < info.size:
            initial = initial + b'\x00' * (info.size - len(initial))
        return TlsSymbolInfo(
            name=info.name,
            offset=info.offset,
            size=info.size,
            initial_bytes=initial,
        )

    def iter_symbols(self) -> Iterator[TlsSymbolInfo]:
        for name in self._symbols:
            symbol = self.get_symbol(name)
            if symbol is not None:
                yield symbol

    def _find_tls_segment(self):
        for segment in self._elf.iter_segments():
            if segment['p_type'] == 'PT_TLS':
                return segment
        return None

    def _parse_tls_symbols(self) -> dict[str, TlsSymbolInfo]:
        symbols: dict[str, TlsSymbolInfo] = {}
        for section in self._elf.iter_sections():
            if not isinstance(section, SymbolTableSection):
                continue
            for symbol in section.iter_symbols():
                if symbol['st_info']['type'] != 'STT_TLS':
                    continue
                name = symbol.name
                if not name or name in symbols:
                    # .dynsym and .symtab describe the same variables; the
                    # first definition wins and keeps the table de-duplicated.
                    continue
                symbols[name] = TlsSymbolInfo(
                    name=name,
                    offset=symbol['st_value'],
                    size=symbol['st_size'],
                    initial_bytes=b'',
                )
        return symbols

    def decode_int(self, data: bytes, *, signed: bool = False) -> int:
        """Decode runtime/template bytes using the module's ELF endianness."""
        return int.from_bytes(
            data,
            'little' if self._little_endian else 'big',
            signed=signed,
        )
