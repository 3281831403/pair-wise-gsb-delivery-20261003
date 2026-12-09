"""Deterministic quota recovery evaluation with explicit premises."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

SCHEMA_VERSION = "quota-recovery/1.0"
RECOVERY_NAME = "balance-capacity-recovery"
DEFAULT_TIME_LIMIT_SECONDS = 12.0
DEFAULT_SIZE_LIMIT_BYTES = 16 * 1024 * 1024


class QuotaError(ValueError):
    """Base class for quota evaluation errors."""


class InvalidQuotaInput(QuotaError):
    """Raised when a quota value is not a natural number."""


class Availability(str, Enum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"


class BalanceClass(str, Enum):
    POSITIVE_BALANCE = "positive_balance"
    EXACTLY_EXHAUSTED = "exactly_exhausted"
    OVER_QUOTA = "over_quota"


class CandidateScope(str, Enum):
    EXACT_INPUT = "exact_input"
    ZERO_DISPLAYED_REMAINING = "zero_displayed_remaining"
    WITHIN_CAPACITY = "within_capacity"
    ALL_NATURAL_INPUTS = "all_natural_inputs"


def natural_subtract(capacity: int, request: int) -> int:
    """Return the course's natural-number remainder, truncated at zero."""
    if request <= capacity:
        return capacity - request
    return 0


def _natural_number(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidQuotaInput(f"{name} must be a natural number represented by int")
    if value < 0:
        raise InvalidQuotaInput(f"{name} must be a natural number, got {value}")
    return value


def coerce_input(
    value: QuotaInput | tuple[int, int] | Mapping[str, Any] | Sequence[int],
) -> QuotaInput:
    """Normalize the supported short input representations."""
    if isinstance(value, QuotaInput):
        return value
    if isinstance(value, Mapping):
        return QuotaInput(
            capacity=_natural_number(value["capacity"], "capacity"),
            request=_natural_number(value["request"], "request"),
            label=value.get("label"),
        )
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        if len(value) != 2:
            raise InvalidQuotaInput("a quota input must contain exactly capacity and request")
        return QuotaInput(
            capacity=_natural_number(value[0], "capacity"),
            request=_natural_number(value[1], "request"),
        )
    raise TypeError("quota input must be a QuotaInput, (capacity, request), or mapping")


@dataclass(frozen=True, slots=True)
class QuotaInput:
    """One real quota request. Presentation labels never change identity."""

    capacity: int
    request: int
    label: str | None = None

    def __post_init__(self) -> None:
        _natural_number(self.capacity, "capacity")
        _natural_number(self.request, "request")
        if self.label is not None and not isinstance(self.label, str):
            raise InvalidQuotaInput("label must be a string or None")

    @property
    def key(self) -> tuple[int, int]:
        return self.capacity, self.request

    def canonical_text(self) -> str:
        return json.dumps(
            {"capacity": self.capacity, "request": self.request},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.canonical_text().encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "capacity": self.capacity,
            "request": self.request,
            "label": self.label,
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True, slots=True)
class Condition:
    """A named premise and whether the current input satisfies it."""

    key: str
    expression: str
    satisfied: bool
    role: str
    actual: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "expression": self.expression,
            "satisfied": self.satisfied,
            "role": self.role,
            "actual": self.actual,
        }


@dataclass(frozen=True, slots=True)
class Observation:
    """An independently readable result from one evaluation."""

    key: str
    title: str
    available: bool
    value: Any
    premise_keys: tuple[str, ...]
    verification: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "available": self.available,
            "value": self.value,
            "premise_keys": list(self.premise_keys),
            "verification": self.verification,
        }


@dataclass(frozen=True, slots=True)
class RecoveryConclusion:
    """The conditional capacity-recovery claim for one input."""

    name: str
    statement: str
    premise_key: str
    premise_expression: str
    premise_satisfied: bool
    equation_expression: str
    left: int
    right: int
    holds: bool
    proof: str

    @property
    def confirmed(self) -> bool:
        return self.premise_satisfied and self.holds

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "statement": self.statement,
            "premise_key": self.premise_key,
            "premise_expression": self.premise_expression,
            "premise_satisfied": self.premise_satisfied,
            "equation_expression": self.equation_expression,
            "left": self.left,
            "right": self.right,
            "holds": self.holds,
            "confirmed": self.confirmed,
            "proof": self.proof,
        }


