import json
import struct
from types import SimpleNamespace

import pytest

from pygdbmi.floating_point import (
    ATTRIBUTION_AMBIGUOUS,
    ATTRIBUTION_CONTROL_MISSING,
    ATTRIBUTION_UNIQUE,
    ControlSpec,
    FloatingPointDiagnostics,
    MemoryTarget,
    classify_conversion_instruction,
    decode_control,
)
from pygdbmi.gdbcontroller import GdbController


OUTPUT_ADDRESS = 0x100045
SOURCE_ADDRESS = 0x10003B
SOURCE_BYTES = struct.pack("<d", 3.5)


def mi_result(payload, message="done"):
    return {
        "type": "result",
        "message": message,
        "payload": payload,
        "token": None,
        "stream": "stdout",
    }


def mi_error(message):
    return {
        "type": "result",
        "message": "error",
        "payload": {"msg": message},
        "token": None,
        "stream": "stdout",
    }


def stopped_event(address="0x0000000000100023", breakpoint_number="1"):
    return {
        "type": "notify",
        "message": "stopped",
        "payload": {
            "reason": "breakpoint-hit",
            "disp": "keep",
            "bkptno": breakpoint_number,
            "frame": {
                "addr": address,
                "func": "??",
                "args": [],
                "arch": "i386:x86-64",
            },
            "thread-id": "1",
            "stopped-threads": "all",
        },
        "token": None,
        "stream": "stdout",
    }


class ScriptedController:
    def __init__(
        self,
        *,
        memory=None,
        expression_values=None,
        symbolic_values=None,
        register_values=None,
        register_names=None,
        missing_registers=(),
    ):
        self.calls = []
        self.gdb_process = SimpleNamespace(pid=4321)
        self.command = ["gdb", "-nx", "--quiet", "--interpreter=mi3"]
        self.memory = memory or {}
        self.memory_calls = {}
        self.expression_values = expression_values or {}
        self.expression_calls = {}
        self.symbolic_values = symbolic_values or {}
        self.register_values = register_values or {}
        self.register_names = register_names or ["fctrl", "mxcsr"]
        self.register_calls = {}
        self.missing_registers = set(missing_registers)

    def write(self, command, timeout_sec=1):
        self.calls.append(command)

        if command.startswith("-data-read-memory-bytes"):
            parts = command.split()
            address = int(parts[1], 16)
            size = int(parts[2])
            sequence = self.memory[address]
            call_index = self.memory_calls.get(address, 0)
            self.memory_calls[address] = call_index + 1
            data = sequence[min(call_index, len(sequence) - 1)]
            return [
                mi_result(
                    {
                        "memory": [
                            {
                                "begin": f"0x{address:x}",
                                "offset": "0x0",
                                "end": f"0x{address + size:x}",
                                "contents": data.hex(),
                            }
                        ]
                    }
                )
            ]

        if command == "-data-list-register-names":
            return [mi_result({"register-names": self.register_names})]

        if command.startswith("-data-list-register-values"):
            parts = command.split()
            register_index = int(parts[2])
            register_name = self.register_names[register_index]
            if register_name in self.missing_registers:
                return [mi_error(f"No such register: {register_name}")]
            sequence = self.register_values[register_name]
            call_index = self.register_calls.get(register_name, 0)
            self.register_calls[register_name] = call_index + 1
            value = sequence[min(call_index, len(sequence) - 1)]
            return [
                mi_result(
                    {
                        "register-values": [
                            {"number": str(register_index), "value": f"0x{value:x}"}
                        ]
                    }
                )
            ]

        if command.startswith("-data-evaluate-expression"):
            expression = command[len("-data-evaluate-expression ") :]
            normalized = expression.replace("(unsigned)", "").replace("$", "").strip()
            if normalized in self.missing_registers:
                return [mi_error(f"No such register: ${normalized}")]
            if expression in self.symbolic_values:
                return [mi_result({"value": self.symbolic_values[expression]})]
            sequence = self.expression_values[expression]
            call_index = self.expression_calls.get(expression, 0)
            self.expression_calls[expression] = call_index + 1
            value = sequence[min(call_index, len(sequence) - 1)]
            return [mi_result({"value": str(value)})]

        raise AssertionError(f"Unexpected MI command: {command}")


def make_diagnostics(controller, **kwargs):
    defaults = {
        "case_id": "rounding-provenance",
        "session_id": "test-session",
        "output_targets": [
            MemoryTarget(
                "rounded_value", OUTPUT_ADDRESS, 4, signed=True, unit="x87"
            )
        ],
        "input_targets": [
            MemoryTarget(
                "source_value",
                SOURCE_ADDRESS,
                8,
                encoding="ieee754-double",
            )
        ],
        "control_specs": [ControlSpec.x87()],
    }
    defaults.update(kwargs)
    return FloatingPointDiagnostics(controller, **defaults)


