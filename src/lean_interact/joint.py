"""Independent joint execution for two or more Lean sessions.

The joint receiver is intentionally lane-scoped. Each lane owns its Lean
server and its own session cache, so a negative environment/proof-state id in
the shared input stream is resolved in that lane only. Two lanes may currently
have the same final value; their provenance tokens and declaration records
remain distinct.
"""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping, Sequence
from uuid import uuid4

from lean_interact.config import LeanREPLConfig
from lean_interact.interface import (
    BaseREPLQuery,
    BaseREPLResponse,
    Command,
    CommandResponse,
    DeclarationInfo,
    FileCommand,
    LeanError,
    ProofStep,
    ProofStepResponse,
    Sorry,
)
from lean_interact.server import AutoLeanServer
from lean_interact.sessioncache import (
    BaseSessionCache,
    ReplaySessionCache,
    config_fingerprint,
    response_status,
)

MAX_EVIDENCE_BYTES = 12 * 1024 * 1024
EVIDENCE_VERSION = 1


class EvidenceLimitError(ValueError):
    """Raised when serialized joint evidence exceeds the configured limit."""


@dataclass(frozen=True)
class LaneSpec:
    """Declarative setup for one independent Lean lane."""

    name: str
    config: LeanREPLConfig
    initial: tuple[BaseREPLQuery | str, ...] = ()
    session_cache: BaseSessionCache | None = None
    max_total_memory: float = 0.8
    max_process_memory: float | None = 0.8
    max_restart_attempts: int = 5

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("A lane name must be non-empty.")
        object.__setattr__(self, "initial", tuple(self.initial))


