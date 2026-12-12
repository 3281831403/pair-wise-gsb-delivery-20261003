"""
Tests for the jsonlines library.
"""

import builtins
import codecs
import collections
import io
import json
import sys
import tempfile
import types

import jsonlines
import pytest

SAMPLE_BYTES = b'{"a": 1}\n{"b": 2}\n'
SAMPLE_TEXT = SAMPLE_BYTES.decode("utf-8")


def is_json_decode_error(exc: object) -> bool:
    if type(exc).__module__ == "ujson":
        # The ujson package has its own ujson.JSONDecodeError; because of the
        # line above this function also works if it's not installed.
        import ujson

        return isinstance(exc, ujson.JSONDecodeError)
    else:
        # Otherwise, this should be a stdlib json.JSONDecodeError, which also
        # works for orjson since orjson.JSONDecodeError inherits from it.
        return isinstance(exc, json.JSONDecodeError)


def test_reader() -> None:
    fp = io.BytesIO(SAMPLE_BYTES)
    with jsonlines.Reader(fp) as reader:
        it = iter(reader)
        assert next(it) == {"a": 1}
        assert next(it) == {"b": 2}
        with pytest.raises(StopIteration):
            next(it)
        with pytest.raises(EOFError):
            reader.read()


def test_reading_from_iterable() -> None:
    with jsonlines.Reader(["1", b"{}"]) as reader:
        assert list(reader) == [1, {}]
    assert "wrapping <list at " in repr(reader)


def test_reader_rfc7464_text_sequences() -> None:
    fp = io.BytesIO(b'\x1e"a"\x0a\x1e"b"\x0a')
    with jsonlines.Reader(fp) as reader:
        assert list(reader) == ["a", "b"]


def test_reader_utf8_bom_bytes() -> None:
    """
    UTF-8 BOM is ignored, even if it occurs in the middle of a stream.
    """
    chunks = [
        codecs.BOM_UTF8,
        b"1\n",
        codecs.BOM_UTF8,
        b"2\n",
    ]
    fp = io.BytesIO(b"".join(chunks))
    with jsonlines.Reader(fp) as reader:
        assert list(reader) == [1, 2]


def test_reader_utf8_bom_text() -> None:
    """
    Text version of ``test_reader_utf8_bom_bytes()``.
    """
    chunks = [
        "1\n",
        codecs.BOM_UTF8.decode(),
        "2\n",
    ]
    fp = io.StringIO("".join(chunks))
    with jsonlines.Reader(fp) as reader:
        assert list(reader) == [1, 2]


def test_reader_utf8_bom_bom_bom() -> None:
    """
    Too many UTF-8 BOM BOM BOM chars cause BOOM 💥 BOOM.
    """
    reader = jsonlines.Reader([codecs.BOM_UTF8.decode() * 3 + "1\n"])
    with pytest.raises(jsonlines.InvalidLineError) as excinfo:
        reader.read()

    exc = excinfo.value
    assert "invalid json" in str(exc)
    assert is_json_decode_error(exc.__cause__)


def test_writer_text() -> None:
    fp = io.StringIO()
    with jsonlines.Writer(fp) as writer:
        writer.write({"a": 1})
        writer.write({"b": 2})
    assert fp.getvalue() == SAMPLE_TEXT


def test_writer_binary() -> None:
    fp = io.BytesIO()
    with jsonlines.Writer(fp) as writer:
        writer.write_all(
            [
                {"a": 1},
                {"b": 2},
            ]
        )
    assert fp.getvalue() == SAMPLE_BYTES


def test_closing() -> None:
    reader = jsonlines.Reader([])
    reader.close()
    with pytest.raises(RuntimeError):
        reader.read()
    writer = jsonlines.Writer(io.BytesIO())
    writer.close()
    writer.close()  # no-op
    with pytest.raises(RuntimeError):
        writer.write(123)


def test_invalid_lines() -> None:
    data = "[1, 2"
    with jsonlines.Reader(io.StringIO(data)) as reader:
        with pytest.raises(jsonlines.InvalidLineError) as excinfo:
            reader.read()
        exc = excinfo.value
        assert "invalid json" in str(exc)
        assert exc.line == data
        assert is_json_decode_error(exc.__cause__)


