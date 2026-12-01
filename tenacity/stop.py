# Copyright 2016–2021 Julien Danjou
# Copyright 2016 Joshua Harlow
# Copyright 2013-2014 Ray Holder
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
import abc
import collections.abc
import inspect
import threading
import typing

from tenacity import _utils
from tenacity._utils import override
from tenacity.retry import retry_base

if typing.TYPE_CHECKING:
    from tenacity import RetryCallState


class stop_base(abc.ABC):
    """Abstract base class for stop strategies."""

    @abc.abstractmethod
    def __call__(self, retry_state: "RetryCallState") -> bool:
        pass

    def __and__(self, other: "stop_base") -> "stop_all":
        return stop_all(self, other)

    def __or__(self, other: "stop_base") -> "stop_any":
        return stop_any(self, other)

    def observe(self, retry_state: "RetryCallState") -> None:
        """Record an outcome before the stop decision is evaluated.

        Most stop strategies do not need this hook.  Categorized strategies use
        it to count an outcome exactly once, even when a surrounding
        :class:`stop_any` or :class:`stop_all` would short-circuit before
        reaching them.
        """
        return

    def finish_observe(self, retry_state: "RetryCallState") -> None:
        """Finish recording the current outcome."""
        return


StopBaseT = stop_base | typing.Callable[["RetryCallState"], bool]


class stop_any(stop_base):
    """Stop if any of the stop condition is valid."""

    def __init__(self, *stops: stop_base) -> None:
        self.stops = stops

    @override
    def __call__(self, retry_state: "RetryCallState") -> bool:
        self.observe(retry_state)
        self.finish_observe(retry_state)
        return any(x(retry_state) for x in self.stops)

    @override
    def observe(self, retry_state: "RetryCallState") -> None:
        for stop in self.stops:
            observe = getattr(stop, "observe", None)
            if observe is not None:
                observe(retry_state)

    @override
    def finish_observe(self, retry_state: "RetryCallState") -> None:
        for stop in self.stops:
            finish_observe = getattr(stop, "finish_observe", None)
            if finish_observe is not None:
                finish_observe(retry_state)


class stop_all(stop_base):
    """Stop if all the stop conditions are valid."""

    def __init__(self, *stops: stop_base) -> None:
        self.stops = stops

    @override
    def __call__(self, retry_state: "RetryCallState") -> bool:
        self.observe(retry_state)
        self.finish_observe(retry_state)
        return all(x(retry_state) for x in self.stops)

    @override
    def observe(self, retry_state: "RetryCallState") -> None:
        for stop in self.stops:
            observe = getattr(stop, "observe", None)
            if observe is not None:
                observe(retry_state)

    @override
    def finish_observe(self, retry_state: "RetryCallState") -> None:
        for stop in self.stops:
            finish_observe = getattr(stop, "finish_observe", None)
            if finish_observe is not None:
                finish_observe(retry_state)


class _stop_never(stop_base):
    """Never stop."""

    @override
    def __call__(self, retry_state: "RetryCallState") -> bool:
        return False


stop_never = _stop_never()


_unset = object()
_CATEGORY_STATE_ATTR = "_category_stop_state"

_SPEC_KEYS = frozenset(
    {
        "name",
        "category",
        "max_attempt_number",
        "max_attempts",
        "max_count",
        "limit",
        "budget",
        "predicate",
        "retry",
        "when",
        "condition",
        "if_",
        "exception_types",
        "priority",
        "match",
    }
)


def _first_not_none(*values: typing.Any) -> typing.Any:
    for value in values:
        if value is not None:
            return value
    return None


def _get_category_state(retry_state: "RetryCallState") -> dict[str, typing.Any]:
    state = getattr(retry_state, _CATEGORY_STATE_ATTR, None)
    if state is None:
        state = {
            "occurrence": None,
            "candidates": {},
            "done": False,
            "winner": None,
            "order": 0,
            "counts": {},
            "limits": {},
            "matches": {},
            "rules": {},
            "assignments": [],
            "last_category": None,
            "exhausted": None,
        }
        setattr(retry_state, _CATEGORY_STATE_ATTR, state)
    return typing.cast("dict[str, typing.Any]", state)


def _occurrence_key(
    retry_state: "RetryCallState",
) -> tuple[int, int, float | None] | None:
    outcome = retry_state.outcome
    if outcome is None:
        return None
    return (retry_state.attempt_number, id(outcome), retry_state.outcome_timestamp)


