#-------------------------------------------------------------------------------
# elftools: elf/section_data.py
#
# Logical range readers for ELF section data, including incremental ZLIB
# decoding for SHF_COMPRESSED sections.
#
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

import io
import zlib
from typing import TYPE_CHECKING, Any, Self

from ..common.exceptions import ELFCompressionError, ELFParseError
from ..common.utils import stream_read

if TYPE_CHECKING:
    from .sections import Section


DEFAULT_DECODE_CHUNK_SIZE = 256


class SectionDataReader:
    """A seekable, independently positioned reader for section logical data.

    Each reader owns its own logical cursor and decode pipeline, so several
    readers can inspect the same section (and even the same underlying
    stream) without seeing each other's progress.

    For compressed sections, forward reads reuse one persistent ZLIB decoder
    and a bounded read-ahead buffer. When a seek leaves the retained buffer,
    the explicit relocation rule applies: discard the current decoder,
    restart at the first compressed byte after the ``Elf_Chdr`` header, and
    decode/discard output until the requested logical offset is reached.

    Completion is only reported after the decoder has reached the real ZLIB
    endpoint and the number of decoded logical bytes matches the section's
    declared ``data_size``. Reading a requested partial interval never sets
    the completed state.

    The reader borrows the section's stream. :meth:`close` releases only
    reader-local decode state and never closes the stream or the owning
    ``ELFFile``.
    """

    def __init__(
        self,
        section: Section,
        offset: int = 0,
        *,
        decode_chunk_size: int = DEFAULT_DECODE_CHUNK_SIZE,
    ) -> None:
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise TypeError('offset must be an integer')
        if isinstance(decode_chunk_size, bool) or not isinstance(
            decode_chunk_size, int
        ):
            raise TypeError('decode_chunk_size must be an integer')
        if decode_chunk_size <= 0:
            raise ValueError('decode_chunk_size must be a positive integer')

        data_size = section.data_size
        if offset < 0 or offset > data_size:
            raise ELFParseError(
                f'Logical offset {offset} is outside section data size '
                f'{data_size}'
            )

        self._section = section
        self._size = data_size
        self._decode_chunk_size = decode_chunk_size
        self._offset = offset
        self._closed = False

        # Decode pipeline state. ``_pending`` holds decoded bytes ready to
        # serve; ``_pending_pos`` is the logical offset of ``_pending[0]``.
        self._decoder: zlib.Decompress | None = None
        self._pending = bytearray()
        self._pending_pos = 0
        self._source_start = 0
        self._source_end = 0
        self._source_pos = 0
        self._source_depleted = False
        self._produced = 0
        self._decoder_eof = False

        # Completion is deliberately tri-state: None means the endpoint has
        # not been confirmed yet, True/False record the length verdict.
        self._endpoint_confirmed = False
        self._length_matches: bool | None = None

    @property
    def section(self) -> Section:
        """The section whose logical data this reader accesses."""
        return self._section

    @property
    def closed(self) -> bool:
        """Whether this borrowed reader has been closed."""
        return self._closed

    @property
    def position(self) -> int:
        """The current logical offset, independent of other readers."""
        return self._offset

    @property
    def size(self) -> int:
        """The declared logical size of the section."""
        return self._size

    @property
    def complete(self) -> bool:
        """Whether the real endpoint was confirmed and the length matches."""
        return self._endpoint_confirmed and self._length_matches is True

    @property
    def is_complete(self) -> bool:
        """Alias for :attr:`complete`."""
        return self.complete

    @property
    def endpoint_confirmed(self) -> bool:
        """Whether the underlying reader reached its actual endpoint."""
        return self._endpoint_confirmed

    @property
    def length_matches(self) -> bool | None:
        """Whether the decoded length matched ``Section.data_size``.

        ``None`` means the endpoint has not yet been confirmed.
        """
        return self._length_matches

    @property
    def eof(self) -> bool:
        """Whether a complete, length-verified end has been reached."""
        return self.complete

    def tell(self) -> int:
        """Return the current logical offset."""
        self._require_open()
        return self._offset

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        """Seek to a logical offset and return the resulting position."""
        self._require_open()
        if whence == io.SEEK_SET:
            target = offset
        elif whence == io.SEEK_CUR:
            target = self._offset + offset
        elif whence == io.SEEK_END:
            target = self._size + offset
        else:
            raise ValueError(f'Unsupported seek whence: {whence}')

        if (
            isinstance(target, bool)
            or not isinstance(target, int)
            or target < 0
            or target > self._size
        ):
            raise ELFParseError(
                f'Logical seek target {target!r} is outside '
                f'[0, {self._size}]'
            )

        if self._section.compressed:
            self._seek_compressed(target)
        else:
            self._offset = target
        return self._offset

    def read(self, size: int | None = -1) -> bytes:
        """Read up to ``size`` logical bytes at the current offset.

        A negative size or ``None`` reads until the logical end. As with a
        file-like reader, a short final read is possible at the real end.
        """
        self._require_open()
        if size is None:
            size = -1
        if isinstance(size, bool) or not isinstance(size, int):
            raise TypeError('size must be an integer or None')
        if size == 0:
            return b''

        remaining = self._size - self._offset
        if remaining <= 0:
            return b''
        wanted = remaining if size < 0 else min(size, remaining)

        if self._section.compressed:
            data = self._read_compressed(wanted)
        elif self._section.header['sh_type'] == 'SHT_NOBITS':
            data = self._read_nobits(wanted)
        else:
            data = self._read_file_backed(wanted)

        if self._offset >= self._size or len(data) < wanted:
            self._confirm_end()
        return data

    def verify_completion(self) -> bool:
        """Explicitly drain and verify the section endpoint.

        Returns ``True`` when the actual endpoint was reached and the decoded
        length matches the declared logical size. Corrupt or truncated
        compressed data raises :class:`ELFCompressionError`, matching
        :meth:`Section.data`.
        """
        self._require_open()
        self._confirm_end()
        return self.complete

    def check_completion(self) -> bool:
        """Alias for :meth:`verify_completion`."""
        return self.verify_completion()

    def completion_report(self) -> dict[str, Any]:
        """Return an observable completion and cursor report."""
        return {
            'section': self._section.name,
            'position': self._offset,
            'expected_size': self._size,
            'produced_size': self._produced,
            'endpoint_confirmed': self._endpoint_confirmed,
            'length_matches': self._length_matches,
            'complete': self.complete,
        }

    def close(self) -> None:
        """Release reader-local state without closing the borrowed stream."""
        if self._closed:
            return
        self._closed = True
        self._pending.clear()
        self._decoder = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: Any,
    ) -> None:
        self.close()

    def _require_open(self) -> None:
        if self._closed:
            raise ValueError('I/O operation on closed SectionDataReader')

    def _read_file_backed(self, wanted: int) -> bytes:
        physical_offset = self._section['sh_offset'] + self._offset
        data = stream_read(self._section.stream, physical_offset, wanted)
        self._offset += len(data)
        self._produced += len(data)
        return data

    def _read_nobits(self, wanted: int) -> bytes:
        try:
            data = b'\0' * wanted
        except OverflowError as exc:
            raise ELFParseError(
                f'NOBITS section size {self._size} is too large'
            ) from exc
        self._offset += len(data)
        self._produced += len(data)
        return data

    def _ensure_compressed_decoder(self) -> None:
        if self._decoder is not None:
            return

        compression_type = self._section._compression_type
        if compression_type != 'ELFCOMPRESS_ZLIB':
            if isinstance(compression_type, int):
                raise ELFCompressionError(
                    f'Unknown compression type: {compression_type:#0x}'
                )
            raise ELFCompressionError(
                f'Unknown compression type: {compression_type!r}'
            )

        self._decoder = zlib.decompressobj()
        header_size = self._section.structs.Elf_Chdr.sizeof()
        section_offset = self._section['sh_offset']
        self._source_start = section_offset + header_size
        self._source_end = section_offset + self._section['sh_size']
        self._source_pos = self._source_start
        self._source_depleted = False
        self._pending.clear()
        self._pending_pos = 0
        self._produced = 0
        self._decoder_eof = False

    def _pump_compressed_chunk(self) -> None:
        """Read one bounded compressed chunk and feed the decoder."""
        self._ensure_compressed_decoder()
        assert self._decoder is not None

        if self._source_pos >= self._source_end:
            self._source_depleted = True
            self._flush_compressed_decoder()
            return

        chunk_size = min(
            self._decode_chunk_size, self._source_end - self._source_pos
        )
        self._section.stream.seek(self._source_pos)
        chunk = self._section.stream.read(chunk_size)
        if len(chunk) != chunk_size:
            raise ELFParseError(
                f'Expected {chunk_size} compressed bytes at file offset '
                f'{self._source_pos}, found {len(chunk)}'
            )

        self._source_pos += len(chunk)
        if self._source_pos >= self._source_end:
            self._source_depleted = True

        try:
            output = self._decoder.decompress(chunk)
        except zlib.error as exc:
            raise ELFCompressionError(
                f'Error decompressing section {self._section.name!r}: {exc}'
            ) from exc

        if output:
            self._pending.extend(output)
            self._produced += len(output)
        if self._decoder.eof:
            self._decoder_eof = True

    def _flush_compressed_decoder(self) -> None:
        if self._decoder is None or self._decoder_eof:
            return
        try:
            output = self._decoder.flush()
        except zlib.error as exc:
            raise ELFCompressionError(
                f'Error finishing decompression of section '
                f'{self._section.name!r}: {exc}'
            ) from exc

        if output:
            self._pending.extend(output)
            self._produced += len(output)
        self._decoder_eof = bool(self._decoder.eof)

    def _read_compressed(self, wanted: int) -> bytes:
        self._ensure_compressed_decoder()
        result = bytearray()

        while len(result) < wanted:
            pending_end = self._pending_pos + len(self._pending)
            if self._offset < pending_end:
                # The cursor lies inside the retained decoded buffer.
                index = self._offset - self._pending_pos
                take = min(
                    wanted - len(result), len(self._pending) - index
                )
                result.extend(self._pending[index:index + take])
                self._offset += take
                # Drop the consumed prefix and rebase the buffer at the cursor.
                del self._pending[:index + take]
                self._pending_pos = self._offset
            elif self._decoder_eof or self._source_depleted:
                # No more logical bytes can be produced.
                break
            else:
                self._pump_compressed_chunk()

        return bytes(result)

    def _seek_compressed(self, target: int) -> None:
        if target == self._offset:
            return

        # Fast path: the target is still covered by decoded read-ahead that
        # this reader retained, so the decode progress is reused.
        if (
            self._decoder is not None
            and self._pending
            and self._pending_pos <= target
            < self._pending_pos + len(self._pending)
        ):
            self._offset = target
            return

        # Explicit relocation rule for anything outside the retained window
        # (notably backward seeks and jumps into the middle): discard the
        # current decoder and restart the ZLIB stream at the first payload
        # byte after the compression header. The next read decodes and
        # discards output until the target logical offset is reached.
        self._decoder = None
        self._pending.clear()
        self._pending_pos = 0
        self._produced = 0
        self._decoder_eof = False
        self._source_depleted = False
        self._endpoint_confirmed = False
        self._length_matches = None
        self._offset = target

    def _confirm_end(self) -> None:
        """Drain the pipeline and record the cautious completion verdict."""
        if self._endpoint_confirmed and self._length_matches is True:
            return

        if self._section.compressed:
            self._ensure_compressed_decoder()
            while not self._decoder_eof:
                if self._source_pos < self._source_end:
                    self._pump_compressed_chunk()
                else:
                    self._flush_compressed_decoder()
                    if not self._decoder_eof:
                        raise ELFCompressionError(
                            f'Compressed section {self._section.name!r} '
                            'ended before the end of the ZLIB stream'
                        )

            self._endpoint_confirmed = True
            self._length_matches = self._produced == self._size
            if not self._length_matches:
                raise ELFCompressionError(
                    f'Decompressed data is {self._produced} bytes long, '
                    f'should be {self._size} bytes long'
                )
            return

        # For ordinary file-backed sections (and NOBITS), the section header
        # already gives the exact logical size and every range is bounded, so
        # reaching the cursor end confirms the endpoint.
        self._endpoint_confirmed = True
        self._length_matches = self._offset == self._size
        if not self._length_matches:
            raise ELFParseError(
                f'Section data is {self._offset} bytes long, should be '
                f'{self._size} bytes long'
            )