def test_skip_invalid() -> None:
    fp = io.StringIO("12\ninvalid\n34")
    reader = jsonlines.Reader(fp)
    it = reader.iter(skip_invalid=True)
    assert next(it) == 12
    assert next(it) == 34


def test_empty_strings_in_iterable() -> None:
    input = ["123", "", "456"]
    it = iter(jsonlines.Reader(input))
    assert next(it) == 123
    with pytest.raises(jsonlines.InvalidLineError):
        next(it)
    with pytest.raises(StopIteration):
        next(it)
    it = jsonlines.Reader(input).iter(skip_empty=True)
    assert list(it) == [123, 456]


def test_invalid_utf8() -> None:
    with jsonlines.Reader([b"\xff\xff"]) as reader:
        with pytest.raises(jsonlines.InvalidLineError) as excinfo:
            reader.read()
        assert "line is not valid utf-8" in str(excinfo.value)


def test_empty_lines() -> None:
    data_with_empty_line = b"1\n\n2\n"
    with jsonlines.Reader(io.BytesIO(data_with_empty_line)) as reader:
        assert reader.read()
        with pytest.raises(jsonlines.InvalidLineError):
            reader.read()
        assert reader.read() == 2
        with pytest.raises(EOFError):
            reader.read()
    with jsonlines.Reader(io.BytesIO(data_with_empty_line)) as reader:
        assert list(reader.iter(skip_empty=True)) == [1, 2]


def test_typed_reads() -> None:
    with jsonlines.Reader(io.StringIO('12\ntrue\n"foo"\n')) as reader:
        assert reader.read(type=int) == 12

        with pytest.raises(jsonlines.InvalidLineError) as excinfo:
            reader.read(type=int)
        exc = excinfo.value
        assert "does not match requested type" in str(exc)
        assert exc.line == "true"

        with pytest.raises(jsonlines.InvalidLineError) as excinfo:
            reader.read(type=float)
        exc = excinfo.value
        assert "does not match requested type" in str(exc)
        assert exc.line == '"foo"'


def test_typed_read_invalid_type() -> None:
    reader = jsonlines.Reader([])
    with pytest.raises(ValueError) as excinfo:
        reader.read(type="nope")  # type: ignore[call-overload]
    exc = excinfo.value
    assert str(exc) == "invalid type specified"


def test_typed_iteration() -> None:
    fp = io.StringIO("1\n2\n")
    with jsonlines.Reader(fp) as reader:
        actual = list(reader.iter(type=int))
        assert actual == [1, 2]

    fp = io.StringIO("1\n2\n")
    with jsonlines.Reader(fp) as reader:
        it = reader.iter(type=str)
        with pytest.raises(jsonlines.InvalidLineError) as excinfo:
            next(it)
        exc = excinfo.value
        assert "does not match requested type" in str(exc)


def test_writer_flags() -> None:
    fp = io.BytesIO()
    with jsonlines.Writer(fp, compact=True, sort_keys=True) as writer:
        writer.write(
            collections.OrderedDict(
                [
                    ("b", 2),
                    ("a", 1),
                ]
            )
        )
    assert fp.getvalue() == b'{"a":1,"b":2}\n'


def test_custom_dumps() -> None:
    fp = io.BytesIO()
    writer = jsonlines.Writer(fp, dumps=lambda obj: "oh hai")
    with writer:
        nbytes = writer.write({})
        assert nbytes == len(b"oh hai\n")

    assert fp.getvalue() == b"oh hai\n"


def test_custom_dumps_bytes() -> None:
    """
    A custom dump function that returns bytes (e.g. ‘orjson’) should work.
    """

    fp = io.BytesIO()
    writer = jsonlines.Writer(fp, dumps=lambda obj: b"some bytes")
    with writer:
        writer.write(123)

    assert fp.getvalue() == b"some bytes\n"


def test_custom_loads() -> None:
    fp = io.BytesIO(b"{}\n")
    with jsonlines.Reader(fp, loads=lambda s: "uh what") as reader:
        assert reader.read() == "uh what"


def test_open_reading() -> None:
    with tempfile.NamedTemporaryFile("wb") as fp:
        fp.write(b"123\n")
        fp.flush()
        with jsonlines.open(fp.name) as reader:
            assert list(reader) == [123]


