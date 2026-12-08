from typing import Any

from pygdbmi.gdbmiparser import GdbMiDict, GdbMiList, parse_response
from pygdbmi.IoManager import IoManager


MULTI_LOCATION = (
    '^done,bkpt={number="1",type="breakpoint",disp="keep",enabled="y",'
    'addr="<MULTIPLE>",times="0",original-location="foo"},'
    '{number="1.1",enabled="y",addr="0x0000000140001315",func="foo(int)",'
    'file="probe/two_threads.cpp",line="4",thread-groups=["i1"]},'
    '{number="1.2",enabled="y",addr="0x0000000140001326",func="foo(double)",'
    'file="probe/two_threads.cpp",line="5",thread-groups=["i1"]}'
)

BREAKPOINT_TABLE = (
    '^done,BreakpointTable={nr_rows="1",nr_cols="6",'
    'hdr=[{width="7",alignment="-1",col_name="number",colhdr="Num"}],'
    'body=[bkpt={number="1",type="breakpoint",addr="<MULTIPLE>"},'
    '{number="1.1",enabled="y",addr="0x11"},'
    '{number="1.2",enabled="y",addr="0x22"}]}'
)

STACK_WITH_NESTED_ARGS = (
    '^done,stack=['
    'frame={level="0",addr="0x11",func="foo",file="probe/two_threads.cpp",'
    'line="4",args=[{name="x",value="1"}]},'
    'frame={level="1",addr="0x22",func="hit_int",file="probe/two_threads.cpp",'
    'line="8"}]'
)


def _make_iomanager() -> IoManager:
    manager = object.__new__(IoManager)
    manager._incomplete_output = {"stdout": None, "stderr": None}
    return manager


def _payload(response: str) -> Any:
    return parse_response(response)["payload"]


def test_multiple_locations_keep_order_and_legacy_mapping() -> None:
    payload = _payload(MULTI_LOCATION)
    assert isinstance(payload, GdbMiDict)

    assert payload["bkpt"]["number"] == "1"
    assert payload["bkpt"]["addr"] == "<MULTIPLE>"

    assert payload.entry_keys == ["bkpt", "bkpt", "bkpt"]
    assert payload.raw_entries[0][0] == "bkpt"
    assert [key for key, _ in payload.raw_entries[1:]] == [None, None]
    assert [value["number"] for value in payload.getall("bkpt")] == [
        "1",
        "1.1",
        "1.2",
    ]
    assert payload.duplicates["bkpt"][1]["number"] == "1.1"
    assert payload.duplicates["bkpt"][2]["func"] == "foo(double)"


def test_breakpoint_table_body_retains_repeated_names() -> None:
    payload = _payload(BREAKPOINT_TABLE)
    table = payload["BreakpointTable"]
    body = table["body"]
    assert isinstance(body, GdbMiList)
    assert body.entry_keys == ["bkpt", "bkpt", "bkpt"]
    assert [item["number"] for item in body] == ["1", "1.1", "1.2"]
    assert [item["number"] for item in body.getall("bkpt")] == [
        "1",
        "1.1",
        "1.2",
    ]


def test_stack_frames_retain_repeated_names_and_nested_levels() -> None:
    payload = _payload(STACK_WITH_NESTED_ARGS)
    stack = payload["stack"]
    assert isinstance(stack, GdbMiList)
    assert stack.entry_keys == ["frame", "frame"]
    assert [frame["level"] for frame in stack.getall("frame")] == ["0", "1"]

    top_frame = stack[0]
    args = top_frame["args"]
    assert isinstance(args, GdbMiList)
    assert args.entries == [(None, {"name": "x", "value": "1"})]

    assert args[0].level == 4
    assert stack.level == 1
    assert payload.level == 0


def test_empty_value_is_present_but_absent_key_is_not() -> None:
    payload = _payload('^done,empty=,quoted="",after="x"')
    assert payload["empty"] == ""
    assert payload["quoted"] == ""
    assert ("empty", "") in payload.entries
    assert ("quoted", "") in payload.entries
    assert payload.occurrences["empty"] == [""]

    absent = _payload('^done,after="x"')
    assert "empty" not in absent
    assert absent.entries == [("after", "x")]


def test_empty_array_is_present_but_absent_array_is_not() -> None:
    present = _payload('^done,stack=[frame={level="0",args=[]}]')
    frame = present["stack"][0]
    assert frame["args"] == []
    assert ("args", []) in frame.entries

    absent = _payload('^done,stack=[frame={level="0"}]')
    frame = absent["stack"][0]
    assert "args" not in frame
    assert frame.entries == [("level", "0")]


def test_repeated_keys_keep_interleaved_order_and_array_values() -> None:
    payload = _payload('^done,a="1",b="x",a="2"')
    assert payload.entries == [("a", "1"), ("b", "x"), ("a", "2")]
    assert payload["a"] == ["1", "2"]
    assert payload["b"] == "x"

    arrays = _payload('^done,thread-groups=["i1"],thread-groups=["i2"]')
    assert arrays["thread-groups"] == [["i1"], ["i2"]]
    assert arrays.duplicates["thread-groups"] == [["i1"], ["i2"]]


def test_whole_and_chunked_reads_preserve_order_and_tail() -> None:
    complete = (
        MULTI_LOCATION.encode()
        + b"\n"
        + STACK_WITH_NESTED_ARGS.encode()
        + b"\n"
    )
    tail = b'=breakpoint-modified,bkpt={number="1",addr="0x11"},{number="1.1"'

    whole_reader = _make_iomanager()
    whole_responses = whole_reader._get_responses_list(complete + tail, "stdout")

    chunked_reader = _make_iomanager()
    chunked_responses = []
    raw = complete + tail
    for offset in range(0, len(raw), 7):
        chunked_responses += chunked_reader._get_responses_list(
            raw[offset : offset + 7], "stdout"
        )

    assert whole_responses == chunked_responses
    assert whole_reader.get_incomplete_output("stdout") == tail
    assert chunked_reader.get_incomplete_output("stdout") == tail
    assert whole_responses[0]["payload"].entry_keys == ["bkpt", "bkpt", "bkpt"]
    assert whole_responses[1]["payload"]["stack"].entry_keys == ["frame", "frame"]


def test_many_repeated_entries_keep_every_occurrence() -> None:
    n_entries = 5000
    response = "^done," + ",".join(
        'item="%d"' % index for index in range(n_entries)
    )
    payload = _payload(response)
    assert isinstance(payload, GdbMiDict)
    assert len(payload.entries) == n_entries
    assert len(payload.getall("item")) == n_entries
    assert payload.entries[0] == ("item", "0")
    assert payload.entries[-1] == ("item", str(n_entries - 1))
