import os

from typing import TYPE_CHECKING

from tomlkit.api import loads
from tomlkit.toml_document import TOMLDocument


if TYPE_CHECKING:
    from _typeshed import StrPath as _StrPath
else:
    from typing import Union

    _StrPath = Union[str, os.PathLike]


def _normalize_line_endings(content: str, linesep: str) -> str:
    """Rewrite structural line endings to ``linesep``, leaving values alone.

    Line breaks inside a string literal are part of the TOML *data* (a
    multiline value may legitimately mix LF and CRLF, contain backslashes or
    ``#`` characters), so the scanner tracks string state instead of blindly
    replacing ``\\n``. The scanner recognizes every string type
    (single-/multi-line, basic/literal) and copies their bodies verbatim.
    """
    out: list[str] = []
    i = 0
    length = len(content)
    while i < length:
        char = content[i]
        if char in ("'", '"'):
            quote = char
            multiline = content.startswith(quote * 3, i)
            if multiline:
                delim = quote * 3
            else:
                delim = quote
            end = i + len(delim)
            if multiline:
                # Copy the whole multiline body verbatim: only the closing
                # delimiter ends it. In a basic string a backslash escapes the
                # next character (including a quote), while literal strings
                # have no escapes.
                while end < length and not content.startswith(delim, end):
                    if quote == '"' and content[end] == "\\":
                        end += 1
                    end += 1
            else:
                while end < length and content[end] != delim:
                    if quote == '"' and content[end] == "\\":
                        end += 1
                    end += 1
            end = min(end + len(delim), length)
            out.append(content[i:end])
            i = end
            continue

        if linesep == "\r\n":
            if char == "\r" and i + 1 < length and content[i + 1] == "\n":
                out.append("\r\n")
                i += 2
            elif char == "\n":
                out.append("\r\n")
                i += 1
            else:
                # A bare CR outside strings is not a TOML line ending; the
                # parser would have rejected it, so copy it untouched.
                out.append(char)
                i += 1
        else:
            if char == "\r" and i + 1 < length and content[i + 1] == "\n":
                # CRLF inside a string never reaches here; outside strings a
                # CRLF pair is structural and becomes LF.
                out.append("\n")
                i += 2
            else:
                out.append(char)
                i += 1

    return "".join(out)


class TOMLFile:
    """
    Represents a TOML file.

    :param path: path to the TOML file
    """

    def __init__(self, path: _StrPath) -> None:
        self._path = path
        self._linesep: str = os.linesep

    def read(self) -> TOMLDocument:
        """Read the file content as a :class:`tomlkit.toml_document.TOMLDocument`."""
        with open(self._path, encoding="utf-8", newline="") as f:
            content = f.read()

            # check if consistent line endings
            num_newline = content.count("\n")
            if num_newline > 0:
                num_win_eol = content.count("\r\n")
                if num_win_eol == num_newline:
                    self._linesep = "\r\n"
                elif num_win_eol == 0:
                    self._linesep = "\n"
                else:
                    self._linesep = "mixed"

            # The parser understands CRLF natively; feeding the original bytes
            # keeps line breaks inside multiline string values (which are data,
            # not structure) byte-for-byte instead of flattening them to LF
            # first and guessing the boundaries again on write-back.
            return loads(content)

    def write(self, data: TOMLDocument) -> None:
        """Write the TOMLDocument to the file."""
        content = data.as_string()

        # apply linesep
        if self._linesep == "\n":
            content = _normalize_line_endings(content, "\n")
        elif self._linesep == "\r\n":
            content = _normalize_line_endings(content, "\r\n")

        with open(self._path, "w", encoding="utf-8", newline="") as f:
            f.write(content)