def test_open_reading_with_utf8_bom() -> None:
    """
    The ``.open()`` helper ignores a UTF-8 BOM.
    """
    with tempfile.NamedTemporaryFile("wb") as fp:
        fp.write(codecs.BOM_UTF8)
        fp.write(b"123\n")
        fp.flush()
        with jsonlines.open(fp.name) as reader:
            assert list(reader) == [123]


def test_open_writing() -> None:
    with tempfile.NamedTemporaryFile("w+b") as fp:
        with jsonlines.open(fp.name, mode="w") as writer:
            writer.write(123)
        assert fp.read() == b"123\n"
    assert fp.name in repr(writer)


def test_open_and_append_writing() -> None:
    with tempfile.NamedTemporaryFile("w+b") as fp:
        with jsonlines.open(fp.name, mode="w") as writer:
            nbytes = writer.write(123)
            assert nbytes == len(str(123)) + 1
        with jsonlines.open(fp.name, mode="a") as writer:
            nbytes = writer.write(456)
            assert nbytes == len(str(456)) + 1
        assert fp.read() == b"123\n456\n"


def test_open_invalid_mode() -> None:
    with pytest.raises(ValueError) as excinfo:
        jsonlines.open("foo", mode="foo")
    assert "mode" in str(excinfo.value)


def test_single_char_stripping() -> None:
    """ "
    Sanity check that a helper constant actually contains single-char strings.
    """
    assert all(len(s) == 1 for s in jsonlines.jsonlines.SKIPPABLE_SINGLE_INITIAL_CHARS)


class FakeDecodeError(ValueError):
    """
    Stand-in for a JSON decoder error raised by a pluggable backend.
    """


def _fake_backend(name: str) -> types.ModuleType:
    """
    Build a fake ``orjson``/``ujson`` module with an identifiable ``loads``.

    Every decoded value is tagged with the backend name, and invalid input
    raises a distinct exception type, so the backend that handled any given
    line can be reconciled by its output and its error semantics.
    """
    module = types.ModuleType(name)

    def loads(line: object) -> object:
        # jsonlines hands over the raw line, including its trailing newline.
        if isinstance(line, str) and line.strip() == "invalid":
            raise FakeDecodeError(f"decoded by {name}")
        return f"{name}:{line}"

    module.loads = loads  # type: ignore[attr-defined]
    return module


@pytest.fixture
def no_fast_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Hide ``orjson``/``ujson`` for the duration of a test, restoring afterwards.

    The modules are removed from ``sys.modules`` and importing them is made to
    fail, simulating a process in which the fast backends are only provided
    later, e.g. by a dynamically loaded plugin.
    """
    monkeypatch.delitem(sys.modules, "orjson", raising=False)
    monkeypatch.delitem(sys.modules, "ujson", raising=False)
    real_import = builtins.__import__

    def fake_import(name: str, *args: object, **kwargs: object) -> types.ModuleType:
        # Mirror the real import machinery: a module already present in
        # sys.modules (e.g. one provided dynamically by a "plugin") is returned
        # without going through the finder machinery.
        if name in sys.modules:
            return sys.modules[name]
        if name in {"orjson", "ujson"}:
            raise ImportError(f"No module named {name!r}")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", fake_import)


def test_default_backend_is_stdlib_when_nothing_else_installed(
    no_fast_backends: None,
) -> None:
    reader = jsonlines.Reader(io.StringIO())
    assert reader._loads is json.loads


def test_backend_selected_at_construction_time_not_import_time(
    no_fast_backends: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    A backend provided after this module was imported is picked up by a new
    instance, instead of the choice being frozen at import time.
    """
    early_reader = jsonlines.Reader(io.StringIO())
    assert early_reader._loads is json.loads

    monkeypatch.setitem(sys.modules, "orjson", _fake_backend("orjson"))

    fresh_reader = jsonlines.Reader(io.StringIO())
    assert fresh_reader._loads is sys.modules["orjson"].loads


def test_backend_preference_order(
    no_fast_backends: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "ujson", _fake_backend("ujson"))
    assert jsonlines.Reader(io.StringIO())._loads is sys.modules["ujson"].loads

    monkeypatch.setitem(sys.modules, "orjson", _fake_backend("orjson"))
    assert jsonlines.Reader(io.StringIO())._loads is sys.modules["orjson"].loads


