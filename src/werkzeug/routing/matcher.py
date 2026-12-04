from __future__ import annotations

import re
import typing as t
from dataclasses import dataclass
from dataclasses import field

from .converters import ValidationError
from .exceptions import DuplicateRuleError
from .exceptions import NoMatch
from .exceptions import RequestAliasRedirect
from .exceptions import RequestPath
from .rules import Rule
from .rules import RulePart


class SlashRequired(Exception):
    def __init__(
        self,
        rule: Rule,
        values: list[str],
    ) -> None:
        super().__init__()
        self.rule = rule
        self.values = values


@dataclass
class State:
    """A representation of a rule state.

    This includes the *rules* that correspond to the state and the
    possible *static* and *dynamic* transitions to the next state.
    """

    dynamic: list[tuple[RulePart, State]] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    static: dict[str, State] = field(default_factory=dict)


@dataclass
class MatcherMatch:
    """The result of a diagnostic match.

    This is used by :meth:`StateMachineMatcher.match_detailed` so callers can
    inspect routing decisions without raising redirect exceptions.
    """

    kind: str
    rule: Rule | None = None
    values: dict[str, t.Any] = field(default_factory=dict)
    path_info: str | None = None
    valid_methods: set[str] = field(default_factory=set)
    websocket_mismatch: bool = False
    error: ValidationError | None = None


@dataclass
class _MatchContext:
    have_match_for: set[str] = field(default_factory=set)
    websocket_mismatch: bool = False