def _prepare_occurrence(
    state: dict[str, typing.Any], occurrence: tuple[int, int, float | None]
) -> None:
    if state["occurrence"] != occurrence:
        state["occurrence"] = occurrence
        state["candidates"] = {}
        state["done"] = False
        state["winner"] = None


def _format_exception_types(exception_types: typing.Any) -> str:
    if isinstance(exception_types, tuple):
        return "|".join(
            item.__name__ if isinstance(item, type) else repr(item)
            for item in exception_types
        )
    if isinstance(exception_types, type):
        return exception_types.__name__
    return repr(exception_types)


def _infer_category_name(predicate: typing.Any) -> str:
    if predicate is None:
        return "any"
    if isinstance(predicate, type):
        return predicate.__name__
    if (
        isinstance(predicate, tuple)
        and predicate
        and all(isinstance(item, type) for item in predicate)
    ):
        return _format_exception_types(predicate)
    exception_types = getattr(predicate, "exception_types", None)
    if exception_types is not None:
        return _format_exception_types(exception_types)
    if hasattr(predicate, "predicate"):
        inner = predicate.predicate
        return f"result({getattr(inner, '__name__', 'predicate')})"
    return str(getattr(predicate, "__name__", type(predicate).__name__))


def _category_matches(predicate: typing.Any, retry_state: "RetryCallState") -> bool:
    outcome = retry_state.outcome
    if outcome is None:
        return False
    if predicate is None:
        return True
    if isinstance(predicate, type):
        return outcome.failed and isinstance(outcome.exception(), predicate)
    if (
        isinstance(predicate, tuple)
        and predicate
        and all(isinstance(item, type) for item in predicate)
    ):
        return outcome.failed and isinstance(outcome.exception(), predicate)
    if callable(predicate):
        return _call_category_predicate(predicate, retry_state)
    if outcome.failed:
        return outcome.exception() == predicate
    return outcome.result() == predicate


def _call_category_predicate(
    predicate: typing.Callable[..., typing.Any],
    retry_state: "RetryCallState",
) -> bool:
    outcome = retry_state.outcome
    if outcome is None:
        return False
    if isinstance(predicate, retry_base):
        return bool(predicate(retry_state))
    try:
        parameters = list(inspect.signature(predicate).parameters.values())
    except (TypeError, ValueError):
        return bool(predicate(retry_state))
    positional = [
        parameter
        for parameter in parameters
        if parameter.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
    ]
    if not positional:
        return bool(predicate())
    name = positional[0].name.lower()
    if name in {"exception", "exc", "e", "error", "err"}:
        if not outcome.failed:
            return False
        return bool(predicate(outcome.exception()))
    if name in {"result", "value", "val", "v", "r", "data"}:
        if outcome.failed:
            return False
        return bool(predicate(outcome.result()))
    return bool(predicate(retry_state))