def test_backend_stays_fixed_for_instance_lifetime(
    no_fast_backends: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    A running instance keeps one backend from its first line until it closes,
    even if a plugin changes the available backends halfway through.
    """
    lines = ["1", "2", "invalid", "3"]
    reader = jsonlines.Reader(io.StringIO("\n".join(lines)))
    assert reader._loads is json.loads

    # Plugin becomes available while the instance is actively reading.
    monkeypatch.setitem(sys.modules, "orjson", _fake_backend("orjson"))

    # The already-running reader must not switch semantics mid-stream.
    assert reader.read() == 1
    assert reader.read() == 2
    with pytest.raises(jsonlines.InvalidLineError) as excinfo:
        reader.read()
    # Stdlib semantics: the underlying cause is a json.JSONDecodeError.
    assert isinstance(excinfo.value.__cause__, json.JSONDecodeError)
    assert excinfo.value.lineno == 3
    assert reader.read() == 3
    assert reader._loads is json.loads


def test_independent_instances_in_one_process_select_independently(
    no_fast_backends: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Separate, simultaneously open instances each resolve their own backend.
    """
    old = jsonlines.Reader(io.StringIO('"old"\n'))

    fake_orjson = _fake_backend("orjson")
    monkeypatch.setitem(sys.modules, "orjson", fake_orjson)
    new = jsonlines.Reader(io.StringIO('"new"\n'))

    assert old._loads is json.loads
    assert new._loads is fake_orjson.loads
    assert old.read() == "old"
    assert new.read() == 'orjson:"new"\n'


def test_every_line_is_reconciled_to_one_backend(
    no_fast_backends: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Decoded values and errors all originate from the instance's single backend.
    """
    fake_orjson = _fake_backend("orjson")
    monkeypatch.setitem(sys.modules, "orjson", fake_orjson)
    reader = jsonlines.Reader(io.StringIO('"a"\ninvalid\n"b"\n'))

    assert reader.read() == 'orjson:"a"\n'
    with pytest.raises(jsonlines.InvalidLineError) as excinfo:
        reader.read()
    assert isinstance(excinfo.value.__cause__, FakeDecodeError)
    assert excinfo.value.lineno == 2
    assert reader.read() == 'orjson:"b"\n'
    assert reader._loads is fake_orjson.loads


def test_backend_probed_only_once_per_instance(
    no_fast_backends: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Reading a million lines must not repeatedly probe for an installed backend:
    the imports happen once during construction and never in the read loop.
    """
    fake_orjson = _fake_backend("orjson")
    import_attempts = []
    real_import = builtins.__import__

    def counting_import(name: str, *args: object, **kwargs: object) -> types.ModuleType:
        if name in {"orjson", "ujson"}:
            import_attempts.append(name)
        if name == "orjson":
            return fake_orjson
        if name == "ujson":
            raise ImportError("not installed")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", counting_import)

    reader = jsonlines.Reader(io.StringIO("1\n" * 1_000_000))
    probes_before_reading = list(import_attempts)
    assert probes_before_reading == ["orjson"]

    count = 0
    for value in reader:
        assert value == "orjson:1\n"
        count += 1
    assert count == 1_000_000
    # No additional probing happened while consuming the stream.
    assert import_attempts == probes_before_reading
    assert reader._loads is fake_orjson.loads


def test_reading_does_not_buffer_the_whole_stream(
    no_fast_backends: None,
) -> None:
    """
    Backend selection and iteration stay streaming: only the active line is
    held, so memory does not grow with the number of lines consumed.
    """

    class CountingIterable:
        def __init__(self) -> None:
            self.produced = 0
            self.outstanding = 0
            self.remaining = 1_000_000

        def __iter__(self) -> "CountingIterable":
            return self

        def __next__(self) -> str:
            if self.remaining == 0:
                raise StopIteration
            self.remaining -= 1
            self.produced += 1
            self.outstanding += 1
            return f"{self.produced}\n"

    source = CountingIterable()
    reader = jsonlines.Reader(source)
    last = 0
    for value in reader:
        last = value
        # The reader consumes each line before pulling the next one, so at
        # most a single line is outstanding at any moment.
        source.outstanding -= 1
        assert source.outstanding == 0
    assert last == 1_000_000
    assert source.produced == 1_000_000


def test_explicit_loads_overrides_backend_selection(
    no_fast_backends: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "orjson", _fake_backend("orjson"))
    reader = jsonlines.Reader(io.StringIO("1\n"), loads=lambda line: "custom")
    assert reader.read() == "custom"
