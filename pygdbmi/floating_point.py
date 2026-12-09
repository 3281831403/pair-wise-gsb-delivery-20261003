"""Per-stop floating-point control provenance for ``GdbController``.

The diagnostic flow is opt-in and read-only.  Callers select the small set of
output/input memory cells and the x87/SSE control registers that matter for
the current observation range.  Every reading is captured at one already
stopped MI session and carries the stop event, command, raw value, decoded
control state, and attribution status.

The module never reuses a control reading from an earlier stop.  Register
name metadata may be cached, but register values are read again for every
observation.
"""

import json
import math
import re
import struct
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from pygdbmi.constants import DEFAULT_GDB_TIMEOUT_SEC


SCHEMA_VERSION = "pygdbmi.rounding-report/v1"
OBSERVATION_SCHEMA = "pygdbmi.rounding-observation/v1"

X87_UNIT = "x87"
SSE_UNIT = "sse"
FP_UNITS = (X87_UNIT, SSE_UNIT)

STATUS_OK = "ok"
STATUS_PARTIAL = "partial"
STATUS_MISSING = "missing"
STATUS_ERROR = "error"

ATTRIBUTION_UNIQUE = "unique"
ATTRIBUTION_AMBIGUOUS = "ambiguous_units"
ATTRIBUTION_CONTROL_MISSING = "control_unavailable"
ATTRIBUTION_OUTPUT_MISSING = "output_unavailable"
ATTRIBUTION_PARTIAL = "partial"
ATTRIBUTION_EMPTY = "no_evidence"

X87_DEFAULT_CONTROL_WORD = 0x037F
SSE_DEFAULT_MXCSR = 0x1F80

ROUNDING_MODES: Dict[int, Dict[str, str]] = {
    0: {"name": "round-to-nearest-even", "direction": "nearest"},
    1: {"name": "round-down", "direction": "down"},
    2: {"name": "round-up", "direction": "up"},
    3: {"name": "round-toward-zero", "direction": "zero"},
}

X87_PRECISION_MODES: Dict[int, str] = {
    0: "single-24-bit",
    1: "reserved",
    2: "double-53-bit",
    3: "extended-64-bit",
}

X87_MASK_BITS = (
    ("IM", "invalid_operation_mask", 0),
    ("DM", "denormal_operand_mask", 1),
    ("ZM", "divide_by_zero_mask", 2),
    ("OM", "overflow_mask", 3),
    ("UM", "underflow_mask", 4),
    ("PM", "precision_mask", 5),
)

SSE_MASK_ORDER = ("IM", "DM", "ZM", "OM", "UM", "PM")
SSE_FLAG_ORDER = ("IE", "DE", "ZE", "OE", "UE", "PE")