class _CategoryRule:
    """One named category and its per-call attempt budget."""

    def __init__(
        self,
        name: str,
        max_attempt_number: int,
        predicate: typing.Any,
        *,
        priority: int = 0,
        match: str = "first",
    ) -> None:
        self.name = name
        self.max_attempt_number = max_attempt_number
        self.predicate = predicate
        self.priority = priority
        self.match = match

    @property
    def label(self) -> str:
        return f"{self.name}<={self.max_attempt_number}"

    def observe(self, retry_state: "RetryCallState") -> None:
        occurrence = _occurrence_key(retry_state)
        if occurrence is None:
            return
        state = _get_category_state(retry_state)
        _prepare_occurrence(state, occurrence)
        if state["done"] or id(self) in state["candidates"]:
            return
        state["order"] += 1
        state["candidates"][id(self)] = {
            "rule": self,
            "match": _category_matches(self.predicate, retry_state),
            "order": state["order"],
        }

    def finish_observe(self, retry_state: "RetryCallState") -> None:
        occurrence = _occurrence_key(retry_state)
        if occurrence is None:
            return
        state = _get_category_state(retry_state)
        if state["occurrence"] != occurrence or state["done"]:
            return

        candidates = sorted(
            state["candidates"].values(),
            key=lambda candidate: (candidate["rule"].priority, candidate["order"]),
        )
        matching = [candidate for candidate in candidates if candidate["match"]]
        winner = None
        if matching:
            winner = matching[-1] if self.match == "last" else matching[0]

        state["done"] = True
        state["winner"] = winner["rule"] if winner is not None else None
        if winner is None:
            return

        rule = typing.cast("_CategoryRule", winner["rule"])
        count = int(state["counts"].get(rule.name, 0)) + 1
        state["counts"][rule.name] = count
        state["limits"][rule.name] = rule.max_attempt_number
        state["matches"][rule.name] = count
        state["last_category"] = rule.name
        state["assignments"].append(
            {"attempt_number": retry_state.attempt_number, "category": rule.name}
        )

        retry_state.category_counts[rule.name] = count
        retry_state.category_limits[rule.name] = rule.max_attempt_number
        retry_state.category_matches[rule.name] = count
        retry_state.category_assignments.append(
            {"attempt_number": retry_state.attempt_number, "category": rule.name}
        )
        retry_state.last_category = rule.name

        rule_state = state["rules"].setdefault(
            rule.name,
            {
                "count": 0,
                "limit": rule.max_attempt_number,
                "exhausted": False,
            },
        )
        rule_state["count"] = count
        rule_state["limit"] = rule.max_attempt_number
        if count >= rule.max_attempt_number:
            rule_state["exhausted"] = True
            state["exhausted"] = rule.name
            retry_state.exhausted_category = rule.name

    def should_stop(self, retry_state: "RetryCallState") -> bool:
        occurrence = _occurrence_key(retry_state)
        if occurrence is None:
            return False
        self.observe(retry_state)
        self.finish_observe(retry_state)
        state = _get_category_state(retry_state)
        if state["winner"] is not self:
            return False
        should_stop = state["counts"].get(self.name, 0) >= self.max_attempt_number
        if should_stop:
            retry_state.category_stop_hit = True
        return should_stop


def _parse_category_spec(
    spec: typing.Any,
    *,
    name: str | None = None,
    limit: int | None = None,
    predicate: typing.Any = _unset,
    priority: int = 0,
    match: str = "first",
) -> _CategoryRule:
    if isinstance(spec, _CategoryRule):
        return spec

    if isinstance(spec, collections.abc.Mapping):
        data = dict(spec)
        candidate_name = data.pop("name", None)
        if name is None and isinstance(candidate_name, str):
            name = candidate_name
        category_value = data.pop("category", None)
        if name is None and isinstance(category_value, str):
            name = category_value
        elif category_value is not None and predicate is _unset:
            predicate = category_value
        if limit is None:
            limit = _first_not_none(
                data.pop("max_attempt_number", None),
                data.pop("max_attempts", None),
                data.pop("max_count", None),
                data.pop("limit", None),
                data.pop("budget", None),
            )
        if predicate is _unset:
            predicate = _first_not_none(
                data.pop("predicate", None),
                data.pop("retry", None),
                data.pop("when", None),
                data.pop("condition", None),
                data.pop("if_", None),
                data.pop("exception_types", None),
            )
            if predicate is None:
                predicate = _unset
        if "priority" in data:
            priority = int(data.pop("priority"))
        if "match" in data:
            match = str(data.pop("match"))
        if data:
            raise TypeError(f"unknown category options: {', '.join(sorted(data))}")
    elif isinstance(spec, (tuple, list)):
        items = list(spec)
        if limit is None:
            for index, item in enumerate(items):
                if isinstance(item, int) and not isinstance(item, bool):
                    limit = item
                    items.pop(index)
                    break
        if len(items) >= 2:
            for index, item in enumerate(items):
                if isinstance(item, str):
                    if name is None:
                        name = item
                    items.pop(index)
                    break
        elif name is None and items and isinstance(items[0], str):
            name = items.pop(0)
        if predicate is _unset:
            if len(items) == 1:
                predicate = items.pop(0)
            elif not items:
                predicate = None
            else:
                raise TypeError(
                    "a category needs one predicate, one limit and an optional name"
                )
        elif items:
            raise TypeError(
                "a category needs one predicate, one limit and an optional name"
            )
    elif limit is None and isinstance(spec, int) and not isinstance(spec, bool):
        limit = spec
    elif predicate is _unset:
        predicate = spec
    else:
        raise TypeError("a category needs one predicate and one limit")

    if limit is None:
        raise TypeError("a category needs a maximum attempt number")
    if predicate is _unset:
        predicate = None
    if name is None:
        name = _infer_category_name(predicate)
    if match not in {"first", "last"}:
        raise ValueError("match must be 'first' or 'last'")
    return _CategoryRule(
        str(name), int(limit), predicate, priority=priority, match=match
    )


