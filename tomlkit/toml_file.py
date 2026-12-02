from __future__ import annotations

import os
import re
import stat
import tempfile

from typing import TYPE_CHECKING

from tomlkit._merge import merge_documents
from tomlkit.api import loads
from tomlkit.exceptions import TOMLFileChangedError
from tomlkit.toml_document import TOMLDocument


if TYPE_CHECKING:
    from _typeshed import StrPath as _StrPath
else:
    from typing import Union

    _StrPath = Union[str, os.PathLike]


class TOMLFile:
    """
    Represents a TOML file.

    :param path: path to the TOML file
    """

    def __init__(self, path: _StrPath) -> None:
        self._path = path
        self._linesep: str = os.linesep
        self._last_read_content: str | None = None

    def read(self) -> TOMLDocument:
        """Read the file content as a :class:`tomlkit.toml_document.TOMLDocument`."""
        content, self._linesep = self._normalize_eol(self._read_raw())
        self._last_read_content = content
        return loads(content)

    def write(
        self,
        data: TOMLDocument,
        *,
        merge: bool = False,
        original: TOMLDocument | str | None = None,
    ) -> None:
        """Write the TOMLDocument to the file."""
        if merge or original is not None:
            self.write_merged(data, original)
            return

        content = self._prepare_content(data.as_string(), self._linesep)

        with open(self._path, "w", encoding="utf-8", newline="") as f:
            f.write(content)
        self._last_read_content = self._normalize_eol(content)[0]

    def write_merged(
        self,
        data: TOMLDocument,
        original: TOMLDocument | str | None = None,
        *,
        attempts: int = 3,
    ) -> None:
        """Write only the changes made since the original read.

        The current file is used as the starting point, and changes between the
        original and planned documents are applied to it.  If another writer
        changes the file while the merge is in progress, the merge is retried
        against the new contents instead of overwriting those updates.
        """
        if attempts < 1:
            raise ValueError("attempts must be at least 1")

        if original is None:
            if self._last_read_content is None:
                raise ValueError(
                    "The original document is unknown; call read() first or "
                    "pass the document that was read as original"
                )
            original_content = self._last_read_content
            original_data = loads(original_content)
        elif isinstance(original, str):
            original_data = loads(original)
        else:
            original_data = original

        for _ in range(attempts):
            current_raw = self._read_raw()
            current_content, linesep = self._normalize_eol(current_raw)
            current_data = loads(current_content)
            merged = merge_documents(original_data, data, current_data)
            merged_content = self._prepare_content(merged.as_string(), linesep)

            if self._read_raw() != current_raw:
                continue

            if merged_content == current_raw:
                self._linesep = linesep
                return

            if self._write_if_unchanged(merged_content, current_raw):
                self._linesep = linesep
                return

        raise TOMLFileChangedError(self._path)

    write_merge = write_merged
    write_with_merge = write_merged

    def _read_raw(self) -> str:
        with open(self._path, encoding="utf-8", newline="") as f:
            return f.read()

    @staticmethod
    def _normalize_eol(content: str) -> tuple[str, str]:
        linesep = os.linesep
        num_newline = content.count("\n")
        if num_newline > 0:
            num_win_eol = content.count("\r\n")
            if num_win_eol == num_newline:
                linesep = "\r\n"
                content = content.replace("\r\n", "\n")
            elif num_win_eol == 0:
                linesep = "\n"
            else:
                linesep = "mixed"

        return content, linesep

    @staticmethod
    def _prepare_content(content: str, linesep: str) -> str:
        if linesep == "\n":
            content = content.replace("\r\n", "\n")
        elif linesep == "\r\n":
            content = re.sub(r"(?<!\r)\n", "\r\n", content)

        return content

    def _write_if_unchanged(self, content: str, expected: str) -> bool:
        if self._read_raw() != expected:
            return False

        target = os.fspath(self._path)
        mode = os.stat(target).st_mode
        directory = os.path.dirname(os.path.abspath(target))
        tmp_fd, tmp_path = tempfile.mkstemp(
            prefix=".tomlkit-", suffix=".tmp", dir=directory
        )
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8", newline="") as f:
                f.write(content)
            os.chmod(tmp_path, stat.S_IMODE(mode))

            if self._read_raw() != expected:
                return False

            os.replace(tmp_path, target)
            return True
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
