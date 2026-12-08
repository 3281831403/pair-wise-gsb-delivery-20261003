"""
Python parser for gdb's machine interface interpreter.

Parses string output from gdb with the `--interpreter=mi2` flag into
structured objects.

See more at https://sourceware.org/gdb/onlinedocs/gdb/GDB_002fMI.html#GDB_002fMI
"""

import functools
import logging
import re
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Match,
    Optional,
    Pattern,
    Tuple,
    Union,
)

from pygdbmi.gdbescapes import unescape
from pygdbmi.printcolor import fmt_green
from pygdbmi.StringStream import StringStream


__all__ = [
    "GdbMiDict",
    "GdbMiList",
    "MiDict",
    "MiList",
    "parse_response",
    "response_is_finished",
]


_DEBUG = False
logger = logging.getLogger(__name__)


def _setup_logger(logger: logging.Logger, debug: bool) -> None:
    logger.propagate = False

    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("[%(filename)s:%(lineno)s - %(funcName)20s() ] %(message)s")
    )
    if debug:
        level = logging.DEBUG
    else:
        level = logging.ERROR

    logger.setLevel(level)
    logger.addHandler(handler)


_setup_logger(logger, _DEBUG)


def parse_response(gdb_mi_text: str) -> Dict:
    """Parse gdb mi text and turn it into a dictionary.

    See https://sourceware.org/gdb/onlinedocs/gdb/GDB_002fMI-Stream-Records.html#GDB_002fMI-Stream-Records
    for details on types of gdb mi output.

    Args:
        gdb_mi_text: String output from gdb

    Returns:
        dictionary with keys "type", "message", "payload", "token"
    """
    stream = StringStream(gdb_mi_text, debug=_DEBUG)

    for pattern, parser in _GDB_MI_PATTERNS_AND_PARSERS:
        match = pattern.match(gdb_mi_text)
        if match is not None:
            return parser(match, stream)

    # This was not gdb mi output, so it must have just been printed by
    # the inferior program that's being debugged
    return {
        "type": "output",
        "message": None,
        "payload": gdb_mi_text,
    }


def response_is_finished(gdb_mi_text: str) -> bool:
    """Return true if the gdb mi response is ending

    Args:
        gdb_mi_text: String output from gdb

    Returns:
        True if gdb response is finished
    """
    return _GDB_MI_RESPONSE_FINISHED_RE.match(gdb_mi_text) is not None


# ========================================================================
# All functions and variables below are used internally to parse mi output
# ========================================================================


def _parse_mi_notify(match: Match, stream: StringStream) -> Dict:
    """Parser function for matches against a notify record.

    See _GDB_MI_PATTERNS_AND_PARSERS for details."""
    message = match["message"]
    logger.debug("parsed message")
    logger.debug("%s", fmt_green(message))

    return {
        "type": "notify",
        "message": message.strip(),
        "payload": _extract_payload(match, stream),
        "token": _extract_token(match),
    }


def _parse_mi_result(match: Match, stream: StringStream) -> Dict:
    """Parser function for matches against a result record.

    See _GDB_MI_PATTERNS_AND_PARSERS for details."""
    return {
        "type": "result",
        "message": match["message"],
        "payload": _extract_payload(match, stream),
        "token": _extract_token(match),
    }


def _parse_mi_output(match: Match, stream: StringStream, output_type: str) -> Dict:
    """Parser function for matches against a console, log or target record.

    The record type must be specified in output_type.

    See _GDB_MI_PATTERNS_AND_PARSERS for details."""
    return {
        "type": output_type,
        "message": None,
        "payload": unescape(match["payload"]),
    }


def _parse_mi_finished(match: Match, stream: StringStream) -> Dict:
    """Parser function for matches against a finished record.

    See _GDB_MI_PATTERNS_AND_PARSERS for details."""
    return {
        "type": "done",
        "message": None,
        "payload": None,
    }


def _extract_token(match: Match) -> Optional[int]:
    """Extract a token from a match against a regular expression which included
    _GDB_MI_COMPONENT_TOKEN."""
    token = match["token"]
    return int(token) if token is not None else None