def _is_single_spec_mapping(
    mapping: collections.abc.Mapping[typing.Any, typing.Any],
) -> bool:
    return bool(mapping) and all(key in _SPEC_KEYS for key in mapping)


def _parse_category_collection(
    spec: collections.abc.Mapping[typing.Any, typing.Any],
    *,
    match: str,
    start_priority: int,
) -> list[_CategoryRule]:
    rules: list[_CategoryRule] = []
    for index, (key, value) in enumerate(spec.items()):
        priority = start_priority + index
        if isinstance(key, str):
            rules.append(
                _parse_category_spec(value, name=key, priority=priority, match=match)
            )
        elif isinstance(value, int) and not isinstance(value, bool):
            rules.append(
                _CategoryRule(
                    _infer_category_name(key),
                    value,
                    key,
                    priority=priority,
                    match=match,
                )
            )
        elif isinstance(value, collections.abc.Mapping):
            rules.append(
                _parse_category_spec(
                    value,
                    name=_infer_category_name(key),
                    predicate=key,
                    priority=priority,
                    match=match,
                )
            )
        else:
            rule = _parse_category_spec(
                value, predicate=key, priority=priority, match=match
            )
            rules.append(rule)
    return rules


class stop_after_category(stop_base):
    """Stop after a configurable number of attempts in each outcome category.

    Categories are checked in declaration order by default.  Exactly one
    matching category owns an attempt, so a broad fallback that also matches an
    earlier category does not double-count it.  Pass ``match="last"`` to use the
    reverse order (the last matching category owns the attempt).

    A category can be a ``(name, predicate, limit)`` tuple, a
    ``(predicate, limit)`` tuple, or a mapping of category names to any of
    those forms.  ``predicate`` may be an existing retry rule such as
    ``retry_if_exception_type(OSError)`` or ``retry_if_result(...)``; a
    ``BaseException`` type/tuple; an ``(RetryCallState) -> bool`` callable; or a
    plain result value.

    Counts live on the :class:`~tenacity.RetryCallState`, never on the strategy
    object.  Reusing one strategy for several calls therefore starts every call
    with fresh counters.
    """

    def __init__(
        self,
        *categories: typing.Any,
        fallback: typing.Any = None,
        default: typing.Any = None,
        match: str = "first",
        predicate: typing.Any = None,
        retry: typing.Any = None,
        when: typing.Any = None,
        condition: typing.Any = None,
        if_: typing.Any = None,
        exception_types: type[BaseException]
        | tuple[type[BaseException], ...]
        | None = None,
        max_attempt_number: int | None = None,
        max_attempts: int | None = None,
        max_count: int | None = None,
        limit: int | None = None,
        budget: int | None = None,
        name: str | None = None,
        priority: int = 0,
    ) -> None:
        if match not in {"first", "last"}:
            raise ValueError("match must be 'first' or 'last'")

        classifier = _first_not_none(
            predicate, retry, when, condition, if_, exception_types
        )
        limit = _first_not_none(
            max_attempt_number, max_attempts, max_count, limit, budget
        )

        if (
            len(categories) == 1
            and isinstance(categories[0], list)
            and all(
                isinstance(item, (tuple, list, collections.abc.Mapping))
                for item in categories[0]
            )
        ):
            categories = tuple(categories[0])
        if (
            len(categories) >= 2
            and sum(
                isinstance(item, int) and not isinstance(item, bool)
                for item in categories
            )
            == 1
        ):
            categories = (categories,)
        if len(categories) == 1 and isinstance(categories[0], str) and name is None:
            name = categories[0]
            categories = ()
        if (
            len(categories) == 1
            and isinstance(categories[0], int)
            and not isinstance(categories[0], bool)
            and limit is None
        ):
            limit = categories[0]
            categories = ()
        if len(categories) == 1 and limit is not None and classifier is None:
            classifier = categories[0]
            categories = ()

        rules: list[_CategoryRule] = []
        if categories:
            if (
                len(categories) == 1
                and isinstance(categories[0], collections.abc.Mapping)
                and not _is_single_spec_mapping(categories[0])
            ):
                rules.extend(
                    _parse_category_collection(
                        categories[0],
                        match=match,
                        start_priority=priority,
                    )
                )
            else:
                for index, spec in enumerate(categories):
                    rules.append(
                        _parse_category_spec(
                            spec,
                            name=name if len(categories) == 1 else None,
                            priority=priority + index,
                            match=match,
                        )
                    )

        if classifier is not None or limit is not None:
            rules.append(
                _parse_category_spec(
                    (),
                    name=name,
                    limit=limit,
                    predicate=classifier,
                    priority=priority + len(rules),
                    match=match,
                )
            )

        fallback_spec = fallback if fallback is not None else default
        if fallback_spec is not None:
            fallback_rule = _parse_category_spec(
                fallback_spec,
                priority=priority + len(rules),
                match=match,
            )
            if fallback_rule.name == "any":
                fallback_rule.name = "fallback"
            rules.append(fallback_rule)

        if not rules:
            raise TypeError("stop_after_category requires at least one category")

        self._rules = tuple(rules)
        self.match = match
        self._local = threading.local()

    def __getstate__(self) -> dict[str, typing.Any]:
        return {key: value for key, value in self.__dict__.items() if key != "_local"}

    def __setstate__(self, state: dict[str, typing.Any]) -> None:
        self.__dict__.update(state)
        self._local = threading.local()

    @property
    def categories(self) -> tuple[tuple[str, int, typing.Any], ...]:
        return tuple(
            (rule.name, rule.max_attempt_number, rule.predicate) for rule in self._rules
        )

    @property
    def report(self) -> dict[str, typing.Any]:
        return typing.cast("dict[str, typing.Any]", getattr(self._local, "report", {}))

    def get_report(self, retry_state: "RetryCallState") -> dict[str, typing.Any]:
        return retry_state.category_report

    def _remember(self, retry_state: "RetryCallState") -> None:
        self._local.report = retry_state.category_report

    @override
    def observe(self, retry_state: "RetryCallState") -> None:
        for rule in self._rules:
            rule.observe(retry_state)

    @override
    def finish_observe(self, retry_state: "RetryCallState") -> None:
        for rule in self._rules:
            rule.finish_observe(retry_state)
        self._remember(retry_state)

    @override
    def __call__(self, retry_state: "RetryCallState") -> bool:
        self.observe(retry_state)
        self.finish_observe(retry_state)
        return any(rule.should_stop(retry_state) for rule in self._rules)