@dataclass(frozen=True, slots=True)
class KernelState:
    """The round-local kernel state bound to one evaluation."""

    kernel_id: str
    state_id: str
    round_number: int
    evaluation_id: str
    input_fingerprint: str
    digest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "kernel_id": self.kernel_id,
            "state_id": self.state_id,
            "round_number": self.round_number,
            "evaluation_id": self.evaluation_id,
            "input_fingerprint": self.input_fingerprint,
            "digest": self.digest,
        }


def compute_result_digest(
    quota_input: QuotaInput,
    displayed_remaining: int,
    availability: Availability,
    balance_class: BalanceClass,
    recovery: RecoveryConclusion,
) -> str:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "input_canonical": quota_input.canonical_text(),
        "displayed_remaining": displayed_remaining,
        "availability": availability.value,
        "balance_class": balance_class.value,
        "recovery": recovery.to_dict(),
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class QuotaEvaluation:
    """Complete real evaluation, applicable conditions, and kernel state."""

    schema_version: str
    evaluation_id: str
    input: QuotaInput
    round_number: int
    displayed_remaining: int
    availability: Availability
    balance_class: BalanceClass
    conditions: tuple[Condition, ...]
    observations: tuple[Observation, ...]
    recovery: RecoveryConclusion
    kernel_state: KernelState
    result_digest: str

    def observation(self, key: str) -> Observation:
        for observation in self.observations:
            if observation.key == key:
                return observation
        raise KeyError(f"unknown observation: {key}")

    def verify(self) -> bool:
        capacity = self.input.capacity
        request = self.input.request
        within_capacity = request <= capacity
        expected_remaining = natural_subtract(capacity, request)

        if self.displayed_remaining != expected_remaining:
            return False
        if self.availability != (
            Availability.AVAILABLE if within_capacity else Availability.UNAVAILABLE
        ):
            return False
        if self.balance_class != self._expected_balance_class():
            return False
        if self.recovery.premise_satisfied != within_capacity:
            return False
        if self.recovery.left != self.displayed_remaining + request:
            return False
        if self.recovery.right != capacity:
            return False
        if self.recovery.holds != (self.recovery.left == self.recovery.right):
            return False
        if self.result_digest != compute_result_digest(
            self.input,
            self.displayed_remaining,
            self.availability,
            self.balance_class,
            self.recovery,
        ):
            return False
        return self.kernel_state.digest == self.result_digest

    def _expected_balance_class(self) -> BalanceClass:
        if self.input.request > self.input.capacity:
            return BalanceClass.OVER_QUOTA
        if self.input.request == self.input.capacity:
            return BalanceClass.EXACTLY_EXHAUSTED
        return BalanceClass.POSITIVE_BALANCE

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "evaluation_id": self.evaluation_id,
            "input": self.input.to_dict(),
            "round_number": self.round_number,
            "displayed_remaining": self.displayed_remaining,
            "availability": self.availability.value,
            "balance_class": self.balance_class.value,
            "conditions": [condition.to_dict() for condition in self.conditions],
            "observations": [observation.to_dict() for observation in self.observations],
            "recovery": self.recovery.to_dict(),
            "kernel_state": self.kernel_state.to_dict(),
            "result_digest": self.result_digest,
        }


@dataclass(frozen=True, slots=True)
class GroupEvaluation:
    """Independent evaluations for one request group."""

    group_id: str
    evaluations: tuple[QuotaEvaluation, ...]

    def __len__(self) -> int:
        return len(self.evaluations)

    def __iter__(self):
        return iter(self.evaluations)

    def __getitem__(self, index: int) -> QuotaEvaluation:
        return self.evaluations[index]

    @property
    def available(self) -> tuple[QuotaEvaluation, ...]:
        return tuple(
            evaluation
            for evaluation in self.evaluations
            if evaluation.availability is Availability.AVAILABLE
        )

    @property
    def unavailable(self) -> tuple[QuotaEvaluation, ...]:
        return tuple(
            evaluation
            for evaluation in self.evaluations
            if evaluation.availability is Availability.UNAVAILABLE
        )

    def by_displayed_remaining(self, remaining: int) -> tuple[QuotaEvaluation, ...]:
        return tuple(
            evaluation
            for evaluation in self.evaluations
            if evaluation.displayed_remaining == remaining
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "count": len(self.evaluations),
            "evaluations": [evaluation.to_dict() for evaluation in self.evaluations],
        }