def _extract_payload(match: Match, stream: StringStream) -> Optional[Dict]:
    """Extract a token from a match against a regular expression which included
    _GDB_MI_COMPONENT_PAYLOAD."""
    if match["payload"] is None:
        return None

    stream.advance_past_chars([","])
    return _parse_dict(stream)


# A regular expression matching a response finished record.
_GDB_MI_RESPONSE_FINISHED_RE = re.compile(r"^\(gdb\)\s*$")

# Regular expression identifying a token in a MI record.
_GDB_MI_COMPONENT_TOKEN = r"(?P<token>\d+)?"
# Regular expression identifying a payload in a MI record.
_GDB_MI_COMPONENT_PAYLOAD = r"(?P<payload>,.*)?"

# The type of the functions which parse MI records as used by
# _GDB_MI_PATTERNS_AND_PARSERS.
_PARSER_FUNCTION = Callable[[Match, StringStream], Dict]

# A list where each item is a tuple of:
# - A compiled regular expression matching a MI record.
# - A function which is called if the regex matched with the match and a StringStream.
#   It must return a dictionary with details on the MI record..
#
# For more details on the MI , see
# https://sourceware.org/gdb/onlinedocs/gdb/GDB_002fMI-Stream-Records.html#GDB_002fMI-Stream-Records
#
# The order matters as items are iterated in ordered and that stops once a match is
# found.
_GDB_MI_PATTERNS_AND_PARSERS: List[Tuple[Pattern, _PARSER_FUNCTION]] = [
    # https://sourceware.org/gdb/onlinedocs/gdb/GDB_002fMI-Result-Records.html#GDB_002fMI-Result-Records
    # In addition to a number of out-of-band notifications,
    # the response to a gdb/mi command includes one of the following result indications:
    # done, running, connected, error, exit
    (
        re.compile(
            rf"^{_GDB_MI_COMPONENT_TOKEN}\^(?P<message>\S+?){_GDB_MI_COMPONENT_PAYLOAD}$"
        ),
        _parse_mi_result,
    ),
    # https://sourceware.org/gdb/onlinedocs/gdb/GDB_002fMI-Async-Records.html#GDB_002fMI-Async-Records
    # Async records are used to notify the gdb/mi client of additional
    # changes that have occurred. Those changes can either be a consequence
    # of gdb/mi commands (e.g., a breakpoint modified) or a result of target activity
    # (e.g., target stopped).
    (
        re.compile(
            rf"^{_GDB_MI_COMPONENT_TOKEN}[*=](?P<message>\S+?){_GDB_MI_COMPONENT_PAYLOAD}$"
        ),
        _parse_mi_notify,
    ),
    # https://sourceware.org/gdb/onlinedocs/gdb/GDB_002fMI-Stream-Records.html#GDB_002fMI-Stream-Records
    # "~" string-output
    # The console output stream contains text that should be displayed
    # in the CLI console window. It contains the textual responses to CLI commands.
    (
        re.compile(r'~"(?P<payload>.*)"', re.DOTALL),
        functools.partial(_parse_mi_output, output_type="console"),
    ),
    # https://sourceware.org/gdb/onlinedocs/gdb/GDB_002fMI-Stream-Records.html#GDB_002fMI-Stream-Records
    # "&" string-output
    # The log stream contains debugging messages being produced by gdb's internals.
    (
        re.compile(r'&"(?P<payload>.*)"', re.DOTALL),
        functools.partial(_parse_mi_output, output_type="log"),
    ),
    # https://sourceware.org/gdb/onlinedocs/gdb/GDB_002fMI-Stream-Records.html#GDB_002fMI-Stream-Records
    # "@" string-output
    # The target output stream contains any textual output from the
    # running target. This is only present when GDB's event loop is truly asynchronous,
    # which is currently only the case for remote targets.
    (
        re.compile(r'@"(?P<payload>.*)"', re.DOTALL),
        functools.partial(_parse_mi_output, output_type="target"),
    ),
    (
        _GDB_MI_RESPONSE_FINISHED_RE,
        _parse_mi_finished,
    ),
]