class _ResultPredicate:
    def __init__(self, predicate: typing.Callable[[typing.Any], bool]) -> None:
        self.predicate = predicate

    def __call__(self, retry_state: "RetryCallState") -> bool:
        outcome = retry_state.outcome
        if outcome is None or outcome.failed:
            return False
        return self.predicate(outcome.result())


def stop_after_exception(
    exception_types: type[BaseException] | tuple[type[BaseException], ...],
    max_attempt_number: int,
    *,
    name: str | None = None,
    priority: int = 0,
) -> stop_after_category:
    """Stop after ``max_attempt_number`` outcomes with one of these exceptions."""

    return stop_after_category(
        (
            name if name is not None else _format_exception_types(exception_types),
            exception_types,
            max_attempt_number,
        ),
        priority=priority,
    )


def stop_after_result(
    predicate: typing.Callable[[typing.Any], bool],
    max_attempt_number: int,
    *,
    name: str | None = None,
    priority: int = 0,
) -> stop_after_category:
    """Stop after ``max_attempt_number`` results matching ``predicate``."""

    return stop_after_category(
        (
            name
            if name is not None
            else _infer_category_name(_ResultPredicate(predicate)),
            _ResultPredicate(predicate),
            max_attempt_number,
        ),
        priority=priority,
    )


stop_after_categories = stop_after_category
stop_by_category = stop_after_category
stop_after_outcome_category = stop_after_category
stop_after_attempt_by = stop_after_category
stop_after_attempt_per_category = stop_after_category
stop_after_attempt_if = stop_after_category
stop_after_attempt_for = stop_after_category
stop_after_attempt_when = stop_after_category


class stop_when_event_set(stop_base):
    """Stop when the given event is set."""

    def __init__(self, event: "threading.Event") -> None:
        self.event = event

    @override
    def __call__(self, retry_state: "RetryCallState") -> bool:
        return self.event.is_set()