class QuotaKernel:
    """Evaluates quota inputs without sharing conclusions by displayed value."""

    def __init__(
        self,
        kernel_id: str = "quota-recovery-kernel",
        *,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self.kernel_id = kernel_id
        self._round_number = 0
        self._id_factory = id_factory or (lambda: uuid.uuid4().hex)

    def evaluate(
        self,
        capacity: QuotaInput | int,
        request: int | None = None,
        *,
        label: str | None = None,
    ) -> QuotaEvaluation:
        if isinstance(capacity, QuotaInput):
            if request is not None or label is not None:
                raise TypeError("a QuotaInput cannot be combined with separate fields")
            quota_input = capacity
        else:
            if request is None:
                raise TypeError("capacity and request are required")
            quota_input = QuotaInput(capacity, request, label)

        self._round_number += 1
        round_number = self._round_number
        evaluation_id = f"eval-{self._id_factory()}"
        state_id = f"state-{self._id_factory()}"

        capacity_value = quota_input.capacity
        request_value = quota_input.request
        within_capacity = request_value <= capacity_value
        displayed_remaining = natural_subtract(capacity_value, request_value)

        if request_value > capacity_value:
            balance_class = BalanceClass.OVER_QUOTA
            availability = Availability.UNAVAILABLE
        elif request_value == capacity_value:
            balance_class = BalanceClass.EXACTLY_EXHAUSTED
            availability = Availability.AVAILABLE
        else:
            balance_class = BalanceClass.POSITIVE_BALANCE
            availability = Availability.AVAILABLE

        conditions = (
            Condition(
                key="natural_input",
                expression="is_natural(capacity) and is_natural(request)",
                satisfied=True,
                role="input-domain",
                actual=f"capacity={capacity_value}, request={request_value}",
            ),
            Condition(
                key="request_within_capacity",
                expression=f"{request_value} <= {capacity_value}",
                satisfied=within_capacity,
                role=RECOVERY_NAME,
                actual=f"request={request_value}, capacity={capacity_value}",
            ),
            Condition(
                key="exact_exhaustion",
                expression=f"{request_value} == {capacity_value}",
                satisfied=request_value == capacity_value,
                role="balance-classification",
                actual=f"request={request_value}, capacity={capacity_value}",
            ),
            Condition(
                key="positive_balance",
                expression=f"{request_value} < {capacity_value}",
                satisfied=request_value < capacity_value,
                role="balance-classification",
                actual=f"request={request_value}, capacity={capacity_value}",
            ),
        )

        recovered_left = displayed_remaining + request_value
        recovery_holds = recovered_left == capacity_value
        recovery = RecoveryConclusion(
            name=RECOVERY_NAME,
            statement=(
                "Under request <= capacity, displayed remaining plus request "
                "restores the original capacity."
            ),
            premise_key="request_within_capacity",
            premise_expression=f"{request_value} <= {capacity_value}",
            premise_satisfied=within_capacity,
            equation_expression=(
                f"{displayed_remaining} + {request_value} = {capacity_value}"
            ),
            left=recovered_left,
            right=capacity_value,
            holds=recovery_holds,
            proof=(
                "Natural-number cancellation: when request <= capacity, "
                "(capacity - request) + request = capacity."
            ),
        )

        observations = (
            Observation(
                key="displayed_remaining",
                title="Displayed remaining quota",
                available=True,
                value=displayed_remaining,
                premise_keys=("natural_input",),
                verification=(
                    "displayedRemaining(c, r) = c - r when r <= c; otherwise 0."
                ),
            ),
            Observation(
                key="availability",
                title="Explicit request availability",
                available=True,
                value=availability.value,
                premise_keys=("request_within_capacity",),
                verification=(
                    "available exactly when request <= capacity; an over-quota "
                    "request is unavailable even if its displayed remainder is zero."
                ),
            ),
            Observation(
                key="balance_class",
                title="Balance classification",
                available=True,
                value=balance_class.value,
                premise_keys=("exact_exhaustion", "positive_balance"),
                verification="Compare request with capacity and the truncated remainder.",
            ),
            Observation(
                key=RECOVERY_NAME,
                title="Independently checkable capacity recovery",
                available=recovery.confirmed,
                value=recovery.to_dict(),
                premise_keys=("request_within_capacity",),
                verification="Recompute remaining + request and check it equals capacity.",
            ),
        )

        result_digest = compute_result_digest(
            quota_input,
            displayed_remaining,
            availability,
            balance_class,
            recovery,
        )
        kernel_state = KernelState(
            kernel_id=self.kernel_id,
            state_id=state_id,
            round_number=round_number,
            evaluation_id=evaluation_id,
            input_fingerprint=quota_input.fingerprint,
            digest=result_digest,
        )

        return QuotaEvaluation(
            schema_version=SCHEMA_VERSION,
            evaluation_id=evaluation_id,
            input=quota_input,
            round_number=round_number,
            displayed_remaining=displayed_remaining,
            availability=availability,
            balance_class=balance_class,
            conditions=conditions,
            observations=observations,
            recovery=recovery,
            kernel_state=kernel_state,
            result_digest=result_digest,
        )

    def evaluate_group(
        self,
        requests: Iterable[QuotaInput | tuple[int, int] | Mapping[str, Any]],
    ) -> GroupEvaluation:
        group_id = f"group-{self._id_factory()}"
        evaluations = tuple(self.evaluate(coerce_input(item)) for item in requests)
        return GroupEvaluation(group_id=group_id, evaluations=evaluations)


@dataclass(frozen=True, slots=True)
class ConfirmedConclusion:
    """An immutable conclusion bound to one exact input and premise."""

    conclusion_id: str
    name: str
    input: QuotaInput
    evaluation_id: str
    round_number: int
    premise: Condition
    statement: str
    equation: RecoveryConclusion
    proof: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "conclusion_id": self.conclusion_id,
            "name": self.name,
            "input": self.input.to_dict(),
            "evaluation_id": self.evaluation_id,
            "round_number": self.round_number,
            "premise": self.premise.to_dict(),
            "statement": self.statement,
            "equation": self.equation.to_dict(),
            "proof": self.proof,
        }