_WHITESPACE = [" ", "\t", "\r", "\n"]

_GDB_MI_CHAR_DICT_START = "{"
_GDB_MI_CHAR_ARRAY_START = "["
_GDB_MI_CHAR_STRING_START = '"'
_GDB_MI_VALUE_START_CHARS = [
    _GDB_MI_CHAR_DICT_START,
    _GDB_MI_CHAR_ARRAY_START,
    _GDB_MI_CHAR_STRING_START,
]
_GDB_MI_ENTRY_END_CHARS = ["}", "]", ",", ""]


_MiEntry = Tuple[Optional[str], Any]


class _MiContainer:
    """Common lossless entry bookkeeping for parsed MI dictionaries and arrays.

    A regular mapping or list remains available for code that only needs a
    single value for each key.  In addition, every value is recorded in source
    order, including values which appeared without an explicit key.  Entries
    without a key inherit the most recent key at the same nesting level, which
    is how GDB emits additional breakpoint locations and stack frames.
    """

    def _init_container(self, level: int) -> None:
        self.level = level
        self._entries: List[_MiEntry] = []
        self._raw_entries: List[_MiEntry] = []
        self._occurrences: Dict[str, List[Any]] = {}
        self._last_key: Optional[str] = None

    def _append_entry(self, raw_key: Optional[str], value: Any) -> None:
        effective_key = raw_key if raw_key is not None else self._last_key
        self._raw_entries.append((raw_key, value))
        self._entries.append((effective_key, value))
        if effective_key is not None:
            values = self._occurrences.get(effective_key)
            if values is None:
                values = []
                self._occurrences[effective_key] = values
            values.append(value)
        if raw_key is not None:
            self._last_key = raw_key
            self._store_explicit_key(raw_key, value)
        self._store_value(value)

    def _store_explicit_key(self, key: str, value: Any) -> None:
        pass

    def _store_value(self, value: Any) -> None:
        pass

    @property
    def entries(self) -> List[_MiEntry]:
        """All entries in source order, with anonymous entries inheriting the
        preceding key."""
        return list(self._entries)

    @property
    def raw_entries(self) -> List[_MiEntry]:
        """All entries in source order, exactly as they appeared in MI output.
        Anonymous entries have a key of ``None``."""
        return list(self._raw_entries)

    @property
    def pairs(self) -> List[_MiEntry]:
        return self.entries

    @property
    def ordered_entries(self) -> List[_MiEntry]:
        return self.entries

    @property
    def occurrences(self) -> Dict[str, List[Any]]:
        return {key: list(values) for key, values in self._occurrences.items()}

    @property
    def values_by_key(self) -> Dict[str, List[Any]]:
        return self.occurrences

    @property
    def duplicates(self) -> Dict[str, List[Any]]:
        return {
            key: list(values)
            for key, values in self._occurrences.items()
            if len(values) > 1
        }

    @property
    def repeated_keys(self) -> Dict[str, List[Any]]:
        return self.duplicates

    @property
    def duplicate_keys(self) -> Dict[str, List[Any]]:
        return self.duplicates

    @property
    def entry_keys(self) -> List[Optional[str]]:
        return [key for key, _ in self._entries]

    def getall(self, key: str) -> List[Any]:
        return list(self._occurrences.get(key, []))

    def get_all(self, key: str) -> List[Any]:
        return self.getall(key)

    def getlist(self, key: str) -> List[Any]:
        return self.getall(key)

    def get_list(self, key: str) -> List[Any]:
        return self.getall(key)

    def values_for(self, key: str) -> List[Any]:
        return self.getall(key)

    def iter_entries(self) -> Iterable[_MiEntry]:
        return iter(self._entries)

    def ordered_items(self) -> Iterable[_MiEntry]:
        return iter(self._entries)