class StateMachineMatcher:
    def __init__(self, merge_slashes: bool) -> None:
        self._root = State()
        self.merge_slashes = merge_slashes

    def add(self, rule: Rule) -> None:
        state = self._root
        for part in rule._parts:
            if part.static:
                state.static.setdefault(part.content, State())
                state = state.static[part.content]
            else:
                for test_part, new_state in state.dynamic:
                    if test_part == part:
                        state = new_state
                        break
                else:
                    new_state = State()
                    state.dynamic.append((part, new_state))
                    state = new_state

        for existing in state.rules:
            if rule.is_duplicate(existing):
                raise DuplicateRuleError(existing, rule)

        state.rules.append(rule)

    def update(self) -> None:
        # For every state the dynamic transitions should be sorted by
        # the weight of the transition
        state = self._root

        def _update_state(state: State) -> None:
            state.dynamic.sort(key=lambda entry: entry[0].weight)
            for new_state in state.static.values():
                _update_state(new_state)
            for _, new_state in state.dynamic:
                _update_state(new_state)

        _update_state(state)

    def match(
        self, domain: str, path: str, method: str, websocket: bool
    ) -> tuple[Rule, t.MutableMapping[str, t.Any]]:
        result = self.match_detailed(domain, path, method, websocket)

        if result.kind in {"slash", "merge_slashes"}:
            raise RequestPath(result.path_info or path)

        if result.kind == "alias":
            assert result.rule is not None
            raise RequestAliasRedirect(result.values, result.rule.endpoint)

        if result.kind == "match":
            assert result.rule is not None
            return result.rule, result.values

        if result.error is not None:
            raise NoMatch(
                result.valid_methods, result.websocket_mismatch
            ) from result.error

        raise NoMatch(result.valid_methods, result.websocket_mismatch)

    def match_detailed(
        self, domain: str, path: str, method: str, websocket: bool
    ) -> MatcherMatch:
        """Match without raising routing exceptions or converting aliases.

        The returned object describes the rule that would be used, or the
        source rule and reason for a redirect or missing match.
        """
        context = _MatchContext()

        try:
            rv, context = self._match_path(
                domain, path, method, websocket, context
            )
        except SlashRequired as e:
            values, error = self._convert_values(e.rule, e.values)
            return MatcherMatch(
                "slash",
                e.rule,
                values,
                f"{path}/",
                context.have_match_for,
                context.websocket_mismatch,
                error,
            )

        if self.merge_slashes and rv is None:
            path = re.sub("/{2,}", "/", path)

            try:
                rv, context = self._match_path(
                    domain, path, method, websocket, context
                )
            except SlashRequired as e:
                values, error = self._convert_values(e.rule, e.values)
                return MatcherMatch(
                    "slash",
                    e.rule,
                    values,
                    f"{path}/",
                    context.have_match_for,
                    context.websocket_mismatch,
                    error,
                )

            if rv is None:
                return self._make_no_match(context)

            if rv[0].merge_slashes is False:
                return MatcherMatch(
                    "merge_slashes_disabled",
                    rv[0],
                    valid_methods=context.have_match_for,
                    websocket_mismatch=context.websocket_mismatch,
                )

            rule, raw_values = rv
            values, error = self._convert_values(rule, raw_values)
            return MatcherMatch(
                "merge_slashes",
                rule,
                values,
                path,
                context.have_match_for,
                context.websocket_mismatch,
                error,
            )

        if rv is None:
            return self._make_no_match(context)

        rule, raw_values = rv
        values, error = self._convert_values(rule, raw_values)

        if error is not None:
            return MatcherMatch(
                "validation_error",
                rule,
                values,
                valid_methods=context.have_match_for,
                websocket_mismatch=context.websocket_mismatch,
                error=error,
            )

        if rule.alias and rule.map.redirect_defaults:
            return MatcherMatch(
                "alias",
                rule,
                values,
                valid_methods=context.have_match_for,
                websocket_mismatch=context.websocket_mismatch,
            )

        return MatcherMatch(
            "match",
            rule,
            values,
            valid_methods=context.have_match_for,
            websocket_mismatch=context.websocket_mismatch,
        )

    def _make_no_match(self, context: _MatchContext) -> MatcherMatch:
        if context.have_match_for:
            kind = "method_not_allowed"
        elif context.websocket_mismatch:
            kind = "websocket_mismatch"
        else:
            kind = "not_found"

        return MatcherMatch(
            kind,
            valid_methods=context.have_match_for,
            websocket_mismatch=context.websocket_mismatch,
        )

    def _convert_values(
        self, rule: Rule, values: list[str]
    ) -> tuple[dict[str, t.Any], ValidationError | None]:
        result = {}

        for name, value in zip(rule._converters.keys(), values, strict=True):
            try:
                value = rule._converters[name].to_python(value)
            except ValidationError as e:
                return result, e

            result[str(name)] = value

        if rule.defaults:
            result.update(rule.defaults)

        return result, None

    def _match_path(
        self,
        domain: str,
        path: str,
        method: str,
        websocket: bool,
        context: _MatchContext,
    ) -> tuple[tuple[Rule, list[str]] | None, _MatchContext]:
        # To match to a rule we need to start at the root state and
        # try to follow the transitions until we find a match, or find
        # there is no transition to follow.

        have_match_for = context.have_match_for

        def _match(
            state: State, parts: list[str], values: list[str]
        ) -> tuple[Rule, list[str]] | None:
            # This function is meant to be called recursively, and will attempt
            # to match the head part to the state's transitions.
            nonlocal have_match_for

            # The base case is when all parts have been matched via
            # transitions. Hence if there is a rule with methods &
            # websocket that work return it and the dynamic values
            # extracted.
            if parts == []:
                for rule in state.rules:
                    if rule.methods is not None and method not in rule.methods:
                        have_match_for.update(rule.methods)
                    elif rule.websocket != websocket:
                        context.websocket_mismatch = True
                    else:
                        return rule, values

                # Test if there is a match with this path with a
                # trailing slash, if so raise an exception to report
                # that matching is possible with an additional slash
                if "" in state.static:
                    for rule in state.static[""].rules:
                        if websocket == rule.websocket and (
                            rule.methods is None or method in rule.methods
                        ):
                            if rule.strict_slashes:
                                raise SlashRequired(rule, values)
                            else:
                                return rule, values
                return None

            part = parts[0]
            # To match this part try the static transitions first
            if part in state.static:
                rv = _match(state.static[part], parts[1:], values)
                if rv is not None:
                    return rv
            # No match via the static transitions, so try the dynamic
            # ones.
            for test_part, new_state in state.dynamic:
                target = part
                remaining = parts[1:]
                # A final part indicates a transition that always
                # consumes the remaining parts i.e. transitions to a
                # final state.
                if test_part.final:
                    target = "/".join(parts)
                    remaining = []
                match = re.compile(test_part.content).match(target)
                if match is not None:
                    if test_part.suffixed:
                        # If a part_isolating=False part has a slash suffix, remove the
                        # suffix from the match and check for the slash redirect next.
                        suffix = match.groups()[-1]
                        if suffix == "/":
                            remaining = [""]

                    converter_groups = sorted(
                        (
                            item
                            for item in match.groupdict().items()
                            if item[0].startswith("__werkzeug_")
                        ),
                        key=lambda item: int(item[0][11:]),
                    )
                    groups = [item[1] for item in converter_groups]
                    rv = _match(new_state, remaining, values + groups)
                    if rv is not None:
                        return rv

            # If there is no match and the only part left is a
            # trailing slash ("") consider rules that aren't
            # strict-slashes as these should match if there is a final
            # slash part.
            if parts == [""]:
                for rule in state.rules:
                    if rule.strict_slashes:
                        continue
                    if rule.methods is not None and method not in rule.methods:
                        have_match_for.update(rule.methods)
                    elif rule.websocket != websocket:
                        context.websocket_mismatch = True
                    else:
                        return rule, values

            return None

        rv = _match(self._root, [domain, *path.split("/")], [])
        return rv, context