@dataclass(frozen=True, slots=True)
class CandidateClaim:
    """A possibly widened scope proposed after an earlier confirmed result."""

    name: str
    scope: CandidateScope
    statement: str = (
        "The displayed-remainder recovery equation holds for every input in scope."
    )
    required_premise: str = "request <= capacity"
    target: QuotaInput | None = None
    candidate_id: str = field(default_factory=lambda: f"candidate-{uuid.uuid4().hex[:12]}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "name": self.name,
            "scope": self.scope.value,
            "statement": self.statement,
            "required_premise": self.required_premise,
            "target": self.target.to_dict() if self.target is not None else None,
        }


@dataclass(frozen=True, slots=True)
class CandidateCheck:
    input: QuotaInput
    evaluation_id: str
    in_scope: bool
    equation_holds: bool
    premise_satisfied: bool
    passes: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "input": self.input.to_dict(),
            "evaluation_id": self.evaluation_id,
            "in_scope": self.in_scope,
            "equation_holds": self.equation_holds,
            "premise_satisfied": self.premise_satisfied,
            "passes": self.passes,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class CandidateReview:
    review_id: str
    candidate: CandidateClaim
    checks: tuple[CandidateCheck, ...]
    accepted: bool
    reason: str
    counterexamples: tuple[QuotaInput, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "review_id": self.review_id,
            "candidate": self.candidate.to_dict(),
            "accepted": self.accepted,
            "reason": self.reason,
            "counterexamples": [item.to_dict() for item in self.counterexamples],
            "checks": [check.to_dict() for check in self.checks],
        }


def candidate_in_scope(
    scope: CandidateScope,
    candidate: CandidateClaim,
    evaluation: QuotaEvaluation,
) -> bool:
    if scope is CandidateScope.ZERO_DISPLAYED_REMAINING:
        return evaluation.displayed_remaining == 0
    if scope is CandidateScope.WITHIN_CAPACITY:
        return evaluation.availability is Availability.AVAILABLE
    if scope is CandidateScope.ALL_NATURAL_INPUTS:
        return True
    if scope is CandidateScope.EXACT_INPUT:
        return candidate.target is not None and evaluation.input.key == candidate.target.key
    raise QuotaError(f"unknown candidate scope: {scope}")