class GdbMiDict(dict):
    """A dict with a lossless, ordered view of repeated MI keys.

    Standard dict access keeps the behaviour scripts already rely on: a key
    seen once maps to its value, while a key repeated explicitly maps to the
    list of its values.  Anonymous values emitted by GDB are available through
    ``entries``/``raw_entries`` and through ``getall`` without changing the
    regular mapping.
    """

    def __init__(self, level: int = 0) -> None:
        super().__init__()
        self._explicit_values: Dict[str, List[Any]] = {}
        self._init_container(level)

    def _store_explicit_key(self, key: str, value: Any) -> None:
        values = self._explicit_values.get(key)
        if values is None:
            values = []
            self._explicit_values[key] = values
        values.append(value)
        dict.__setitem__(self, key, values[0] if len(values) == 1 else values)

    _init_container = _MiContainer._init_container
    _append_entry = _MiContainer._append_entry
    _store_value = _MiContainer._store_value
    entries = _MiContainer.entries
    raw_entries = _MiContainer.raw_entries
    pairs = _MiContainer.pairs
    ordered_entries = _MiContainer.ordered_entries
    occurrences = _MiContainer.occurrences
    values_by_key = _MiContainer.values_by_key
    duplicates = _MiContainer.duplicates
    repeated_keys = _MiContainer.repeated_keys
    duplicate_keys = _MiContainer.duplicate_keys
    entry_keys = _MiContainer.entry_keys
    getall = _MiContainer.getall
    get_all = _MiContainer.get_all
    getlist = _MiContainer.getlist
    get_list = _MiContainer.get_list
    values_for = _MiContainer.values_for
    iter_entries = _MiContainer.iter_entries
    ordered_items = _MiContainer.ordered_items


class GdbMiList(list):
    """A list with a lossless, ordered view of MI array element keys.

    GDB writes arrays such as ``stack=[frame={...},frame={...}]`` and
    ``body=[bkpt={...},{...}]``.  The plain list contains the element values,
    while ``entries`` keeps the repeated ``frame``/``bkpt`` names and the
    anonymous elements in source order.
    """

    def __init__(self, level: int = 0) -> None:
        super().__init__()
        self._init_container(level)

    def _store_value(self, value: Any) -> None:
        list.append(self, value)

    _init_container = _MiContainer._init_container
    _append_entry = _MiContainer._append_entry
    _store_explicit_key = _MiContainer._store_explicit_key
    entries = _MiContainer.entries
    raw_entries = _MiContainer.raw_entries
    pairs = _MiContainer.pairs
    ordered_entries = _MiContainer.ordered_entries
    occurrences = _MiContainer.occurrences
    values_by_key = _MiContainer.values_by_key
    duplicates = _MiContainer.duplicates
    repeated_keys = _MiContainer.repeated_keys
    duplicate_keys = _MiContainer.duplicate_keys
    entry_keys = _MiContainer.entry_keys
    getall = _MiContainer.getall
    get_all = _MiContainer.get_all
    getlist = _MiContainer.getlist
    get_list = _MiContainer.get_list
    values_for = _MiContainer.values_for
    iter_entries = _MiContainer.iter_entries
    ordered_items = _MiContainer.ordered_items


MiDict = GdbMiDict
MiList = GdbMiList


def _skip_trailing_garbage(stream: StringStream) -> None:
    """Skip text following a value up to the next entry boundary."""
    while True:
        c = stream.read(1)
        if c in _GDB_MI_ENTRY_END_CHARS:
            if c:
                stream.seek(-1)
            return
        logger.debug("skipping unexpected character: " + c)