@dataclass(frozen=True)
class LaneDeclaration:
    """An accepted declaration and the conditions under which it applies."""

    lane: str
    name: str
    full_name: str
    kind: str
    signature: str
    binders: str | None
    applicability: dict[str, Any]
    config_key: str | None
    source_id: str | None

    @classmethod
    def from_declaration(
        cls,
        lane: str,
        declaration: DeclarationInfo,
        *,
        config_key: str | None,
        source_id: str | None,
    ) -> LaneDeclaration:
        scope = declaration.scope
        applicability = {
            "signature": declaration.signature.pp,
            "binders": declaration.binders.pp if declaration.binders is not None else None,
            "scope": {
                "namespace": scope.curr_namespace,
                "variables": list(scope.var_decls),
                "include": list(scope.include_vars),
                "omit": list(scope.omit_vars),
            },
        }
        return cls(
            lane=lane,
            name=declaration.name,
            full_name=declaration.full_name,
            kind=declaration.kind,
            signature=declaration.signature.pp,
            binders=declaration.binders.pp if declaration.binders is not None else None,
            applicability=applicability,
            config_key=config_key,
            source_id=source_id,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "lane": self.lane,
            "name": self.name,
            "full_name": self.full_name,
            "kind": self.kind,
            "signature": self.signature,
            "binders": self.binders,
            "applicability": self.applicability,
            "config_key": self.config_key,
            "source_id": self.source_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LaneDeclaration:
        return cls(
            lane=str(data["lane"]),
            name=str(data["name"]),
            full_name=str(data["full_name"]),
            kind=str(data["kind"]),
            signature=str(data["signature"]),
            binders=data.get("binders"),
            applicability=dict(data.get("applicability", {})),
            config_key=data.get("config_key"),
            source_id=data.get("source_id"),
        )


@dataclass(frozen=True)
class JointStep:
    """A single lane-local response, including its diagnostic status."""

    index: int
    phase: str
    request: dict[str, Any] | None
    status: str
    proof_status: str
    diagnostics: tuple[str, ...] = ()
    declaration_names: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "phase": self.phase,
            "request": self.request,
            "status": self.status,
            "proof_status": self.proof_status,
            "diagnostics": list(self.diagnostics),
            "declaration_names": list(self.declaration_names),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> JointStep:
        return cls(
            index=int(data["index"]),
            phase=str(data["phase"]),
            request=data.get("request"),
            status=str(data["status"]),
            proof_status=str(data["proof_status"]),
            diagnostics=tuple(data.get("diagnostics", ())),
            declaration_names=tuple(data.get("declaration_names", ())),
        )


@dataclass
class LaneResult:
    """Result of running one lane; every source token is lane-local."""

    lane: str
    config_key: str | None
    source_token: str
    status: str
    proof_status: str
    steps: tuple[JointStep, ...] = ()
    responses: tuple[BaseREPLResponse | LeanError, ...] = ()
    declarations: tuple[LaneDeclaration, ...] = ()
    diagnostics: tuple[str, ...] = ()
    final_state: int | None = None
    final_state_kind: str | None = None
    lineage: tuple[int, ...] = ()
    final_source_id: str | None = None

    @property
    def accepted(self) -> bool:
        """Whether every stream step is kernel-checked without errors or sorry."""
        return self.status == "Completed"

    @property
    def kernel_confirmed(self) -> bool:
        return self.accepted

    @property
    def ok(self) -> bool:
        return self.status != "Error"

    def declarations_for(self, name: str) -> list[LaneDeclaration]:
        return [declaration for declaration in self.declarations if declaration.full_name == name or declaration.name == name]

    def to_dict(self, *, include_responses: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "lane": self.lane,
            "config_key": self.config_key,
            "source_token": self.source_token,
            "status": self.status,
            "proof_status": self.proof_status,
            "accepted": self.accepted,
            "kernel_confirmed": self.kernel_confirmed,
            "final_state": self.final_state,
            "final_state_kind": self.final_state_kind,
            "lineage": list(self.lineage),
            "final_source_id": self.final_source_id,
            "diagnostics": list(self.diagnostics),
            "declarations": [declaration.to_dict() for declaration in self.declarations],
            "steps": [step.to_dict() for step in self.steps],
        }
        if include_responses:
            data["responses"] = [
                response.model_dump(mode="json", by_alias=True, exclude_none=True)
                if isinstance(response, BaseREPLResponse)
                else response.model_dump(mode="json", by_alias=True, exclude_none=True)
                for response in self.responses
            ]
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LaneResult:
        return cls(
            lane=str(data["lane"]),
            config_key=data.get("config_key"),
            source_token=str(data["source_token"]),
            status=str(data["status"]),
            proof_status=str(data["proof_status"]),
            steps=tuple(JointStep.from_dict(step) for step in data.get("steps", ())),
            declarations=tuple(LaneDeclaration.from_dict(item) for item in data.get("declarations", ())),
            diagnostics=tuple(data.get("diagnostics", ())),
            final_state=data.get("final_state"),
            final_state_kind=data.get("final_state_kind"),
            lineage=tuple(data.get("lineage", ())),
            final_source_id=data.get("final_source_id"),
        )


@dataclass
class JointResult:
    """The two (or more) independent lane results for one finite stream."""

    stream_length: int
    lanes: dict[str, LaneResult]

    def __getitem__(self, lane: str) -> LaneResult:
        return self.lanes[lane]

    def __iter__(self):
        return iter(self.lanes.items())

    @property
    def ok(self) -> bool:
        return all(lane.ok for lane in self.lanes.values())

    @property
    def kernel_confirmed(self) -> bool:
        return all(lane.kernel_confirmed for lane in self.lanes.values())

    def lane(self, name: str) -> LaneResult:
        return self.lanes[name]

    def to_evidence(
        self,
        *,
        max_bytes: int = MAX_EVIDENCE_BYTES,
        include_responses: bool = False,
    ) -> str:
        payload = {
            "version": EVIDENCE_VERSION,
            "stream_length": self.stream_length,
            "lanes": {
                name: lane.to_dict(include_responses=include_responses)
                for name, lane in self.lanes.items()
            },
        }
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        size = len(encoded.encode("utf-8"))
        if size > max_bytes:
            raise EvidenceLimitError(
                f"Joint evidence is {size} bytes, exceeding the {max_bytes}-byte limit."
            )
        return encoded

    def evidence_size(self, *, include_responses: bool = False) -> int:
        return len(self.to_evidence(include_responses=include_responses).encode("utf-8"))

    def write_evidence(
        self,
        path: str,
        *,
        max_bytes: int = MAX_EVIDENCE_BYTES,
        include_responses: bool = False,
    ) -> None:
        encoded = self.to_evidence(max_bytes=max_bytes, include_responses=include_responses)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(encoded)

    @classmethod
    def from_evidence(cls, evidence: str | bytes | Mapping[str, Any]) -> JointResult:
        if isinstance(evidence, bytes):
            evidence = evidence.decode("utf-8")
        if isinstance(evidence, str):
            data = json.loads(evidence)
        else:
            data = dict(evidence)
        if int(data.get("version", 0)) != EVIDENCE_VERSION:
            raise ValueError(f"Unsupported joint evidence version: {data.get('version')!r}.")
        lanes = {
            str(name): LaneResult.from_dict(lane_data)
            for name, lane_data in dict(data["lanes"]).items()
        }
        return cls(stream_length=int(data["stream_length"]), lanes=lanes)


def read_lane_declarations(
    evidence: str | bytes | Mapping[str, Any] | JointResult,
    lane: str | None = None,
) -> dict[str, tuple[LaneDeclaration, ...]]:
    """Read accepted declarations and applicability conditions without Lean.

    If ``lane`` is provided, only that lane is returned; otherwise all lanes
    are returned keyed by lane name.
    """
    result = evidence if isinstance(evidence, JointResult) else JointResult.from_evidence(evidence)
    if lane is not None:
        return {lane: tuple(result.lanes[lane].declarations)}
    return {name: tuple(lane_result.declarations) for name, lane_result in result.lanes.items()}


def _default_lane_name(index: int) -> str:
    if index == 0:
        return "a"
    if index == 1:
        return "b"
    return f"lane_{index}"


def _coerce_lane_spec(value: object, index: int) -> LaneSpec:
    if isinstance(value, LaneSpec):
        return value
    if isinstance(value, LeanREPLConfig):
        return LaneSpec(name=_default_lane_name(index), config=value)
    raise TypeError(f"Expected LaneSpec or LeanREPLConfig, got {type(value).__name__}.")


def _normalize_request(request: BaseREPLQuery | str, collect_declarations: bool) -> BaseREPLQuery:
    if isinstance(request, str):
        return Command(cmd=request, declarations=True if collect_declarations else None)
    if collect_declarations and isinstance(request, (Command, FileCommand)) and request.declarations is None:
        return request.model_copy(update={"declarations": True})
    return request


def _chain_request(request: BaseREPLQuery, current_env: int | None, *, chain: bool) -> BaseREPLQuery:
    """Resolve a state-machine input against the receiving lane's current state."""
    if not chain or current_env is None:
        return request
    if isinstance(request, (Command, FileCommand)) and request.env is None:
        return request.model_copy(update={"env": current_env})
    return request


def _step_diagnostics(response: BaseREPLResponse | LeanError) -> tuple[str, ...]:
    if isinstance(response, LeanError):
        return (response.message,) if response.message else ("Lean request failed.",)
    diagnostics: list[str] = []
    for message in response.messages:
        if message.severity in {"error", "warning"}:
            diagnostics.append(f"{message.severity}: {message.data}")
    for sorry in response.sorries:
        diagnostics.append(f"sorry: {sorry.goal}")
    return tuple(diagnostics)


def _state_from_response(
    response: BaseREPLResponse | LeanError,
    cache: BaseSessionCache,
) -> tuple[int | None, str | None, str | None, tuple[int, ...]]:
    if isinstance(response, ProofStepResponse):
        state_id = response.proof_state
        kind = "proof_state"
    elif isinstance(response, CommandResponse):
        state_id = response.env
        kind = "env"
    else:
        return None, None, None, ()

    if state_id in cache:
        state = cache[state_id]
        lineage: tuple[int, ...] = ()
        if isinstance(cache, ReplaySessionCache):
            lineage = tuple(item.session_id for item in cache.lineage(state_id))
        return state_id, kind, state.source_id, lineage
    return state_id, kind, None, ()


@dataclass
class _LaneRun:
    lane: str
    config_key: str | None
    root_source_id: str
    steps: list[JointStep] = field(default_factory=list)
    responses: list[BaseREPLResponse | LeanError] = field(default_factory=list)
    declarations: list[LaneDeclaration] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)
    final_state: int | None = None
    final_state_kind: str | None = None
    lineage: tuple[int, ...] = ()
    final_source_id: str | None = None


