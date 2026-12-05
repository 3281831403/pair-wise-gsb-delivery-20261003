#-------------------------------------------------------------------------------
# elftools: ar/archivefile.py
#
# ArchiveFile - read-only member directory for static library archives in
# the GNU/SysV ar(5) format, including thin archives and the GNU long-name
# table (the "//" member).
#
# Members are reported by their stable byte positions rather than their
# display names, so members sharing a name (which is legal and common when a
# GNU long-name table is used) remain distinguishable. A member is turned
# into an ELFFile by handing the bounded stream returned from
# ArchiveMember.stream() to the existing ELFFile constructor.
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

import io
import os
from typing import IO, TYPE_CHECKING

from ..common.exceptions import ELFError, ELFParseError
from ..common.utils import check_file_range

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

# Global header marking every ar archive, thin archives included.
ARCHIVE_MAGIC = b'!<arch>\n'
ARCHIVE_MAGIC_SIZE = len(ARCHIVE_MAGIC)
THIN_MAGIC = b'!<thin>\n'

# Every member header is a fixed 60-byte ASCII record terminated by "`\n".
MEMBER_HEADER_SIZE = 60
MEMBER_HEADER_TERMINATOR = b'`\n'

# GNU special members. Their bodies are archive metadata, not object files.
SYMBOL_TABLE_NAME = '/'
LONG_NAME_TABLE_NAME = '//'


class _BoundedStream(io.RawIOBase):
    """ Read-only view over a fixed byte range of another stream.

        Reads are clamped to [offset, offset + size) of the underlying
        stream, so a member can never borrow bytes from the following member
        or from the padding byte that follows odd-sized members. Each read
        seeks the shared underlying stream, so independent views may be used
        without interfering with each other.
    """
    def __init__(self, stream: IO[bytes], offset: int, size: int) -> None:
        self._stream = stream
        self._offset = offset
        self._size = size
        self._position = 0

    def readable(self) -> bool:
        return True

    def writable(self) -> bool:
        return False

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            new_position = offset
        elif whence == io.SEEK_CUR:
            new_position = self._position + offset
        elif whence == io.SEEK_END:
            new_position = self._size + offset
        else:
            raise ValueError(f'Invalid whence value {whence}')
        if new_position < 0:
            raise ValueError('Cannot seek before the start of the member')
        self._position = new_position
        return new_position

    def readinto(self, bytearray_buffer: bytearray) -> int:
        remaining = self._size - self._position
        count = min(len(bytearray_buffer), max(remaining, 0))
        if count == 0:
            return 0
        self._stream.seek(self._offset + self._position)
        data = self._stream.read(count)
        count = len(data)
        bytearray_buffer[:count] = data
        self._position += count
        return count

    def close(self) -> None:
        # The bounded view does not own the shared underlying stream.
        super().close()


class ArchiveMember:
    """ A single member listed in an :class:`ArchiveFile` directory.

        ``name`` is the display name resolved from the member header and the
        GNU long-name table; distinct members may share a name. The stable
        identity of a member is its byte position:

            header_offset:
                Absolute offset of the 60-byte member header in the archive.

            data_offset:
                Absolute offset at which the member's payload begins.

            size:
                Payload length in bytes, excluding any ar padding byte.

        ``is_thin`` marks members of thin archives whose payload lives in an
        external file rather than in the archive itself.
    """
    __slots__ = (
        'name', 'header_offset', 'data_offset', 'size', 'is_thin',
        '_archive',
    )

    def __init__(
        self,
        name: str,
        header_offset: int,
        data_offset: int,
        size: int,
        is_thin: bool,
        archive: ArchiveFile,
    ) -> None:
        self.name = name
        self.header_offset = header_offset
        self.data_offset = data_offset
        self.size = size
        self.is_thin = is_thin
        self._archive = archive

    @property
    def is_external(self) -> bool:
        """ True when the payload is stored outside a thin archive. """
        return self.is_thin

    def is_available(self) -> bool:
        """ Whether the member payload can be opened without a loader.

            In-archive members are always available. A thin member is
            available only when its owning ArchiveFile was given a
            stream_loader that can resolve its external file.
        """
        return not self.is_thin or self._archive._stream_loader is not None

    def stream(self) -> IO[bytes]:
        """ Return a bounded, read-only stream over the member payload.

            The stream never reads past ``data_offset + size``; ar padding
            bytes and neighbouring members are unreachable through it. For a
            thin member the archive's stream_loader is invoked to open the
            external file, which is then bounded to the recorded member
            size.

            The returned stream is suitable for direct use with
            ``ELFFile(member.stream())`` and may be closed without closing
            the underlying archive stream.
        """
        if self.is_thin:
            loader = self._archive._stream_loader
            if loader is None:
                raise ELFError(
                    f"Thin archive member {self.name!r} requires a "
                    "stream_loader to read its external file")
            external_stream = loader(self.name)
            return _BoundedStream(external_stream, 0, self.size)
        return _BoundedStream(
            self._archive.stream, self.data_offset, self.size)

    def __repr__(self) -> str:
        kind = 'thin' if self.is_thin else 'ar'
        return (f"<ArchiveMember {kind} {self.name!r} "
                f"header_offset={self.header_offset} "
                f"data_offset={self.data_offset} size={self.size}>")