def _parse_dict(stream: StringStream, level: int = 0) -> Dict:
    """Parse a dictionary, with an optional initial ``{``.

    Entries are recorded in source order by :class:`GdbMiDict`, including
    values that GDB emits without a key (additional breakpoint locations use
    this form).
    """
    obj = GdbMiDict(level)
    first_entry = True
    root_brace = stream.index == 0

    logger.debug("%s", fmt_green("parsing dict"))

    while True:
        c = stream.read(1)
        if c in _WHITESPACE:
            continue
        if c in ["}", ""]:
            break
        if c == ",":
            continue
        if c == "{" and first_entry and root_brace:
            first_entry = False
            root_brace = False
            continue

        first_entry = False
        root_brace = False

        if c in _GDB_MI_VALUE_START_CHARS:
            stream.seek(-1)
            value = _parse_val(stream, level)
            obj._append_entry(None, value)
            _skip_trailing_garbage(stream)
            continue

        stream.seek(-1)
        key = _parse_key(stream)
        if key is None or not key.strip():
            _skip_trailing_garbage(stream)
            continue

        value = _parse_val(stream, level)
        obj._append_entry(key.strip(), value)
        _skip_trailing_garbage(stream)

    logger.debug("parsed dict")
    logger.debug("%s", fmt_green(obj))
    return obj


def _parse_key_val(
    stream: StringStream, level: int = 0
) -> Tuple[str, Union[str, List, Dict]]:
    """Parse a key and its value."""
    logger.debug("parsing key/val")
    key = _parse_key(stream)
    val = _parse_val(stream, level)
    key = key if key is not None else ""

    logger.debug("parsed key/val")
    logger.debug("%s", fmt_green(key))
    logger.debug("%s", fmt_green(val))

    return key, val


def _parse_key(stream: StringStream) -> Optional[str]:
    """Parse a key up to ``=``, or return ``None`` if no key is present."""
    logger.debug("parsing key")
    start = stream.index

    while True:
        c = stream.read(1)
        if c == "=":
            key = stream.raw_text[start : stream.index - 1].strip()
            logger.debug("parsed key:")
            logger.debug("%s", fmt_green(key))
            return key
        if c in _GDB_MI_ENTRY_END_CHARS:
            if c:
                stream.seek(-1)
            return None
        if c in _GDB_MI_VALUE_START_CHARS:
            stream.seek(-1)
            return None
        if c == "":
            return None


def _parse_val(stream: StringStream, level: int = 0) -> Union[str, List, Dict]:
    """Parse a value (a string, array, dictionary, or an empty value)."""
    logger.debug("parsing value")
    val: Any

    while True:
        c = stream.read(1)

        if c in _WHITESPACE:
            continue
        if c == "{":
            val = _parse_dict(stream, level + 1)
            break
        if c == "[":
            val = _parse_array(stream, level + 1)
            break
        if c == '"':
            val = stream.advance_past_string_with_gdb_escapes()
            break
        if c in _GDB_MI_ENTRY_END_CHARS:
            if c:
                stream.seek(-1)
            val = ""
            break

        stream.seek(-1)
        if _DEBUG:
            raise ValueError("unexpected character: %s" % c)
        logger.warn(f'unexpected character: "{c}" ({ord(c)}). Continuing.')
        val = ""
        break

    logger.debug("parsed value:")
    logger.debug("%s", fmt_green(val))
    return val


def _parse_array(stream: StringStream, level: int = 0) -> list:
    """Parse an array, with the stream positioned just after the initial ``[``.

    Element names such as ``frame`` and ``bkpt`` are retained in
    :class:`GdbMiList` even when GDB repeats the name (or omits it after the
    first element).
    """
    logger.debug("parsing array")
    arr = GdbMiList(level)

    while True:
        c = stream.read(1)
        if c in _WHITESPACE:
            continue
        if c == ",":
            continue
        if c in ["]", ""]:
            break

        if c in _GDB_MI_VALUE_START_CHARS:
            stream.seek(-1)
            val = _parse_val(stream, level)
            arr._append_entry(None, val)
            _skip_trailing_garbage(stream)
            continue

        stream.seek(-1)
        key = _parse_key(stream)
        if key is None or not key.strip():
            _skip_trailing_garbage(stream)
            continue

        val = _parse_val(stream, level)
        arr._append_entry(key.strip(), val)
        _skip_trailing_garbage(stream)

    logger.debug("parsed array:")
    logger.debug("%s", fmt_green(arr))
    return arr