class JointReceiver:
    """Run one finite request stream through independent Lean lanes.

    Each lane has its own `AutoLeanServer` and `ReplaySessionCache`. Therefore
    a shared `Command(..., env=-1)` or `ProofStep(proof_state=-1)` resolves
    against that lane's own first cached state. Equal final values do not merge
    lanes and do not erase each lane's lineage.
    """

    def __init__(
        self,
        lanes: LaneSpec | LeanREPLConfig | Sequence[LaneSpec | LeanREPLConfig] | Mapping[str, LaneSpec | LeanREPLConfig],
        *more_lanes: LaneSpec | LeanREPLConfig,
        verbose: bool = False,
        collect_declarations: bool = True,
        chain: bool = True,
    ) -> None:
        if isinstance(lanes, Mapping):
            specs = []
            for index, (name, value) in enumerate(lanes.items()):
                spec = _coerce_lane_spec(value, index)
                if spec.name != name:
                    spec = replace(spec, name=name)
                specs.append(spec)
        else:
            if isinstance(lanes, (LaneSpec, LeanREPLConfig)):
                values: list[LaneSpec | LeanREPLConfig] = [lanes]
            else:
                values = list(lanes)
            values.extend(more_lanes)
            specs = [_coerce_lane_spec(value, index) for index, value in enumerate(values)]

        if not specs:
            raise ValueError("At least one lane is required.")
        if len({spec.name for spec in specs}) != len(specs):
            raise ValueError("Lane names must be unique.")

        self.verbose = verbose
        self.collect_declarations = collect_declarations
        self.chain = chain
        self.lanes: dict[str, LaneSpec] = {spec.name: spec for spec in specs}
        self._servers: dict[str, AutoLeanServer] = {}
        self._caches: dict[str, ReplaySessionCache] = {}
        self._initial_steps: dict[str, list[JointStep]] = {}
        self._initial_responses: dict[str, list[BaseREPLResponse | LeanError]] = {}
        self._initial_diagnostics: dict[str, list[str]] = {}
        self._initial_final_state: dict[str, int | None] = {}
        self._initial_final_kind: dict[str, str | None] = {}
        self._initial_lineage: dict[str, tuple[int, ...]] = {}
        self._initial_source_id: dict[str, str | None] = {}
        self._current_env: dict[str, int | None] = {}
        self._lane_root_tokens = {spec.name: uuid4().hex for spec in specs}

        used_cache_ids: set[int] = set()
        for spec in specs:
            cache = spec.session_cache
            if cache is None:
                lane_cache: BaseSessionCache = ReplaySessionCache()
            elif id(cache) in used_cache_ids:
                # A shared cache cannot provide lane-local negative ids. Clone a
                # replay cache so accepted declarations remain inspectable while
                # execution stays isolated.
                if isinstance(cache, ReplaySessionCache):
                    lane_cache = ReplaySessionCache(lazy=True)
                    lane_cache.load_snapshot(cache.snapshot())
                else:
                    lane_cache = ReplaySessionCache()
            else:
                lane_cache = cache
            used_cache_ids.add(id(cache))
            self._caches[spec.name] = lane_cache  # type: ignore[assignment]
            self._servers[spec.name] = AutoLeanServer(
                config=spec.config,
                max_total_memory=spec.max_total_memory,
                max_process_memory=spec.max_process_memory,
                max_restart_attempts=spec.max_restart_attempts,
                session_cache=lane_cache,
            )
            self._run_initial(spec)

    @classmethod
    def from_configs(
        cls,
        config_a: LeanREPLConfig,
        config_b: LeanREPLConfig,
        *,
        initial_a: Sequence[BaseREPLQuery | str] = (),
        initial_b: Sequence[BaseREPLQuery | str] = (),
        **kwargs: Any,
    ) -> JointReceiver:
        return cls(
            LaneSpec(name="a", config=config_a, initial=tuple(initial_a)),
            LaneSpec(name="b", config=config_b, initial=tuple(initial_b)),
            **kwargs,
        )

    def _config_key(self, lane: str) -> str | None:
        return config_fingerprint(self.lanes[lane].config)

    def _run_initial(self, spec: LaneSpec) -> None:
        run = _LaneRun(
            lane=spec.name,
            config_key=self._config_key(spec.name),
            root_source_id=self._lane_root_tokens[spec.name],
        )
        server = self._servers[spec.name]
        cache = self._caches[spec.name]
        current_env: int | None = None
        for index, request in enumerate(spec.initial):
            normalized = _normalize_request(request, self.collect_declarations)
            normalized = _chain_request(normalized, current_env, chain=self.chain)
            try:
                response = server.run(normalized, verbose=self.verbose, add_to_session_cache=True)
            except Exception as exc:  # keep a lane-local diagnostic rather than failing the joint run
                response = LeanError(message=str(exc))
            self._record_step(run, index, "setup", normalized, response, cache)
            if isinstance(response, CommandResponse) and response.env in cache:
                current_env = response.env
        self._initial_steps[spec.name] = run.steps
        self._initial_responses[spec.name] = run.responses
        self._initial_diagnostics[spec.name] = run.diagnostics
        self._initial_final_state[spec.name] = run.final_state
        self._initial_final_kind[spec.name] = run.final_state_kind
        self._initial_lineage[spec.name] = run.lineage
        self._initial_source_id[spec.name] = run.final_source_id
        self._current_env[spec.name] = current_env

    def _record_step(
        self,
        run: _LaneRun,
        index: int,
        phase: str,
        request: BaseREPLQuery,
        response: BaseREPLResponse | LeanError,
        cache: BaseSessionCache,
    ) -> None:
        try:
            request_data = request.model_dump(mode="json", by_alias=True, exclude_none=True)
        except Exception:
            request_data = {"repr": repr(request)}
        diagnostics = _step_diagnostics(response)
        status = response_status(response)
        proof_status = response.proof_status if isinstance(response, ProofStepResponse) else status
        state_id, state_kind, source_id, lineage = _state_from_response(response, cache)

        declarations = list(response.declarations) if isinstance(response, CommandResponse) else []
        for declaration in declarations:
            run.declarations.append(
                LaneDeclaration.from_declaration(
                    run.lane,
                    declaration,
                    config_key=run.config_key,
                    source_id=source_id,
                )
            )

        run.steps.append(
            JointStep(
                index=index,
                phase=phase,
                request=request_data,
                status=status,
                proof_status=proof_status,
                diagnostics=diagnostics,
                declaration_names=tuple(declaration.full_name for declaration in declarations),
            )
        )
        run.responses.append(response)
        run.diagnostics.extend(diagnostics)
        if state_id is not None:
            run.final_state = state_id
            run.final_state_kind = state_kind
            run.lineage = lineage
            run.final_source_id = source_id

    def _run_lane(self, lane: str, requests: Sequence[BaseREPLQuery]) -> LaneResult:
        run = _LaneRun(
            lane=lane,
            config_key=self._config_key(lane),
            root_source_id=self._lane_root_tokens[lane],
        )
        # Initial requests are part of the evidence, but their responses are
        # already materialized. Reuse the recorded steps and continue from the
        # lane's current negative state id.
        run.steps.extend(self._initial_steps[lane])
        run.responses.extend(self._initial_responses[lane])
        run.diagnostics.extend(self._initial_diagnostics[lane])
        run.final_state = self._initial_final_state[lane]
        run.final_state_kind = self._initial_final_kind[lane]
        run.lineage = self._initial_lineage[lane]
        run.final_source_id = self._initial_source_id[lane]

        server = self._servers[lane]
        cache = self._caches[lane]
        current_env = self._current_env.get(lane)
        for index, request in enumerate(requests):
            request = _chain_request(request, current_env, chain=self.chain)
            try:
                response = server.run(request, verbose=self.verbose, add_to_session_cache=True)
            except Exception as exc:
                response = LeanError(message=str(exc))
            self._record_step(run, index, "stream", request, response, cache)
            if isinstance(response, CommandResponse) and response.env in cache:
                current_env = response.env
        self._current_env[lane] = current_env

        if run.steps:
            statuses = [step.status for step in run.steps]
            if any(status == "Error" for status in statuses):
                status = "Error"
            elif any(status.startswith("Incomplete") for status in statuses):
                status = "Incomplete"
            else:
                status = "Completed"
        else:
            status = "Completed"
        statuses = [step.proof_status for step in run.steps]
        if any(value == "Error" for value in statuses):
            proof_status = "Error"
        elif any(value.startswith("Incomplete") for value in statuses):
            proof_status = "Incomplete"
        elif statuses:
            proof_status = statuses[-1]
        else:
            proof_status = "Completed"

        source_id = run.final_source_id or run.root_source_id
        source_token = f"{lane}:{run.config_key or 'unknown'}:{source_id}"
        return LaneResult(
            lane=lane,
            config_key=run.config_key,
            source_token=source_token,
            status=status,
            proof_status=proof_status,
            steps=tuple(run.steps),
            responses=tuple(run.responses),
            declarations=tuple(run.declarations),
            diagnostics=tuple(run.diagnostics),
            final_state=run.final_state,
            final_state_kind=run.final_state_kind,
            lineage=run.lineage,
            final_source_id=run.final_source_id,
        )

    def receive(self, stream: Sequence[BaseREPLQuery | str] | BaseREPLQuery | str) -> JointResult:
        """Run the same finite stream through every lane independently."""
        if isinstance(stream, (str, BaseREPLQuery)):
            requests: list[BaseREPLQuery | str] = [stream]
        else:
            requests = list(stream)
        normalized = [_normalize_request(request, self.collect_declarations) for request in requests]

        lane_names = list(self._servers)
        with ThreadPoolExecutor(max_workers=max(1, len(lane_names))) as executor:
            futures = {
                lane: executor.submit(self._run_lane, lane, normalized)
                for lane in lane_names
            }
            lanes = {lane: future.result() for lane, future in futures.items()}
        return JointResult(stream_length=len(requests), lanes=lanes)

    async def async_receive(self, stream: Sequence[BaseREPLQuery | str] | BaseREPLQuery | str) -> JointResult:
        return await asyncio.to_thread(self.receive, stream)

    def run_lane(self, lane: str, request: BaseREPLQuery | str) -> BaseREPLResponse | LeanError:
        """Run one request on exactly one lane."""
        server = self._servers[lane]
        normalized = _normalize_request(request, self.collect_declarations)
        normalized = _chain_request(normalized, self._current_env.get(lane), chain=self.chain)
        response = server.run(
            normalized,
            verbose=self.verbose,
            add_to_session_cache=True,
        )
        if isinstance(response, CommandResponse) and response.env in self._caches[lane]:
            self._current_env[lane] = response.env
        return response

    def snapshot(self, lane: str) -> list[dict]:
        """Return the lane's provenance and accepted-declaration snapshot."""
        cache = self._caches[lane]
        if isinstance(cache, ReplaySessionCache):
            return cache.snapshot()
        return []

    def close(self) -> None:
        for server in self._servers.values():
            try:
                server.kill()
            except Exception:
                pass
        self._servers.clear()

    def __enter__(self) -> JointReceiver:
        return self

    async def __aenter__(self) -> JointReceiver:
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.close()

    async def __aexit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()


def run_joint(
    lanes: LaneSpec | LeanREPLConfig | Sequence[LaneSpec | LeanREPLConfig] | Mapping[str, LaneSpec | LeanREPLConfig],
    stream: Sequence[BaseREPLQuery | str] | BaseREPLQuery | str,
    *more_lanes: LaneSpec | LeanREPLConfig,
    **kwargs: Any,
) -> JointResult:
    """Convenience wrapper that closes the receiver after one joint run."""
    receiver = JointReceiver(lanes, *more_lanes, **kwargs)
    try:
        return receiver.receive(stream)
    finally:
        receiver.close()


joint_receive = run_joint