def test_decode_x87_and_sse_rounding_modes():
    first = decode_control("x87", 895)
    second = decode_control("x87", 1919)
    mxcsr = decode_control("sse", 8064)

    assert first.rounding_direction == "nearest"
    assert first.is_architectural_default is True
    assert second.rounding_direction == "down"
    assert second.rounding_code == 1
    assert second.is_architectural_default is False
    assert mxcsr.rounding_direction == "nearest"
    assert mxcsr.masks["IM"] is True
    assert mxcsr.flags["PE"] is False

    assert decode_control("x87", 0x0B7F).rounding_direction == "up"
    assert decode_control("x87", 0x0F7F).rounding_direction == "zero"
    assert decode_control("sse", 0x3F80).rounding_direction == "down"


def test_classify_conversion_instructions():
    assert classify_conversion_instruction("10001d:\tfistpl\t0x100045") == ["x87"]
    assert classify_conversion_instruction("cvtsd2si\t%xmm0,%eax") == ["sse"]
    assert classify_conversion_instruction("100023:\tfldcw\t0x100043") == []


def test_two_stops_keep_fresh_values_and_provenance():
    controller = ScriptedController(
        memory={
            OUTPUT_ADDRESS: [
                bytes.fromhex("04000000"),
                bytes.fromhex("03000000"),
            ],
            SOURCE_ADDRESS: [SOURCE_BYTES],
        },
        expression_values={"$fctrl": [895, 1919]},
    )
    diagnostics = make_diagnostics(controller)

    first = diagnostics.capture_stop(
        stopped_event("0x0000000000100023", "1"), stop_index=1
    )
    second = diagnostics.capture_stop(
        stopped_event("0x0000000000100023", "1"), stop_index=2
    )
    report = diagnostics.report()

    assert report.probe_samples() == [
        {"rounded": 4, "control": 895},
        {"rounded": 3, "control": 1919},
    ]
    assert first.observation_id != second.observation_id
    assert first.stop.address == 0x100023
    assert second.stop.address == 0x100023
    assert first.outputs[0].bytes_hex == "04000000"
    assert second.outputs[0].bytes_hex == "03000000"
    assert first.outputs[0].signed_value == 4
    assert second.outputs[0].signed_value == 3
    assert first.controls[0].value == 895
    assert second.controls[0].value == 1919
    assert first.attribution.status == ATTRIBUTION_UNIQUE
    assert second.attribution.status == ATTRIBUTION_UNIQUE
    assert first.attribution.check.matches is True
    assert second.attribution.check.matches is True
    assert first.attribution.control.rounding_direction == "nearest"
    assert second.attribution.control.rounding_direction == "down"

    control_reads = [call for call in controller.calls if "$fctrl" in call]
    memory_reads = [call for call in controller.calls if "data-read-memory" in call]
    assert len(control_reads) == 2
    output_reads = [
        call for call in memory_reads
        if int(call.split()[1], 16) == OUTPUT_ADDRESS
    ]
    assert len(output_reads) == 2

    serialized = json.loads(report.to_json())
    assert serialized["observations"][0]["attribution"]["control"]["value"] == 895
    assert serialized["observations"][1]["attribution"]["control"]["value"] == 1919
    assert len(report.to_jsonl().splitlines()) == 2

    first_dict = report.observations[0].to_dict()
    assert first_dict["observation_id"] == first.observation_id
    assert first_dict["stop"]["breakpoint_number"] == "1"


def test_missing_control_preserves_actual_output():
    controller = ScriptedController(
        memory={OUTPUT_ADDRESS: [bytes.fromhex("04000000")]},
        missing_registers={"fctrl"},
        register_names=["fctrl"],
    )
    diagnostics = make_diagnostics(controller)
    observation = diagnostics.capture_stop(stopped_event())

    assert observation.outputs[0].status == "ok"
    assert observation.outputs[0].signed_value == 4
    assert observation.controls[0].status == "missing"
    assert observation.controls[0].control is None
    assert observation.attribution.status == ATTRIBUTION_CONTROL_MISSING
    assert any(
        "output bytes remain proven" in item
        for item in observation.attribution.limitations
    )

    report = diagnostics.report().to_dict()
    assert report["observations"][0]["outputs"][0]["signed_value"] == 4
    assert report["observations"][0]["controls"][0]["status"] == "missing"


def test_both_units_available_without_mapping_is_ambiguous():
    controller = ScriptedController(
        memory={OUTPUT_ADDRESS: [bytes.fromhex("03000000")]},
        expression_values={"$fctrl": [1919], "$mxcsr": [8064]},
    )
    diagnostics = FloatingPointDiagnostics(
        controller,
        session_id="ambiguous-session",
        output_targets=[
            MemoryTarget("rounded_value", OUTPUT_ADDRESS, 4, signed=True)
        ],
        control_specs=[ControlSpec.x87(), ControlSpec.sse()],
    )
    observation = diagnostics.capture_stop(stopped_event())

    assert observation.attribution.status == ATTRIBUTION_AMBIGUOUS
    assert observation.attribution.applicable_unit is None
    assert {evidence.spec.unit: evidence.value for evidence in observation.controls} == {
        "x87": 1919,
        "sse": 8064,
    }
    assert observation.outputs[0].signed_value == 3
    assert any("cannot be uniquely selected" in item for item in observation.attribution.limitations)