class stop_after_attempt(stop_base):
    """Stop when the previous attempt >= max_attempt.

    Passing an outcome predicate turns this into a categorized stop rule: only
    attempts whose outcome matches the predicate are counted.  The regular
    ``attempt_number`` keeps advancing for every real attempt.
    """

    def __init__(
        self,
        max_attempt_number: int,
        *,
        predicate: typing.Any = None,
        retry: typing.Any = None,
        when: typing.Any = None,
        condition: typing.Any = None,
        if_: typing.Any = None,
        exception_types: type[BaseException]
        | tuple[type[BaseException], ...]
        | None = None,
        category: typing.Any = None,
        name: str | None = None,
        priority: int = 0,
    ) -> None:
        self.max_attempt_number = max_attempt_number
        self._local = threading.local()
        classifier = _first_not_none(
            predicate, retry, when, condition, if_, exception_types
        )
        if (
            classifier is None
            and category is not None
            and not isinstance(category, str)
        ):
            classifier = category
        if isinstance(category, str):
            name = category if name is None else name
        self._category_rule: _CategoryRule | None
        if (
            classifier is not None
            or category is not None
            or predicate is not None
            or retry is not None
            or when is not None
        ):
            self._category_rule = _CategoryRule(
                name if name is not None else _infer_category_name(classifier),
                max_attempt_number,
                classifier,
                priority=priority,
            )
        else:
            self._category_rule = None

    def __getstate__(self) -> dict[str, typing.Any]:
        return {key: value for key, value in self.__dict__.items() if key != "_local"}

    def __setstate__(self, state: dict[str, typing.Any]) -> None:
        self.__dict__.update(state)
        self._local = threading.local()

    @override
    def __call__(self, retry_state: "RetryCallState") -> bool:
        if self._category_rule is not None:
            result = self._category_rule.should_stop(retry_state)
            self._local.report = retry_state.category_report
            return result
        return retry_state.attempt_number >= self.max_attempt_number

    @override
    def observe(self, retry_state: "RetryCallState") -> None:
        if self._category_rule is not None:
            self._category_rule.observe(retry_state)

    @override
    def finish_observe(self, retry_state: "RetryCallState") -> None:
        if self._category_rule is not None:
            self._category_rule.finish_observe(retry_state)
            self._local.report = retry_state.category_report

    @property
    def report(self) -> dict[str, typing.Any]:
        return typing.cast("dict[str, typing.Any]", getattr(self._local, "report", {}))

    @property
    def categories(self) -> tuple[tuple[str, int, typing.Any], ...]:
        if self._category_rule is None:
            return ()
        return (
            (
                self._category_rule.name,
                self._category_rule.max_attempt_number,
                self._category_rule.predicate,
            ),
        )

    def get_report(self, retry_state: "RetryCallState") -> dict[str, typing.Any]:
        return retry_state.category_report


class stop_after_delay(stop_base):
    """
    Stop when the time from the first attempt >= limit.

    Note: `max_delay` will be exceeded, so when used with a `wait`, the actual total delay will be greater
    than `max_delay` by some of the final sleep period before `max_delay` is exceeded.

    If you need stricter timing with waits, consider `stop_before_delay` instead.
    """

    def __init__(self, max_delay: _utils.time_unit_type) -> None:
        self.max_delay = _utils.to_seconds(max_delay)

    @override
    def __call__(self, retry_state: "RetryCallState") -> bool:
        if retry_state.seconds_since_start is None:
            raise RuntimeError("__call__() called but seconds_since_start is not set")
        return retry_state.seconds_since_start >= self.max_delay


class stop_before_delay(stop_base):
    """
    Stop right before the next attempt would take place after the time from the first attempt >= limit.

    Most useful when you are using with a `wait` function like wait_random_exponential, but need to make
    sure that the max_delay is not exceeded.
    """

    def __init__(self, max_delay: _utils.time_unit_type) -> None:
        self.max_delay = _utils.to_seconds(max_delay)

    @override
    def __call__(self, retry_state: "RetryCallState") -> bool:
        if retry_state.seconds_since_start is None:
            raise RuntimeError("__call__() called but seconds_since_start is not set")
        return (
            retry_state.seconds_since_start + retry_state.upcoming_sleep
            >= self.max_delay
        )