class ArchiveFile:
    """ Read-only member directory for a GNU/SysV static library archive.

        Creation: the constructor accepts a binary stream whose contents are
        an ar archive, optionally followed by a ``stream_loader`` callable.
        The loader takes a member name (a relative path for thin archives)
        and returns a binary stream holding that external file; it is only
        invoked when a thin member's payload is actually opened via
        :meth:`ArchiveMember.stream`.

        The constructor only parses member headers, so object payloads - and
        external thin-archive files - are never read until a caller asks for
        a member stream. Symbol tables and the GNU long-name table are
        consumed for directory bookkeeping but are never listed as members.
    """
    def __init__(
        self,
        stream: IO[bytes],
        stream_loader: Callable[[str], IO[bytes]] | None = None,
    ) -> None:
        self.stream = stream
        self._stream_loader = stream_loader

        self.stream.seek(0, io.SEEK_END)
        self._file_size = self.stream.tell()

        self.stream.seek(0)
        magic = self.stream.read(ARCHIVE_MAGIC_SIZE)
        if magic == THIN_MAGIC:
            self.is_thin = True
        elif magic == ARCHIVE_MAGIC:
            self.is_thin = False
        else:
            raise ELFError('Not an ar archive: bad global magic')

        self._long_name_table = b''
        self._members: list[ArchiveMember] = []
        self._index_by_header_offset: dict[int, ArchiveMember] = {}
        self._parse_member_headers()

    @classmethod
    def load_from_path(
        cls,
        path: str | bytes,
        stream_loader: Callable[[str], IO[bytes]] | None = None,
    ) -> ArchiveFile:
        """ Open an archive from a local filesystem path.

            When no explicit ``stream_loader`` is given, thin-archive member
            names are resolved as paths relative to the directory holding
            the archive. The returned ArchiveFile owns the opened stream for
            its own lifetime.
        """
        stream = open(path, 'rb')  # noqa: SIM115
        decoded_path = os.fsdecode(path)
        if stream_loader is None:
            base_directory = os.path.realpath(os.path.dirname(decoded_path))

            def default_loader(member_name: str) -> IO[bytes]:
                return open(
                    os.path.join(base_directory, member_name), 'rb')

            stream_loader = default_loader
        return cls(stream, stream_loader)

    def iter_members(self) -> Iterator[ArchiveMember]:
        """ Iterate over the real members in archive order. """
        return iter(self._members)

    def get_member(self, index: int) -> ArchiveMember:
        """ Return the member at the given zero-based directory index. """
        return self._members[index]

    def num_members(self) -> int:
        """ Number of real (non-metadata) members in the archive. """
        return len(self._members)

    def get_member_by_offset(self, offset: int) -> ArchiveMember:
        """ Find a member by a stable byte position.

            Accepts either the member's ``header_offset`` or its
            ``data_offset``, so a position recorded in a report can reopen
            the exact same member even when display names collide.
        """
        member = self._index_by_header_offset.get(offset)
        if member is not None:
            return member
        for candidate in self._members:
            if candidate.data_offset == offset:
                return candidate
        raise KeyError(f'No archive member at offset {offset}')

    def close(self) -> None:
        """ Close the underlying archive stream. """
        self.stream.close()

    def __enter__(self) -> ArchiveFile:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def __len__(self) -> int:
        return len(self._members)

    def __iter__(self) -> Iterator[ArchiveMember]:
        return self.iter_members()

    def __repr__(self) -> str:
        kind = 'thin' if self.is_thin else 'ar'
        return f"<ArchiveFile {kind} {len(self._members)} member(s)>"

    #------------------------- PRIVATE -------------------------

    def _parse_member_headers(self) -> None:
        offset = ARCHIVE_MAGIC_SIZE
        while offset < self._file_size:
            header_offset = offset
            header = self._read_header(offset)
            name_field = self._decode_field(header[0:16])
            size = self._parse_int_field(header[48:58], 'member size')
            data_offset = offset + MEMBER_HEADER_SIZE

            if (name_field == SYMBOL_TABLE_NAME
                    or name_field == LONG_NAME_TABLE_NAME
                    or name_field.startswith('/SYM64')):
                # Metadata members: remember the long-name table, but never
                # expose either kind as a loadable member.
                if name_field == LONG_NAME_TABLE_NAME:
                    check_file_range(data_offset, size, self._file_size)
                    self.stream.seek(data_offset)
                    self._long_name_table = self.stream.read(size)
                offset = self._advance(data_offset, size)
                continue

            name = self._resolve_name(name_field, header_offset)
            member = ArchiveMember(
                name=name,
                header_offset=header_offset,
                data_offset=data_offset,
                size=size,
                is_thin=self.is_thin,
                archive=self)
            self._members.append(member)
            self._index_by_header_offset[header_offset] = member
            next_offset = (data_offset if self.is_thin
                           else self._advance(data_offset, size))
            if next_offset <= offset:
                raise ELFParseError(
                    f'Member at offset {header_offset} makes no forward '
                    'progress')
            offset = next_offset

    def _read_header(self, offset: int) -> bytes:
        check_file_range(offset, MEMBER_HEADER_SIZE, self._file_size)
        self.stream.seek(offset)
        header = self.stream.read(MEMBER_HEADER_SIZE)
        if (len(header) != MEMBER_HEADER_SIZE
                or header[58:60] != MEMBER_HEADER_TERMINATOR):
            raise ELFParseError(
                f'Truncated or malformed member header at offset {offset}')
        return header

    def _advance(self, data_offset: int, size: int) -> int:
        end = data_offset + size
        if end > self._file_size:
            raise ELFParseError(
                f'Member payload at offset {data_offset} with size {size} '
                f'exceeds archive size {self._file_size}')
        # Both regular payloads and in-archive metadata (symbol and long-name
        # tables of thin archives) are padded with one '\n' byte when they
        # end on an odd byte, so the next header always starts at an even
        # boundary.
        return end + (end & 1)

    @staticmethod
    def _decode_field(field: bytes) -> str:
        return field.rstrip(b' ').decode('latin-1')

    @staticmethod
    def _parse_int_field(field: bytes, description: str) -> int:
        text = field.rstrip(b' ').decode('latin-1')
        try:
            return int(text)
        except ValueError as exc:
            raise ELFParseError(
                f'Invalid {description}: {text!r}') from exc

    def _resolve_name(self, name_field: str, header_offset: int) -> str:
        if (name_field.startswith('/') and len(name_field) > 1
                and name_field[1:].isdigit()):
            # Reference into the GNU long-name table.
            table_offset = int(name_field[1:])
            table = self._long_name_table
            if table_offset < 0 or table_offset >= len(table):
                raise ELFParseError(
                    f'Member at offset {header_offset} references long-name '
                    f'table offset {table_offset} outside the table')
            terminator = table.find(b'\n', table_offset)
            if terminator == -1:
                raise ELFParseError(
                    f'Unterminated long name at table offset '
                    f'{table_offset}')
            raw_name = table[table_offset:terminator]
            return raw_name.rstrip(b'\x00/').decode('latin-1')
        if name_field.startswith('#1/'):
            raise ELFError(
                'BSD-style long member names (#1/) are not supported; '
                'only GNU/SysV archives are understood')
        # Ordinary short names carry a single trailing slash.
        return name_field.rstrip('/')