def test_output_only_diagnostic_without_control_reads():
    controller = ScriptedController(
        memory={OUTPUT_ADDRESS: [bytes.fromhex("04000000")]},
    )
    diagnostics = FloatingPointDiagnostics(
        controller,
        session_id="output-only",
        output_targets=[
            MemoryTarget("rounded_value", OUTPUT_ADDRESS, 4, signed=True)
        ],
        control_specs=[],
    )

    observation = diagnostics.capture_stop(stopped_event())

    assert observation.controls == []
    assert observation.outputs[0].status == "ok"
    assert observation.outputs[0].signed_value == 4
    assert observation.attribution.status == ATTRIBUTION_CONTROL_MISSING
    assert diagnostics.report().probe_samples() == [
        {"rounded": 4, "control": None}
    ]


def test_symbolic_mxcsr_falls_back_to_register_values():
    controller = ScriptedController(
        memory={
            OUTPUT_ADDRESS: [bytes.fromhex("04000000")],
            SOURCE_ADDRESS: [SOURCE_BYTES],
        },
        symbolic_values={"$mxcsr": "[ IM DM ZM OM UM PM ]"},
        register_values={"mxcsr": [8064]},
        register_names=["fctrl", "mxcsr"],
    )
    diagnostics = FloatingPointDiagnostics(
        controller,
        session_id="mxcsr-fallback",
        output_targets=[
            MemoryTarget(
                "rounded_value", OUTPUT_ADDRESS, 4, signed=True, unit="sse"
            )
        ],
        input_targets=[
            MemoryTarget("source_value", SOURCE_ADDRESS, 8, encoding="ieee754-double")
        ],
        control_specs=[ControlSpec.sse()],
    )
    observation = diagnostics.capture_stop(stopped_event())
    control_evidence = observation.controls[0]

    assert control_evidence.status == "ok"
    assert control_evidence.method == "register-value"
    assert control_evidence.value == 8064
    assert control_evidence.control.rounding_direction == "nearest"
    assert observation.attribution.applicable_unit == "sse"
    assert observation.attribution.check.matches is True


def test_explicit_sse_mapping_keeps_different_x87_state_as_alternative():
    controller = ScriptedController(
        memory={
            OUTPUT_ADDRESS: [bytes.fromhex("04000000")],
            SOURCE_ADDRESS: [SOURCE_BYTES],
        },
        expression_values={
            "$fctrl": [1919],
            "(unsigned)$mxcsr": [8064],
        },
    )
    diagnostics = FloatingPointDiagnostics(
        controller,
        session_id="unit-mapping",
        output_targets=[
            MemoryTarget("rounded_value", OUTPUT_ADDRESS, 4, signed=True, unit="sse")
        ],
        input_targets=[
            MemoryTarget("source_value", SOURCE_ADDRESS, 8, encoding="ieee754-double")
        ],
        control_specs=[
            ControlSpec.x87(),
            ControlSpec.sse(expression="(unsigned)$mxcsr"),
        ],
    )
    observation = diagnostics.capture_stop(stopped_event())

    assert observation.attribution.status == ATTRIBUTION_UNIQUE
    assert observation.attribution.applicable_unit == "sse"
    assert observation.attribution.control.value == 8064
    assert observation.controls[0].control.value == 1919
    assert observation.attribution.check.matches is True


def test_report_jsonl_contains_each_stop():
    controller = ScriptedController(
        memory={OUTPUT_ADDRESS: [bytes.fromhex("04000000")]},
        expression_values={"$fctrl": [895]},
    )
    diagnostics = make_diagnostics(controller, input_targets=[])
    diagnostics.capture_stop(stopped_event())
    lines = diagnostics.report().to_jsonl().splitlines()

    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["observation_id"] == "test-session:stop-0001"


def test_controller_stop_and_memory_helpers():
    controller = GdbController.__new__(GdbController)
    stopped = stopped_event()

    def continue_write(command, timeout_sec=1, **kwargs):
        assert command == "-exec-continue"
        return [mi_result(None, message="running")]

    poll_count = 0

    def get_response(timeout_sec=1, raise_error_on_timeout=True):
        nonlocal poll_count
        poll_count += 1
        return [stopped] if poll_count == 1 else []

    controller.write = continue_write
    controller.get_gdb_response = get_response
    event = controller.wait_for_stop(timeout_sec=1, poll_timeout_sec=0.01)
    assert event["message"] == "stopped"
    assert event["payload"]["frame"]["addr"] == "0x0000000000100023"

    def memory_write(command, timeout_sec=1, **kwargs):
        assert command == "-data-read-memory-bytes 0x100045 4"
        return [mi_result({"memory": [{"contents": "04000000"}]})]

    controller.write = memory_write
    assert controller.read_memory_bytes(OUTPUT_ADDRESS, 4) == b"\x04\x00\x00\x00"


def test_controller_memory_helper_rejects_short_read():
    controller = GdbController.__new__(GdbController)
    controller.write = lambda command, timeout_sec=1: [
        mi_result({"memory": [{"contents": "0400"}]})
    ]
    with pytest.raises(RuntimeError, match="Requested 4 bytes"):
        controller.read_memory_bytes(OUTPUT_ADDRESS, 4)