class QuotaLedger:
    """Append-only evaluation and confirmed-conclusion ledger."""

    def __init__(self, kernel: QuotaKernel | None = None) -> None:
        self.kernel = kernel or QuotaKernel()
        self.evaluations: list[QuotaEvaluation] = []
        self.confirmed_conclusions: list[ConfirmedConclusion] = []
        self.reviews: list[CandidateReview] = []
        self._confirmed_index: dict[tuple[str, str], ConfirmedConclusion] = {}

    def evaluate(self, *args: Any, **kwargs: Any) -> QuotaEvaluation:
        evaluation = self.kernel.evaluate(*args, **kwargs)
        self.evaluations.append(evaluation)
        if evaluation.recovery.confirmed:
            self._confirm_recovery(evaluation)
        return evaluation

    def evaluate_group(
        self,
        requests: Iterable[QuotaInput | tuple[int, int] | Mapping[str, Any]],
    ) -> GroupEvaluation:
        group = self.kernel.evaluate_group(requests)
        self.evaluations.extend(group.evaluations)
        for evaluation in group.evaluations:
            if evaluation.recovery.confirmed:
                self._confirm_recovery(evaluation)
        return group

    def get_confirmed(
        self,
        value: QuotaInput | tuple[int, int] | Mapping[str, Any],
        name: str = RECOVERY_NAME,
    ) -> ConfirmedConclusion | None:
        quota_input = coerce_input(value)
        return self._confirmed_index.get((quota_input.fingerprint, name))

    def confirmed_for_remaining(self, remaining: int) -> tuple[ConfirmedConclusion, ...]:
        return tuple(
            conclusion
            for conclusion in self.confirmed_conclusions
            if natural_subtract(
                conclusion.input.capacity, conclusion.input.request
            )
            == remaining
        )

    def review_candidate(
        self,
        candidate: CandidateClaim,
        inputs: Iterable[QuotaInput | tuple[int, int] | Mapping[str, Any]],
    ) -> CandidateReview:
        review_id = f"review-{uuid.uuid4().hex[:12]}"
        checks: list[CandidateCheck] = []
        counterexamples: list[QuotaInput] = []
        selected_count = 0

        for raw_input in inputs:
            quota_input = coerce_input(raw_input)
            evaluation = self.evaluate(quota_input)
            in_scope = candidate_in_scope(candidate.scope, candidate, evaluation)
            if not in_scope:
                checks.append(
                    CandidateCheck(
                        input=quota_input,
                        evaluation_id=evaluation.evaluation_id,
                        in_scope=False,
                        equation_holds=evaluation.recovery.holds,
                        premise_satisfied=evaluation.recovery.premise_satisfied,
                        passes=False,
                        reason="input is outside the proposed scope",
                    )
                )
                continue

            selected_count += 1
            passes = evaluation.recovery.holds
            checks.append(
                CandidateCheck(
                    input=quota_input,
                    evaluation_id=evaluation.evaluation_id,
                    in_scope=True,
                    equation_holds=evaluation.recovery.holds,
                    premise_satisfied=evaluation.recovery.premise_satisfied,
                    passes=passes,
                    reason=(
                        "recovery equation and original premise are verified"
                        if passes
                        else "recovery equation fails under the widened scope"
                    ),
                )
            )
            if not passes:
                counterexamples.append(quota_input)

        if selected_count == 0:
            accepted = False
            reason = "candidate scope contains no evaluated inputs"
        elif counterexamples:
            accepted = False
            reason = (
                f"widened candidate rejected by {len(counterexamples)} counterexample(s); "
                "existing confirmed conclusions remain unchanged"
            )
        else:
            accepted = True
            reason = f"all {selected_count} in-scope evaluations satisfy the claim"

        review = CandidateReview(
            review_id=review_id,
            candidate=candidate,
            checks=tuple(checks),
            accepted=accepted,
            reason=reason,
            counterexamples=tuple(counterexamples),
        )
        self.reviews.append(review)
        return review

    def _confirm_recovery(self, evaluation: QuotaEvaluation) -> None:
        key = (evaluation.input.fingerprint, RECOVERY_NAME)
        if key in self._confirmed_index:
            return
        premise = next(
            condition
            for condition in evaluation.conditions
            if condition.key == "request_within_capacity"
        )
        conclusion = ConfirmedConclusion(
            conclusion_id=f"conclusion-{uuid.uuid4().hex[:12]}",
            name=RECOVERY_NAME,
            input=evaluation.input,
            evaluation_id=evaluation.evaluation_id,
            round_number=evaluation.round_number,
            premise=premise,
            statement=(
                "For this exact natural-number input, the verified conditional "
                "recovery conclusion is bound to request <= capacity."
            ),
            equation=evaluation.recovery,
            proof=evaluation.recovery.proof,
        )
        self.confirmed_conclusions.append(conclusion)
        self._confirmed_index[key] = conclusion