_INTEGER_TEXT_RE = re.compile(r"^[+-]?\d+$")
_MISSING_REGISTER_RE = re.compile(
    r"unknown register|could not find register|no such register|"
    r"no register|register .* (?:not|unknown)|invalid register",
    re.IGNORECASE,
)
_X87_CONVERSION_RE = re.compile(r"\bfist(?:tp|p)?[a-z]*\b", re.IGNORECASE)
_SSE_CONVERSION_RE = re.compile(
    r"\bv?(?:cvtt?sd2si|cvtt?ss2si|cvtt?sd2si)\b", re.IGNORECASE
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def coerce_address(address: Union[int, str]) -> int:
    """Coerce an integer or ``0x...``/decimal address text to an int."""
    if isinstance(address, bool):
        raise TypeError("address must be an integer or address string")
    if isinstance(address, int):
        return address
    text = str(address).strip()
    if not text:
        raise ValueError("address must not be empty")
    if text.lower().startswith("0x"):
        return int(text, 16)
    if _INTEGER_TEXT_RE.match(text):
        return int(text, 10)
    return int(text, 16)


def parse_integer_text(value: Any) -> Optional[int]:
    """Parse GDB's decimal/hex register or expression value."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        if text.lower().startswith("0x"):
            return int(text, 16)
        return int(text, 10)
    except ValueError:
        try:
            return int(text, 16)
        except ValueError:
            return None


def round_to_integer(value: float, direction: str) -> Optional[int]:
    """Round a finite Python float using an x87/SSE rounding direction."""
    if not math.isfinite(value):
        return None
    if direction == "down":
        return math.floor(value)
    if direction == "up":
        return math.ceil(value)
    if direction == "zero":
        return int(value)

    floor_value = math.floor(value)
    fraction = value - floor_value
    if fraction < 0.5:
        return floor_value
    if fraction > 0.5:
        return floor_value + 1
    return floor_value if floor_value % 2 == 0 else floor_value + 1


def classify_conversion_instruction(disassembly: str) -> List[str]:
    """Return FP units implicated by conversion mnemonics in disassembly."""
    units: List[str] = []
    if _X87_CONVERSION_RE.search(disassembly or ""):
        units.append(X87_UNIT)
    if _SSE_CONVERSION_RE.search(disassembly or ""):
        units.append(SSE_UNIT)
    return units


@dataclass(frozen=True)
class FloatingPointControl:
    """Decoded value of one x87 control word or SSE MXCSR register."""

    unit: str
    register: str
    value: int
    rounding_code: int
    rounding_mode: str
    rounding_direction: str
    precision_code: Optional[int] = None
    precision: Optional[str] = None
    masks: Dict[str, bool] = field(default_factory=dict)
    flags: Dict[str, bool] = field(default_factory=dict)
    extra: Dict[str, Any] = field(default_factory=dict)
    is_architectural_default: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def decode_control(unit: str, value: int) -> FloatingPointControl:
    """Decode raw FCW/FCTRL or MXCSR bits into named rounding fields."""
    if unit == X87_UNIT:
        raw = value & 0xFFFF
        rounding_code = (raw >> 10) & 0x03
        precision_code = (raw >> 8) & 0x03
        masks = {
            alias: bool(raw & (1 << bit))
            for alias, _name, bit in X87_MASK_BITS
        }
        return FloatingPointControl(
            unit=unit,
            register="fctrl",
            value=raw,
            rounding_code=rounding_code,
            rounding_mode=ROUNDING_MODES[rounding_code]["name"],
            rounding_direction=ROUNDING_MODES[rounding_code]["direction"],
            precision_code=precision_code,
            precision=X87_PRECISION_MODES[precision_code],
            masks=masks,
            is_architectural_default=raw == X87_DEFAULT_CONTROL_WORD,
        )

    if unit == SSE_UNIT:
        raw = value & 0xFFFF
        rounding_code = (raw >> 13) & 0x03
        masks = {
            alias: bool(raw & (1 << (7 + index)))
            for index, alias in enumerate(SSE_MASK_ORDER)
        }
        flags = {
            alias: bool(raw & (1 << index))
            for index, alias in enumerate(SSE_FLAG_ORDER)
        }
        return FloatingPointControl(
            unit=unit,
            register="mxcsr",
            value=raw,
            rounding_code=rounding_code,
            rounding_mode=ROUNDING_MODES[rounding_code]["name"],
            rounding_direction=ROUNDING_MODES[rounding_code]["direction"],
            masks=masks,
            flags=flags,
            extra={
                "denormals_are_zero": bool(raw & (1 << 6)),
                "flush_to_zero": bool(raw & (1 << 15)),
            },
            is_architectural_default=raw == SSE_DEFAULT_MXCSR,
        )

    raise ValueError(f"Unsupported floating-point unit: {unit!r}")


@dataclass(frozen=True)
class ControlSpec:
    """A caller-selected floating-point control source."""

    unit: str
    register: str
    expression: Optional[str] = None
    strategy: str = "auto"

    def __post_init__(self) -> None:
        if self.unit not in FP_UNITS:
            raise ValueError(f"unit must be one of {FP_UNITS!r}")
        if self.strategy not in ("auto", "expression", "register"):
            raise ValueError("strategy must be 'auto', 'expression', or 'register'")
        if self.expression is None:
            object.__setattr__(self, "expression", f"${self.register}")

    @classmethod
    def x87(cls, register: str = "fctrl", expression: Optional[str] = "$fctrl") -> "ControlSpec":
        return cls(X87_UNIT, register, expression)

    @classmethod
    def sse(cls, register: str = "mxcsr", expression: Optional[str] = "$mxcsr") -> "ControlSpec":
        return cls(SSE_UNIT, register, expression)


@dataclass(frozen=True)
class MemoryTarget:
    """A caller-selected memory cell containing output or input bytes."""

    name: str
    address: Union[int, str]
    size: int
    role: str = "output"
    byte_order: str = "little"
    signed: bool = False
    unit: Optional[str] = None
    encoding: Optional[str] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "address", coerce_address(self.address))
        if self.size <= 0:
            raise ValueError("size must be positive")
        if self.byte_order not in ("little", "big"):
            raise ValueError("byte_order must be 'little' or 'big'")
        if self.unit is not None and self.unit not in FP_UNITS:
            raise ValueError(f"unit must be one of {FP_UNITS!r}")


@dataclass
class StopContext:
    """The MI stopped event that defines one observation's time boundary."""

    observation_id: str
    stop_index: int
    session_id: str
    event: Dict[str, Any]
    reason: Optional[str] = None
    breakpoint_number: Optional[Union[int, str]] = None
    address: Optional[int] = None
    address_text: Optional[str] = None
    function: Optional[str] = None
    arch: Optional[str] = None
    thread_id: Optional[str] = None
    stopped_threads: Optional[str] = None
    source: str = "mi-stopped"
    captured_at: Optional[str] = None

    @classmethod
    def from_event(
        cls,
        event: Dict[str, Any],
        *,
        observation_id: str,
        stop_index: int,
        session_id: str,
        captured_at: Optional[str] = None,
    ) -> "StopContext":
        if not isinstance(event, dict):
            raise TypeError("stop event must be a parsed MI response dictionary")
        payload = event.get("payload") or {}
        frame = payload.get("frame") or {}
        address_text = frame.get("addr")
        return cls(
            observation_id=observation_id,
            stop_index=stop_index,
            session_id=session_id,
            event=event,
            reason=payload.get("reason"),
            breakpoint_number=payload.get("bkptno"),
            address=parse_integer_text(address_text),
            address_text=address_text,
            function=frame.get("func"),
            arch=frame.get("arch"),
            thread_id=str(payload["thread-id"]) if payload.get("thread-id") is not None else None,
            stopped_threads=payload.get("stopped-threads"),
            captured_at=captured_at or utc_now_iso(),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class MemoryEvidence:
    """Raw bytes and decoded integer/floating value for one memory target."""

    target: MemoryTarget
    status: str
    bytes_hex: Optional[str] = None
    unsigned_value: Optional[int] = None
    signed_value: Optional[int] = None
    floating_value: Optional[float] = None
    error: Optional[str] = None
    command: Optional[str] = None
    payload: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RegisterEvidence:
    """One fresh FP control-register read at a stop."""

    spec: ControlSpec
    status: str
    value: Optional[int] = None
    raw_text: Optional[str] = None
    method: Optional[str] = None
    control: Optional[FloatingPointControl] = None
    error: Optional[str] = None
    command: Optional[str] = None
    payload: Optional[Any] = None
    attempts: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RoundingCheck:
    """Optional cross-check of decoded control against input and output."""

    unit: str
    register: str
    control_value: int
    rounding_direction: str
    source_value: Optional[float]
    expected_integer: Optional[int]
    actual_integer: Optional[int]
    matches: Optional[bool]
    detail: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Attribution:
    """How the current stop's output is tied to a current FP control."""

    status: str
    basis: List[str] = field(default_factory=list)
    limitations: List[str] = field(default_factory=list)
    applicable_unit: Optional[str] = None
    applicable_register: Optional[str] = None
    control: Optional[FloatingPointControl] = None
    check: Optional[RoundingCheck] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RoundingObservation:
    """All evidence belonging to exactly one stop."""

    schema: str
    observation_id: str
    stop_index: int
    session_id: str
    gdb_pid: Optional[int]
    stop: StopContext
    outputs: List[MemoryEvidence]
    inputs: List[MemoryEvidence]
    controls: List[RegisterEvidence]
    attribution: Attribution
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_json(self, indent: Optional[int] = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)


@dataclass
class RoundingProvenanceReport:
    """Ordered, repeatedly reviewable observations from one debug session."""

    schema: str
    session_id: str
    created_at: str
    observations: List[RoundingObservation]
    case_id: Optional[str] = None
    gdb_pid: Optional[int] = None
    controller_command: Optional[List[str]] = None
    defaults: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_json(self, indent: Optional[int] = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    def to_jsonl(self) -> str:
        return "\n".join(
            json.dumps(observation.to_dict(), ensure_ascii=False)
            for observation in self.observations
        )

    def write_jsonl(self, path: Union[str, Path]) -> None:
        Path(path).write_text(self.to_jsonl() + "\n", encoding="utf-8")

    def legacy_samples(self, output_name: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return the compact ``rounded``/``control`` sequence used by probes."""
        samples: List[Dict[str, Any]] = []
        for observation in self.observations:
            output = _select_output(observation.outputs, output_name)
            control = observation.attribution.control
            if control is None:
                readable = [
                    evidence.control
                    for evidence in observation.controls
                    if evidence.status == STATUS_OK and evidence.control is not None
                ]
                control = readable[0] if len(readable) == 1 else None
            rounded = None
            if output is not None:
                rounded = (
                    output.signed_value
                    if output.signed_value is not None
                    else output.unsigned_value
                )
            samples.append(
                {
                    "observation_id": observation.observation_id,
                    "stop_index": observation.stop_index,
                    "rounded": rounded,
                    "control": control.value if control is not None else None,
                    "control_unit": control.unit if control is not None else None,
                    "attribution_status": observation.attribution.status,
                }
            )
        return samples

    def probe_samples(self) -> List[Dict[str, int]]:
        """Return exactly ``[{"rounded": int, "control": int}, ...]``."""
        return [
            {"rounded": sample["rounded"], "control": sample["control"]}
            for sample in self.legacy_samples()
        ]


def _select_output(
    outputs: Sequence[MemoryEvidence], output_name: Optional[str]
) -> Optional[MemoryEvidence]:
    if not outputs:
        return None
    if output_name is not None:
        for output in outputs:
            if output.target.name == output_name:
                return output
    for output in outputs:
        if output.target.role == "output":
            return output
    return outputs[0]


def _find_mi_result(
    responses: Optional[Sequence[Dict[str, Any]]], message: str = "done"
) -> Optional[Dict[str, Any]]:
    for response in responses or []:
        if response.get("type") == "result" and response.get("message") == message:
            return response
    return None


def _find_mi_error(
    responses: Optional[Sequence[Dict[str, Any]]],
) -> Optional[Dict[str, Any]]:
    for response in responses or []:
        if response.get("message") == "error" or response.get("type") == "error":
            return response
    return None


def _mi_error_message(response: Optional[Dict[str, Any]]) -> Optional[str]:
    if response is None:
        return None
    payload = response.get("payload")
    if isinstance(payload, dict) and payload.get("msg"):
        return str(payload["msg"])
    if payload:
        return str(payload)
    return str(response.get("message") or "MI error")


def check_rounding(
    control: FloatingPointControl,
    source_value: Optional[float],
    actual_integer: Optional[int],
) -> RoundingCheck:
    expected = (
        round_to_integer(source_value, control.rounding_direction)
        if source_value is not None
        else None
    )
    matches: Optional[bool] = None
    detail = "Input or output value was not decoded; control evidence is retained."
    if source_value is not None and actual_integer is not None and expected is not None:
        matches = expected == actual_integer
        detail = (
            f"Decoded {control.rounding_mode} would round {source_value!r} "
            f"to {expected}; observed integer is {actual_integer}."
        )
        if not -(2 ** 31) <= expected < 2 ** 31:
            detail += " Expected value is outside signed 32-bit conversion range."
    return RoundingCheck(
        unit=control.unit,
        register=control.register,
        control_value=control.value,
        rounding_direction=control.rounding_direction,
        source_value=source_value,
        expected_integer=expected,
        actual_integer=actual_integer,
        matches=matches,
        detail=detail,
    )


def attribute_observation(
    outputs: Sequence[MemoryEvidence],
    controls: Sequence[RegisterEvidence],
    *,
    explicit_unit: Optional[str] = None,
    instruction_units: Optional[Sequence[str]] = None,
    inputs: Sequence[MemoryEvidence] = (),
    verify_rounding: bool = True,
) -> Attribution:
    """Bind one stop's output to the control unit that actually applied."""
    basis: List[str] = []
    limitations: List[str] = []
    readable_controls = [
        evidence
        for evidence in controls
        if evidence.status == STATUS_OK and evidence.control is not None
    ]
    primary_output = _select_output(outputs, None)

    unit = explicit_unit
    if unit is None and primary_output is not None and primary_output.target.unit:
        unit = primary_output.target.unit
        basis.append(
            f"Output target {primary_output.target.name!r} is scoped to {unit}."
        )

    if unit is None and instruction_units:
        units = {item for item in instruction_units if item in FP_UNITS}
        if len(units) == 1:
            unit = next(iter(units))
            basis.append(f"Conversion disassembly identifies the {unit} unit.")
        elif len(units) > 1:
            limitations.append(
                "Conversion disassembly mentions both x87 and SSE instructions."
            )

    if unit is None and len(readable_controls) == 1:
        unit = readable_controls[0].spec.unit
        basis.append("Only one floating-point control source was in this scope.")

    applicable = next(
        (evidence for evidence in readable_controls if evidence.spec.unit == unit),
        None,
    ) if unit is not None else None

    if applicable is not None and applicable.control is not None:
        control = applicable.control
        status = ATTRIBUTION_UNIQUE
        basis.append(
            f"Fresh {unit} read from {applicable.spec.register} at this stop: "
            f"0x{control.value:x} ({control.value}), "
            f"rounding={control.rounding_direction}."
        )
        attribution = Attribution(
            status=status,
            basis=basis,
            limitations=limitations,
            applicable_unit=unit,
            applicable_register=applicable.spec.register,
            control=control,
        )
    elif unit is not None:
        status = ATTRIBUTION_CONTROL_MISSING
        limitations.append(
            f"The {unit} control applicable to this output was not read successfully."
        )
        if primary_output is not None and primary_output.status == STATUS_OK:
            limitations.append(
                "The output bytes remain proven even though the applicable control is missing."
            )
        attribution = Attribution(
            status=status,
            basis=basis,
            limitations=limitations,
            applicable_unit=unit,
            applicable_register=f"{unit} control",
        )
    elif len(readable_controls) >= 2:
        attribution = Attribution(
            status=ATTRIBUTION_AMBIGUOUS,
            basis=basis,
            limitations=limitations
            + [
                "Both x87 FCW and SSE MXCSR are available, but the conversion "
                "unit cannot be uniquely selected from this stop's evidence."
            ],
        )
    elif readable_controls:
        attribution = Attribution(
            status=ATTRIBUTION_PARTIAL,
            basis=basis,
            limitations=limitations
            + ["Control evidence exists but cannot be tied to the output unit."],
        )
    elif primary_output is not None and primary_output.status == STATUS_OK:
        attribution = Attribution(
            status=ATTRIBUTION_CONTROL_MISSING,
            basis=basis,
            limitations=limitations
            + ["Output bytes are proven, but no floating-point control was readable."],
        )
    elif outputs:
        attribution = Attribution(
            status=ATTRIBUTION_OUTPUT_MISSING,
            basis=basis,
            limitations=limitations + ["The selected output memory could not be read."],
        )
    else:
        attribution = Attribution(
            status=ATTRIBUTION_EMPTY,
            basis=basis,
            limitations=limitations + ["No output or control evidence was requested."],
        )

    if verify_rounding and attribution.control is not None and primary_output is not None:
        source_value = next(
            (
                evidence.floating_value
                for evidence in inputs
                if evidence.floating_value is not None
            ),
            None,
        )
        actual = (
            primary_output.signed_value
            if primary_output.signed_value is not None
            else primary_output.unsigned_value
        )
        attribution.check = check_rounding(attribution.control, source_value, actual)
        if attribution.check.matches is False:
            attribution.limitations.append(
                "Simple rounding cross-check does not reproduce the observed output; "
                "preserve the raw evidence and investigate instruction/state scope."
            )

    return attribution


def wait_for_mi_stop(
    controller: Any,
    *,
    timeout_sec: float = 3.0,
    poll_timeout_sec: float = 1.0,
) -> Dict[str, Any]:
    """Wait for a stopped MI event using a controller-like object."""
    if hasattr(controller, "wait_for_stop"):
        return controller.wait_for_stop(
            timeout_sec=timeout_sec, poll_timeout_sec=poll_timeout_sec
        )

    responses = controller.write("-exec-continue", timeout_sec=timeout_sec)
    deadline = datetime.now(timezone.utc).timestamp() + timeout_sec
    while True:
        stopped = next(
            (
                response
                for response in responses
                if response.get("type") == "notify"
                and response.get("message") == "stopped"
            ),
            None,
        )
        if stopped is not None:
            return stopped
        remaining = deadline - datetime.now(timezone.utc).timestamp()
        if remaining <= 0:
            raise TimeoutError("GDB did not report a stopped inferior before timeout")
        responses.extend(
            controller.get_gdb_response(
                timeout_sec=min(poll_timeout_sec, remaining),
                raise_error_on_timeout=False,
            )
        )


class FloatingPointDiagnostics:
    """Collect ordered per-stop rounding evidence through a GdbController."""

    def __init__(
        self,
        controller: Any,
        *,
        case_id: Optional[str] = None,
        session_id: Optional[str] = None,
        output_targets: Optional[Sequence[MemoryTarget]] = None,
        input_targets: Optional[Sequence[MemoryTarget]] = None,
        control_specs: Optional[Sequence[ControlSpec]] = None,
        created_at: Optional[str] = None,
    ) -> None:
        self.controller = controller
        self.case_id = case_id
        self.session_id = session_id or f"fp-{uuid.uuid4().hex[:12]}"
        self.output_targets = list(output_targets or [])
        self.input_targets = list(input_targets or [])
        self.control_specs = (
            list(control_specs)
            if control_specs is not None
            else [ControlSpec.x87(), ControlSpec.sse()]
        )
        self.created_at = created_at or utc_now_iso()
        self._stop_count = 0
        self._observations: List[RoundingObservation] = []
        self._register_indexes: Optional[Dict[str, int]] = None

        gdb_process = getattr(controller, "gdb_process", None)
        self.gdb_pid = getattr(gdb_process, "pid", None)
        command = getattr(controller, "command", None)
        self.controller_command = list(command) if isinstance(command, list) else None

    @property
    def observations(self) -> Sequence[RoundingObservation]:
        return list(self._observations)

    def report(self) -> RoundingProvenanceReport:
        return RoundingProvenanceReport(
            schema=SCHEMA_VERSION,
            session_id=self.session_id,
            created_at=self.created_at,
            case_id=self.case_id,
            gdb_pid=self.gdb_pid,
            controller_command=self.controller_command,
            defaults={
                X87_UNIT: {
                    "register": "fctrl",
                    "default_value": X87_DEFAULT_CONTROL_WORD,
                    "default_hex": f"0x{X87_DEFAULT_CONTROL_WORD:x}",
                    "source": "x87 hardware/fninit architectural default",
                    "is_live_evidence": False,
                },
                SSE_UNIT: {
                    "register": "mxcsr",
                    "default_value": SSE_DEFAULT_MXCSR,
                    "default_hex": f"0x{SSE_DEFAULT_MXCSR:x}",
                    "source": "SSE hardware/reset architectural default",
                    "is_live_evidence": False,
                },
            },
            observations=list(self._observations),
        )

    def collect_sequence(
        self,
        stop_count: int,
        *,
        continue_timeout_sec: float = 3.0,
        poll_timeout_sec: float = 1.0,
        **capture_kwargs: Any,
    ) -> RoundingProvenanceReport:
        """Continue through ``stop_count`` existing breakpoints and capture each."""
        if stop_count <= 0:
            raise ValueError("stop_count must be positive")
        for stop_index in range(1, stop_count + 1):
            stop_event = wait_for_mi_stop(
                self.controller,
                timeout_sec=continue_timeout_sec,
                poll_timeout_sec=poll_timeout_sec,
            )
            self.capture_stop(
                stop_event, stop_index=stop_index, **capture_kwargs
            )
        return self.report()

    def capture_stop(
        self,
        stop_event: Dict[str, Any],
        *,
        stop_index: Optional[int] = None,
        output_targets: Optional[Union[MemoryTarget, Sequence[MemoryTarget]]] = None,
        input_targets: Optional[Union[MemoryTarget, Sequence[MemoryTarget]]] = None,
        control_specs: Optional[Union[ControlSpec, Sequence[ControlSpec]]] = None,
        applicable_unit: Optional[str] = None,
        instruction_units: Optional[Sequence[str]] = None,
        verify_rounding: bool = True,
        notes: Optional[Sequence[str]] = None,
    ) -> RoundingObservation:
        """Read the selected evidence at one stop and append a new record."""
        self._stop_count += 1
        index = int(stop_index) if stop_index is not None else self._stop_count
        observation_id = f"{self.session_id}:stop-{index:04d}"
        stop = StopContext.from_event(
            stop_event,
            observation_id=observation_id,
            stop_index=index,
            session_id=self.session_id,
        )

        targets = self._resolve_targets(output_targets, self.output_targets)
        input_target_list = self._resolve_targets(input_targets, self.input_targets)
        specs = self._resolve_targets(control_specs, self.control_specs)

        outputs = [self._read_memory(target, role="output") for target in targets]
        inputs = [self._read_memory(target, role="input") for target in input_target_list]
        controls = [self._read_control(spec) for spec in specs]
        attribution = attribute_observation(
            outputs,
            controls,
            explicit_unit=applicable_unit,
            instruction_units=instruction_units,
            inputs=inputs,
            verify_rounding=verify_rounding,
        )

        observation = RoundingObservation(
            schema=OBSERVATION_SCHEMA,
            observation_id=observation_id,
            stop_index=index,
            session_id=self.session_id,
            gdb_pid=self.gdb_pid,
            stop=stop,
            outputs=outputs,
            inputs=inputs,
            controls=controls,
            attribution=attribution,
            notes=list(notes or []),
        )
        self._observations.append(observation)
        return observation

    @staticmethod
    def _resolve_targets(
        value: Optional[Union[Any, Sequence[Any]]], defaults: Sequence[Any]
    ) -> List[Any]:
        if value is None:
            return list(defaults)
        if isinstance(value, (MemoryTarget, ControlSpec)):
            return [value]
        return list(value)

    def _read_memory(self, target: MemoryTarget, *, role: str) -> MemoryEvidence:
        command = f"-data-read-memory-bytes 0x{target.address:x} {target.size}"
        try:
            responses = self.controller.write(
                command, timeout_sec=DEFAULT_GDB_TIMEOUT_SEC
            )
        except Exception as exc:  # Keep other evidence usable after one read failure.
            return MemoryEvidence(
                target=target,
                status=STATUS_ERROR,
                error=f"{type(exc).__name__}: {exc}",
                command=command,
            )

        result = _find_mi_result(responses)
        error = _find_mi_error(responses)
        if result is None:
            return MemoryEvidence(
                target=target,
                status=STATUS_MISSING if error is not None else STATUS_ERROR,
                error=_mi_error_message(error) or "Memory read returned no done result",
                command=command,
                payload=error.get("payload") if error else None,
            )

        payload = result.get("payload") or {}
        chunks = payload.get("memory") or []
        try:
            data = b"".join(
                bytes.fromhex(chunk.get("contents", "")) for chunk in chunks
            )
        except (TypeError, ValueError) as exc:
            return MemoryEvidence(
                target=target,
                status=STATUS_ERROR,
                error=f"Invalid memory hex payload: {exc}",
                command=command,
                payload=payload,
            )

        status = STATUS_OK if len(data) == target.size else STATUS_PARTIAL
        unsigned_value = (
            int.from_bytes(data, target.byte_order, signed=False) if data else None
        )
        signed_value = (
            int.from_bytes(data, target.byte_order, signed=True) if data else None
        )
        floating_value: Optional[float] = None
        if target.encoding in ("ieee754-double", "float64", "double") and len(data) == 8:
            prefix = ">" if target.byte_order == "big" else "<"
            floating_value = struct.unpack(prefix + "d", data)[0]
        elif target.encoding in ("ieee754-float", "float32", "float") and len(data) == 4:
            prefix = ">" if target.byte_order == "big" else "<"
            floating_value = struct.unpack(prefix + "f", data)[0]

        return MemoryEvidence(
            target=target,
            status=status,
            bytes_hex=data.hex(),
            unsigned_value=unsigned_value,
            signed_value=signed_value,
            floating_value=floating_value,
            error=None if status == STATUS_OK else f"Expected {target.size} bytes, got {len(data)}",
            command=command,
            payload=payload,
        )

    def _register_index(self, register: str) -> Optional[int]:
        if self._register_indexes is None:
            indexes: Dict[str, int] = {}
            try:
                responses = self.controller.write(
                    "-data-list-register-names",
                    timeout_sec=DEFAULT_GDB_TIMEOUT_SEC,
                )
                result = _find_mi_result(responses)
                names = (result or {}).get("payload", {}).get("register-names", [])
                indexes = {
                    name: index
                    for index, name in enumerate(names)
                    if isinstance(name, str) and name
                }
            except Exception:
                indexes = {}
            self._register_indexes = indexes
        return self._register_indexes.get(register)

    def _read_control(self, spec: ControlSpec) -> RegisterEvidence:
        attempts: List[Dict[str, Any]] = []
        candidates: List[Tuple[str, str, str]] = []

        if spec.strategy in ("auto", "expression") and spec.expression:
            candidates.append(
                (
                    "evaluate-expression",
                    f"-data-evaluate-expression {spec.expression}",
                    spec.expression,
                )
            )

        if spec.strategy in ("auto", "register"):
            register_index = self._register_index(spec.register)
            if register_index is not None:
                candidates.append(
                    (
                        "register-value",
                        f"-data-list-register-values x {register_index}",
                        spec.register,
                    )
                )

        if spec.strategy == "auto":
            simple_expression = f"${spec.register}"
            if simple_expression != spec.expression:
                candidates.append(
                    (
                        "evaluate-expression",
                        f"-data-evaluate-expression {simple_expression}",
                        simple_expression,
                    )
                )
            cast_expression = f"(unsigned)${spec.register}"
            if cast_expression != spec.expression:
                candidates.append(
                    (
                        "evaluate-expression",
                        f"-data-evaluate-expression {cast_expression}",
                        cast_expression,
                    )
                )

        last_error: Optional[str] = None
        first_command = candidates[0][1] if candidates else None

        for method, command, requested in candidates:
            attempt: Dict[str, Any] = {
                "method": method,
                "command": command,
                "requested": requested,
            }
            attempts.append(attempt)
            try:
                responses = self.controller.write(
                    command, timeout_sec=DEFAULT_GDB_TIMEOUT_SEC
                )
            except Exception as exc:
                attempt["error"] = f"{type(exc).__name__}: {exc}"
                last_error = attempt["error"]
                continue

            evidence = self._control_from_responses(
                spec, responses, method=method, command=command, attempt=attempt
            )
            if evidence is not None:
                evidence.attempts = attempts
                return evidence

            error_response = _find_mi_error(responses)
            error_message = _mi_error_message(error_response)
            if error_message:
                attempt["error"] = error_message
                last_error = error_message

        status = (
            STATUS_MISSING
            if last_error is not None and _MISSING_REGISTER_RE.search(last_error)
            else STATUS_ERROR
        )
        if last_error is None:
            last_error = "No integer control value was returned"
            status = STATUS_MISSING
        return RegisterEvidence(
            spec=spec,
            status=status,
            error=last_error,
            command=first_command,
            attempts=attempts,
        )

    @staticmethod
    def _control_from_responses(
        spec: ControlSpec,
        responses: Sequence[Dict[str, Any]],
        *,
        method: str,
        command: str,
        attempt: Dict[str, Any],
    ) -> Optional[RegisterEvidence]:
        result = _find_mi_result(responses)
        if result is None:
            return None
        payload = result.get("payload")

        raw_text: Optional[str] = None
        value: Optional[int] = None

        if method == "evaluate-expression" and isinstance(payload, dict):
            if "value" in payload:
                raw_text = str(payload["value"])
                value = parse_integer_text(raw_text)
            else:
                return None
        elif method == "register-value" and isinstance(payload, dict):
            register_values = payload.get("register-values") or []
            if not register_values:
                return None
            raw_text = str(register_values[0].get("value", ""))
            value = parse_integer_text(raw_text)
        else:
            return None

        if value is None:
            attempt["raw_value_text"] = raw_text
            attempt["parse"] = "value is not an integer register representation"
            return None

        control = decode_control(spec.unit, value)
        attempt["value"] = value
        return RegisterEvidence(
            spec=spec,
            status=STATUS_OK,
            value=control.value,
            raw_text=raw_text,
            method=method,
            control=control,
            command=command,
            payload=payload,
        )


RoundingProvenanceCollector = FloatingPointDiagnostics


__all__ = [
    "ATTRIBUTION_AMBIGUOUS",
    "ATTRIBUTION_CONTROL_MISSING",
    "ATTRIBUTION_EMPTY",
    "ATTRIBUTION_OUTPUT_MISSING",
    "ATTRIBUTION_PARTIAL",
    "ATTRIBUTION_UNIQUE",
    "ControlSpec",
    "FloatingPointControl",
    "FloatingPointDiagnostics",
    "MemoryEvidence",
    "MemoryTarget",
    "Attribution",
    "RegisterEvidence",
    "RoundingCheck",
    "RoundingObservation",
    "RoundingProvenanceCollector",
    "RoundingProvenanceReport",
    "SCHEMA_VERSION",
    "SSE_DEFAULT_MXCSR",
    "SSE_UNIT",
    "STATUS_ERROR",
    "STATUS_MISSING",
    "STATUS_OK",
    "STATUS_PARTIAL",
    "StopContext",
    "X87_DEFAULT_CONTROL_WORD",
    "X87_UNIT",
    "attribute_observation",
    "check_rounding",
    "classify_conversion_instruction",
    "coerce_address",
    "decode_control",
    "parse_integer_text",
    "round_to_integer",
    "utc_now_iso",
    "wait_for_mi_stop",
]
