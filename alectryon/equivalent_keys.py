"""Segmented category equivalence and exact original-key reports.

The report engine keeps two observations separate:

* ``category_only`` means that two keys belong to the same segment-specific
  category, so category-level counts or projections survive replacement even
  though the displayed original numbers differ.
* ``value_preserved`` means that the original scalar values (or the exact
  filtered output selected by a claim) are equal.
* ``insufficient_evidence`` means that the supplied rule or inputs do not decide
  the proposition.

Candidates whose premises contradict the concrete inputs receive
``unsatisfiable_premises``.  A candidate with satisfied premises and a false
conclusion receives ``counterexample``; the two states are never collapsed.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

SCHEMA_VERSION = "gsb.equivalent-keys.report/1"
COURSE_ENTRY_SCHEMA = "gsb.equivalent-keys.course-entry/1"
MAX_EVIDENCE_BYTES = 16 * 1024 * 1024
MAX_BENCHMARK_SECONDS = 12.0
MAX_WITNESS_ITEMS = 64
MAX_TEXT_CHARS = 4000

CATEGORY_ONLY = "category_only"
VALUE_PRESERVED = "value_preserved"
INSUFFICIENT_EVIDENCE = "insufficient_evidence"
UNSATISFIABLE_PREMISES = "unsatisfiable_premises"
COUNTEREXAMPLE = "counterexample"
ACCEPTED = "accepted"
REJECTED = "rejected"
DISTINCT_KEYS = "distinct_keys"
INVALID_DECLARATION = "invalid_declaration"

STATUS_LABELS_ZH: Dict[str, str] = {
    CATEGORY_ONLY: "只保住类别",
    VALUE_PRESERVED: "保住原值",
    INSUFFICIENT_EVIDENCE: "证据不足",
    UNSATISFIABLE_PREMISES: "前提不可满足",
    COUNTEREXAMPLE: "真实反例",
    ACCEPTED: "结论成立",
    REJECTED: "结论不成立",
    DISTINCT_KEYS: "类别和原值均不同",
    INVALID_DECLARATION: "声明无效",
}

_MISSING = object()


class EquivalentKeysError(ValueError):
    """Base class for malformed equivalent-key course material."""


def json_default(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return dataclasses.asdict(value)
    if isinstance(value, (set, tuple)):
        return list(value)
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Object is not JSON serializable: {type(value).__name__}")


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=json_default,
    )


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def short_digest(value: Any) -> str:
    return digest(value)[:12]


def render_json(value: Any, pretty: bool = False) -> str:
    if pretty:
        return json.dumps(
            value, ensure_ascii=False, indent=2, default=json_default
        )
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        default=json_default,
    )


def _integer(value: Any) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


@dataclasses.dataclass(frozen=True)
class CategoryClass:
    name: str
    match: Dict[str, Any]

    @classmethod
    def from_dict(cls, data: Any) -> "CategoryClass":
        if isinstance(data, CategoryClass):
            return data
        if not isinstance(data, dict):
            raise EquivalentKeysError("Category class must be an object")
        name = str(data.get("name") or data.get("category") or "category")
        match = data.get("match")
        if match is None:
            match = {
                key: value
                for key, value in data.items()
                if key not in {"name", "category", "description"}
            }
        if not isinstance(match, dict):
            raise EquivalentKeysError(f"Invalid matcher for category {name!r}")
        return cls(name=name, match=dict(match))

    def matches(self, value: Any) -> bool:
        match = self.match
        if "always" in match:
            return bool(match["always"])

        parity = match.get("parity")
        if parity is not None:
            number = _integer(value)
            if number is None:
                return False
            wanted_even = str(parity).lower() == "even"
            return (number % 2 == 0) == wanted_even

        if "equals" in match:
            return value == match["equals"]

        if "in" in match:
            return value in tuple(match["in"] or ())

        if "range" in match:
            bounds = match["range"]
            if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
                return False
            number = _integer(value)
            low, high = _integer(bounds[0]), _integer(bounds[1])
            return number is not None and low is not None and high is not None and low <= number <= high

        modulo = match.get("modulo")
        if isinstance(modulo, dict):
            number = _integer(value)
            divisor = _integer(modulo.get("divisor", modulo.get("modulus", 2)))
            remainder = _integer(modulo.get("remainder", 0))
            if number is None or divisor is None or remainder is None or divisor <= 0:
                return False
            return number % divisor == remainder

        return False

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "match": dict(self.match)}


@dataclasses.dataclass(frozen=True)
class CategoryRule:
    rule_id: str
    classes: Tuple[CategoryClass, ...] = ()
    version: str = "1"
    title: str = ""
    default_category: str = "other"
    identity: bool = False
    classifier: Optional[Callable[[Any], str]] = dataclasses.field(
        default=None, compare=False, repr=False
    )

    @classmethod
    def parity(cls, rule_id: str = "parity", version: str = "1") -> "CategoryRule":
        return cls(
            rule_id=rule_id,
            classes=(
                CategoryClass("even", {"parity": "even"}),
                CategoryClass("odd", {"parity": "odd"}),
            ),
            version=version,
            title="Parity",
        )

    @classmethod
    def from_dict(cls, data: Any) -> "CategoryRule":
        if isinstance(data, CategoryRule):
            return data
        if not isinstance(data, dict):
            raise EquivalentKeysError("Classification rule must be an object")

        rule_id = str(data.get("rule_id") or data.get("id") or "rule")
        version = str(data.get("version", "1"))
        kind = str(data.get("kind", "declarative"))
        if kind == "parity" and not data.get("classes"):
            return cls.parity(rule_id, version)
        if kind == "identity":
            return cls(
                rule_id=rule_id,
                version=version,
                title=str(data.get("title", "")),
                default_category="value",
                identity=True,
            )

        classes = tuple(CategoryClass.from_dict(item) for item in data.get("classes", ()))
        if not classes and kind == "modulo":
            divisor = int(data.get("modulus", data.get("divisor", 2)))
            remainder = int(data.get("remainder", 0))
            name = str(data.get("category_name") or f"residue_{remainder}")
            classes = (
                CategoryClass(
                    name,
                    {"modulo": {"divisor": divisor, "remainder": remainder}},
                ),
            )
        elif not classes and kind == "membership":
            classes = (
                CategoryClass(
                    str(data.get("category_name") or "member"),
                    {"in": list(data.get("members", ()))},
                ),
            )

        return cls(
            rule_id=rule_id,
            classes=classes,
            version=version,
            title=str(data.get("title", "")),
            default_category=str(data.get("default_category", "other")),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "version": self.version,
            "title": self.title,
            "kind": "identity" if self.identity else "declarative",
            "default_category": self.default_category,
            "classes": [item.to_dict() for item in self.classes],
        }

    def fingerprint(self) -> str:
        return digest(self.to_dict())

    def namespace(self) -> str:
        return f"{self.rule_id}@{self.version}:{self.fingerprint()[:12]}"

    def classify(self, value: Any) -> str:
        if self.classifier is not None:
            return str(self.classifier(value))
        if self.identity:
            return f"value:{canonical_json(value)}"
        for category_class in self.classes:
            if category_class.matches(value):
                return category_class.name
        return self.default_category

    def summary(self) -> Dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "version": self.version,
            "fingerprint": self.fingerprint(),
            "namespace": self.namespace(),
            "category_names": [item.name for item in self.classes],
            "default_category": self.default_category,
        }


@dataclasses.dataclass(frozen=True)
class Segment:
    segment_id: str
    rule: CategoryRule
    title: str = ""
    filter_category: Optional[str] = None

    def namespace(self) -> str:
        return f"{self.segment_id}/{self.rule.namespace()}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.segment_id,
            "title": self.title,
            "filter_category": self.filter_category,
            "namespace": self.namespace(),
            "rule": self.rule.summary(),
        }


@dataclasses.dataclass
class CourseMaterial:
    course_id: str
    segments: List[Segment]
    declarations: List[Dict[str, Any]]
    rules: Dict[str, CategoryRule]

    @classmethod
    def from_dict(cls, data: Any) -> "CourseMaterial":
        if isinstance(data, CourseMaterial):
            return data
        if not isinstance(data, dict):
            raise EquivalentKeysError("Course material must be a JSON object")
        if isinstance(data.get("course"), dict):
            data = data["course"]

        course_id = str(data.get("course_id") or data.get("id") or "course")
        raw_rules = data.get("rules", {}) or {}
        if not isinstance(raw_rules, dict):
            raise EquivalentKeysError("Course rules must be an object keyed by rule id")

        rules: Dict[str, CategoryRule] = {}
        for rule_id, raw_rule in raw_rules.items():
            rule_data = dict(raw_rule) if isinstance(raw_rule, dict) else {"kind": str(raw_rule)}
            rule_data.setdefault("rule_id", str(rule_id))
            rules[str(rule_id)] = CategoryRule.from_dict(rule_data)

        raw_segments = data.get("segments") or data.get("sections") or []
        if not isinstance(raw_segments, list):
            raise EquivalentKeysError("Course segments must be a list")

        segments: List[Segment] = []
        declarations: List[Dict[str, Any]] = []
        for position, raw_segment in enumerate(raw_segments):
            if not isinstance(raw_segment, dict):
                raise EquivalentKeysError(f"Segment {position + 1} must be an object")
            segment_id = str(
                raw_segment.get("id")
                or raw_segment.get("segment_id")
                or f"segment-{position + 1}"
            )
            raw_rule = raw_segment.get("rule", segment_id)
            if isinstance(raw_rule, str):
                if raw_rule not in rules:
                    raise EquivalentKeysError(
                        f"Segment {segment_id!r} references unknown rule {raw_rule!r}"
                    )
                rule = rules[raw_rule]
            else:
                rule_data = dict(raw_rule)
                rule_id = str(rule_data.get("rule_id") or f"rule-for-{segment_id}")
                rule_data["rule_id"] = rule_id
                rule = CategoryRule.from_dict(rule_data)
                rules[rule_id] = rule

            segment = Segment(
                segment_id=segment_id,
                rule=rule,
                title=str(raw_segment.get("title", "")),
                filter_category=(
                    None
                    if raw_segment.get("filter_category") is None
                    else str(raw_segment.get("filter_category"))
                ),
            )
            segments.append(segment)

            for position_in_segment, raw_declaration in enumerate(
                raw_segment.get("declarations", []) or []
            ):
                if not isinstance(raw_declaration, dict):
                    raise EquivalentKeysError(
                        f"Declaration {position_in_segment + 1} in segment {segment_id!r} is invalid"
                    )
                declaration = dict(raw_declaration)
                declaration.setdefault("segment_id", segment_id)
                declarations.append(declaration)

        for raw_declaration in data.get("declarations") or data.get("statements") or []:
            if not isinstance(raw_declaration, dict):
                raise EquivalentKeysError("Course declarations must be objects")
            declarations.append(dict(raw_declaration))

        if not segments:
            raw_rule = data.get("rule") or data.get("classification") or {"kind": "parity"}
            rule = (
                raw_rule
                if isinstance(raw_rule, CategoryRule)
                else CategoryRule.from_dict(
                    dict(raw_rule) if isinstance(raw_rule, dict) else {"kind": str(raw_rule)}
                )
            )
            if rule.rule_id not in rules:
                rules[rule.rule_id] = rule
            segments.append(
                Segment(
                    segment_id="default",
                    rule=rule,
                    filter_category=(
                        None
                        if data.get("filter_category") is None
                        else str(data.get("filter_category"))
                    ),
                )
            )

        return cls(
            course_id=course_id,
            segments=segments,
            declarations=declarations,
            rules=rules,
        )

    @property
    def segment_map(self) -> Dict[str, Segment]:
        return {segment.segment_id: segment for segment in self.segments}

    @property
    def default_segment(self) -> Segment:
        return self.segments[0]

    def segment_for(self, segment_id: Optional[str]) -> Optional[Segment]:
        if segment_id is None:
            return self.default_segment
        return self.segment_map.get(str(segment_id))


@dataclasses.dataclass
class Conclusion:
    conclusion_id: str
    course_id: str
    segment_id: str
    segment_namespace: str
    rule_id: str
    rule_version: str
    rule_fingerprint: str
    declaration_id: str
    kind: str
    status: str
    claim: Dict[str, Any]
    evidence: Dict[str, Any] = dataclasses.field(default_factory=dict)
    raw_values: Dict[str, Any] = dataclasses.field(default_factory=dict)
    sequence: int = 0

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Conclusion":
        return cls(
            conclusion_id=str(data["conclusion_id"]),
            course_id=str(data.get("course_id", "")),
            segment_id=str(data.get("segment_id", "")),
            segment_namespace=str(data.get("segment_namespace", "")),
            rule_id=str(data.get("rule_id", "")),
            rule_version=str(data.get("rule_version", "1")),
            rule_fingerprint=str(data.get("rule_fingerprint", "")),
            declaration_id=str(data.get("declaration_id", "")),
            kind=str(data.get("kind", "claim")),
            status=str(data.get("status", ACCEPTED)),
            claim=dict(data.get("claim", {})),
            evidence=dict(data.get("evidence", {})),
            raw_values=dict(data.get("raw_values", {})),
            sequence=int(data.get("sequence", 0) or 0),
        )

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


class ConclusionLedger:
    """Append-only accepted conclusions that can be handed to another exercise."""

    def __init__(self, conclusions: Optional[Sequence[Conclusion]] = None):
        self._conclusions: List[Conclusion] = []
        self._ids: set[str] = set()
        for conclusion in conclusions or ():
            self.add(conclusion)

    @classmethod
    def from_entry(cls, entry: Any) -> "ConclusionLedger":
        if entry is None:
            return cls()
        if isinstance(entry, Conclusion):
            return cls([entry])
        if isinstance(entry, ConclusionLedger):
            return cls(entry._conclusions)
        if isinstance(entry, dict):
            if "conclusions" in entry:
                items = entry["conclusions"]
            elif entry.get("schema") == COURSE_ENTRY_SCHEMA:
                items = []
            else:
                items = [entry]
        elif isinstance(entry, list):
            items = entry
        else:
            raise EquivalentKeysError("Course entry must be a JSON object or list")
        if not isinstance(items, list):
            raise EquivalentKeysError("Course entry conclusions must be a list")
        return cls(Conclusion.from_dict(item) for item in items)

    def add(self, conclusion: Conclusion) -> Conclusion:
        if conclusion.conclusion_id in self._ids:
            return next(
                item for item in self._conclusions if item.conclusion_id == conclusion.conclusion_id
            )
        self._ids.add(conclusion.conclusion_id)
        if not conclusion.sequence:
            conclusion.sequence = len(self._conclusions) + 1
        self._conclusions.append(conclusion)
        return conclusion

    def accept(
        self,
        *,
        course_id: str,
        segment: Segment,
        declaration_id: str,
        declaration_index: int,
        kind: str,
        claim: Dict[str, Any],
        evidence: Dict[str, Any],
        raw_values: Optional[Dict[str, Any]] = None,
    ) -> Conclusion:
        conclusion_id = "ck_" + short_digest(
            [
                course_id,
                segment.namespace(),
                declaration_id,
                declaration_index,
                kind,
                claim,
            ]
        )
        conclusion = Conclusion(
            conclusion_id=conclusion_id,
            course_id=course_id,
            segment_id=segment.segment_id,
            segment_namespace=segment.namespace(),
            rule_id=segment.rule.rule_id,
            rule_version=segment.rule.version,
            rule_fingerprint=segment.rule.fingerprint(),
            declaration_id=declaration_id,
            kind=kind,
            status=VALUE_PRESERVED if kind in {"same_value", "filter_output_equal"} else CATEGORY_ONLY,
            claim=claim,
            evidence=evidence,
            raw_values=dict(raw_values or {}),
        )
        return self.add(conclusion)

    def export(self) -> Dict[str, Any]:
        return {
            "schema": COURSE_ENTRY_SCHEMA,
            "conclusion_count": len(self._conclusions),
            "conclusions": [item.to_dict() for item in self._conclusions],
        }

    def for_segment(self, segment_id: str) -> List[Conclusion]:
        return [item for item in self._conclusions if item.segment_id == segment_id]

    def __len__(self) -> int:
        return len(self._conclusions)

    def __iter__(self):
        return iter(self._conclusions)


def _value(data: Mapping[str, Any], *keys: str, default: Any = _MISSING) -> Any:
    for key in keys:
        if key in data:
            return data[key]
    return default


def evaluate_pair(rule: CategoryRule, left: Any, right: Any) -> Dict[str, Any]:
    left_known = left is not _MISSING
    right_known = right is not _MISSING
    left_category = rule.classify(left) if left_known else None
    right_category = rule.classify(right) if right_known else None
    category_equal: Optional[bool] = (
        left_category == right_category if left_known and right_known else None
    )
    value_equal: Optional[bool] = left == right if left_known and right_known else None

    if value_equal is True:
        observation_class = VALUE_PRESERVED
    elif category_equal is True and value_equal is False:
        observation_class = CATEGORY_ONLY
    elif category_equal is False and value_equal is False:
        observation_class = DISTINCT_KEYS
    else:
        observation_class = INSUFFICIENT_EVIDENCE

    propositions = [
        {
            "kind": "same_category",
            "verdict": category_equal,
            "supported": category_equal is True,
            "detail": {
                "left": left if left_known else None,
                "right": right if right_known else None,
                "left_category": left_category,
                "right_category": right_category,
            },
        },
        {
            "kind": "same_value",
            "verdict": value_equal,
            "supported": value_equal is True,
            "detail": {
                "left": left if left_known else None,
                "right": right if right_known else None,
            },
        },
    ]
    return {
        "observation_class": observation_class,
        "category_equal": category_equal,
        "value_equal": value_equal,
        "left_category": left_category,
        "right_category": right_category,
        "propositions": propositions,
    }


def _first_difference(before: Sequence[Any], after: Sequence[Any]) -> Optional[Dict[str, Any]]:
    for index, (left, right) in enumerate(zip(before, after)):
        if left != right:
            return {"index": index, "before": left, "after": right}
    if len(before) != len(after):
        index = min(len(before), len(after))
        return {
            "index": index,
            "before": before[index] if index < len(before) else None,
            "after": after[index] if index < len(after) else None,
            "length_change": len(after) - len(before),
        }
    return None


def compare_filter_lists(
    rule: CategoryRule,
    before: Sequence[Any],
    after: Sequence[Any],
    retain_category: Optional[str],
) -> Dict[str, Any]:
    before_list = list(before)
    after_list = list(after)

    def retained(values: Sequence[Any]) -> List[Any]:
        if retain_category is None:
            return list(values)
        return [value for value in values if rule.classify(value) == retain_category]

    before_filtered = retained(before_list)
    after_filtered = retained(after_list)
    before_category_view = [rule.classify(value) for value in before_list]
    after_category_view = [rule.classify(value) for value in after_list]
    before_retained_categories = [rule.classify(value) for value in before_filtered]
    after_retained_categories = [rule.classify(value) for value in after_filtered]

    count_preserved = len(before_filtered) == len(after_filtered)
    category_signature_preserved = before_category_view == after_category_view
    retained_category_signature_preserved = (
        before_retained_categories == after_retained_categories
    )
    output_values_equal = before_filtered == after_filtered
    source_values_equal = before_list == after_list

    if output_values_equal:
        observation_class = VALUE_PRESERVED
    elif count_preserved and (
        category_signature_preserved or retained_category_signature_preserved
    ):
        observation_class = CATEGORY_ONLY
    elif not count_preserved or not category_signature_preserved:
        observation_class = COUNTEREXAMPLE
    else:
        observation_class = INSUFFICIENT_EVIDENCE

    return {
        "observation_class": observation_class,
        "retain_category": retain_category,
        "before": before_list,
        "after": after_list,
        "before_filtered": before_filtered,
        "after_filtered": after_filtered,
        "before_category_view": before_category_view,
        "after_category_view": after_category_view,
        "before_retained_categories": before_retained_categories,
        "after_retained_categories": after_retained_categories,
        "count_before": len(before_filtered),
        "count_after": len(after_filtered),
        "count_preserved": count_preserved,
        "category_signature_preserved": category_signature_preserved,
        "retained_category_signature_preserved": retained_category_signature_preserved,
        "output_values_equal": output_values_equal,
        "source_values_equal": source_values_equal,
        "first_output_difference": _first_difference(before_filtered, after_filtered),
        "first_source_difference": _first_difference(before_list, after_list),
    }


def _pair_operands(predicate: Mapping[str, Any]) -> Tuple[Any, Any]:
    left = _value(predicate, "left", "a", "x", "key", "before_key", default=_MISSING)
    right = _value(predicate, "right", "b", "y", "other", "after_key", default=_MISSING)
    return left, right


def _list_pair(predicate: Mapping[str, Any]) -> Optional[Tuple[Any, Any]]:
    before = _value(
        predicate,
        "before",
        "source",
        "source_list",
        "left_list",
        "before_list",
    )
    after = _value(
        predicate,
        "after",
        "target",
        "target_list",
        "right_list",
        "after_list",
    )
    if before is not _MISSING and after is not _MISSING:
        return before, after
    if "list" in predicate and "replacement" in predicate:
        source = predicate["list"]
        replacement = predicate["replacement"] or {}
        old = replacement.get("old", replacement.get("from"))
        new = replacement.get("new", replacement.get("to"))
        result = list(source)
        occurrence = replacement.get("occurrence")
        if isinstance(occurrence, int):
            if 0 <= occurrence < len(result):
                result[occurrence] = new
        elif replacement.get("all", True):
            result = [new if value == old else value for value in result]
        else:
            for index, value in enumerate(result):
                if value == old:
                    result[index] = new
                    break
        return source, result
    return None


def evaluate_predicate(
    predicate: Mapping[str, Any], segment: Segment
) -> Tuple[Optional[bool], Dict[str, Any]]:
    kind = str(predicate.get("kind") or predicate.get("type") or "claim")
    rule = segment.rule

    if kind in {"same_category", "category_equivalence", "same_class"}:
        left, right = _pair_operands(predicate)
        observation = evaluate_pair(rule, left, right)
        return observation["category_equal"], observation

    if kind in {"same_value", "value_equality", "same_original_key", "exact_key"}:
        left, right = _pair_operands(predicate)
        observation = evaluate_pair(rule, left, right)
        return observation["value_equal"], observation

    list_pair = _list_pair(predicate)
    if list_pair is not None:
        before, after = list_pair
        retain_category = predicate.get("retain_category", segment.filter_category)
        comparison = compare_filter_lists(rule, before, after, retain_category)
        if kind in {"filter_count_preserved", "count_preserved"}:
            return comparison["count_preserved"], comparison
        if kind in {
            "filter_category_signature_preserved",
            "category_sequence_preserved",
            "category_preserved",
        }:
            return comparison["category_signature_preserved"], comparison
        if kind in {"filter_output_equal", "filtered_values_equal", "output_preserved"}:
            return comparison["output_values_equal"], comparison
        if kind in {"source_values_equal", "original_values_equal"}:
            return comparison["source_values_equal"], comparison
        if kind in {"filter_replacement", "filter_equivalence", "list_replacement"}:
            if comparison["observation_class"] == INSUFFICIENT_EVIDENCE:
                return None, comparison
            return comparison["observation_class"] != COUNTEREXAMPLE, comparison

    if kind in {"always_true", "true"}:
        return True, {"kind": kind}
    if kind in {"always_false", "false"}:
        return False, {"kind": kind}

    return None, {"reason": "unknown_or_underconstrained_predicate", "kind": kind}


def _result(
    *,
    order: int,
    declaration_id: str,
    segment_id: Optional[str],
    status: str,
    summary: str,
    propositions: Optional[Sequence[Dict[str, Any]]] = None,
    evidence: Optional[Dict[str, Any]] = None,
    accepted_conclusion: Optional[Dict[str, Any]] = None,
    error: Optional[str] = None,
    started: float,
) -> Dict[str, Any]:
    return {
        "order": order,
        "id": declaration_id,
        "segment_id": segment_id,
        "status": status,
        "label_zh": STATUS_LABELS_ZH.get(status, status),
        "summary": summary,
        "propositions": list(propositions or ()),
        "evidence": evidence or {},
        "accepted_conclusion": accepted_conclusion,
        "error": error,
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
    }


def _accepted_status(kind: str, detail: Mapping[str, Any]) -> str:
    if kind in {"same_value", "value_equality", "same_original_key", "exact_key"}:
        return VALUE_PRESERVED
    if kind in {"filter_output_equal", "filtered_values_equal", "output_preserved", "source_values_equal"}:
        return VALUE_PRESERVED if detail.get("output_values_equal", detail.get("source_values_equal")) else CATEGORY_ONLY
    observation_class = detail.get("observation_class")
    if observation_class in {CATEGORY_ONLY, VALUE_PRESERVED}:
        return str(observation_class)
    if kind in {"same_category", "category_equivalence", "same_class", "filter_count_preserved", "category_sequence_preserved", "category_preserved"}:
        return CATEGORY_ONLY
    return ACCEPTED


def _raw_values_from_detail(detail: Mapping[str, Any]) -> Dict[str, Any]:
    raw_values: Dict[str, Any] = {}
    if "left" in detail or "right" in detail:
        raw_values["left"] = detail.get("left")
        raw_values["right"] = detail.get("right")
    if "before" in detail or "after" in detail:
        raw_values["before"] = detail.get("before")
        raw_values["after"] = detail.get("after")
    return raw_values


def _evaluate_candidate(
    declaration: Mapping[str, Any],
    *,
    order: int,
    declaration_id: str,
    segment: Segment,
    material: CourseMaterial,
    ledger: ConclusionLedger,
    started: float,
) -> Dict[str, Any]:
    raw_premises = declaration.get("premises")
    if raw_premises is None and declaration.get("premise") is not None:
        raw_premises = [declaration["premise"]]
    if raw_premises is None:
        raw_premises = []
    if isinstance(raw_premises, dict):
        raw_premises = [raw_premises]
    if not isinstance(raw_premises, list):
        raise EquivalentKeysError("Candidate premises must be a list")

    premise_evaluations: List[Dict[str, Any]] = []
    false_premises: List[Dict[str, Any]] = []
    unknown_premise = False
    for index, premise in enumerate(raw_premises):
        if not isinstance(premise, dict):
            raise EquivalentKeysError("Each candidate premise must be an object")
        verdict, detail = evaluate_predicate(premise, segment)
        evaluation = {
            "role": "premise",
            "index": index,
            "kind": premise.get("kind") or premise.get("type") or "claim",
            "verdict": verdict,
            "supported": verdict is True,
            "detail": detail,
        }
        premise_evaluations.append(evaluation)
        if verdict is False:
            false_premises.append(evaluation)
        if verdict is None:
            unknown_premise = True

    conclusion = declaration.get("conclusion")
    if conclusion is None:
        conclusion = {
            key: value
            for key, value in declaration.items()
            if key
            not in {
                "id",
                "declaration_id",
                "segment_id",
                "section_id",
                "segment",
                "kind",
                "premises",
                "premise",
            }
        }
    if isinstance(conclusion, str):
        conclusion = {"kind": conclusion}
    if not isinstance(conclusion, dict):
        raise EquivalentKeysError("Candidate conclusion must be an object or kind string")

    conclusion_verdict, conclusion_detail = evaluate_predicate(conclusion, segment)
    conclusion_evaluation = {
        "role": "conclusion",
        "kind": conclusion.get("kind") or conclusion.get("type") or "claim",
        "verdict": conclusion_verdict,
        "supported": conclusion_verdict is True,
        "detail": conclusion_detail,
    }
    propositions = [*premise_evaluations, conclusion_evaluation]
    evidence = {
        "rule": segment.rule.summary(),
        "segment_namespace": segment.namespace(),
        "premises": premise_evaluations,
        "conclusion": conclusion_evaluation,
    }

    if false_premises:
        evidence["unsatisfiable_premises"] = false_premises
        return _result(
            order=order,
            declaration_id=declaration_id,
            segment_id=segment.segment_id,
            status=UNSATISFIABLE_PREMISES,
            summary="Candidate premises are false for the supplied segment inputs",
            propositions=propositions,
            evidence=evidence,
            started=started,
        )

    if unknown_premise or conclusion_verdict is None:
        return _result(
            order=order,
            declaration_id=declaration_id,
            segment_id=segment.segment_id,
            status=INSUFFICIENT_EVIDENCE,
            summary="A premise or conclusion cannot be decided from the supplied rule and inputs",
            propositions=propositions,
            evidence=evidence,
            started=started,
        )

    if conclusion_verdict is False:
        evidence["counterexample"] = conclusion_detail
        return _result(
            order=order,
            declaration_id=declaration_id,
            segment_id=segment.segment_id,
            status=COUNTEREXAMPLE,
            summary="All premises hold, but the conclusion has a concrete counterexample",
            propositions=propositions,
            evidence=evidence,
            started=started,
        )

    kind = str(conclusion.get("kind") or conclusion.get("type") or "claim")
    status = _accepted_status(kind, conclusion_detail)
    accepted = ledger.accept(
        course_id=material.course_id,
        segment=segment,
        declaration_id=declaration_id,
        declaration_index=order,
        kind=kind,
        claim=conclusion,
        evidence=conclusion_detail,
        raw_values=_raw_values_from_detail(conclusion_detail),
    )
    return _result(
        order=order,
        declaration_id=declaration_id,
        segment_id=segment.segment_id,
        status=status,
        summary="Candidate conclusion is accepted with independently computed category/value strength",
        propositions=propositions,
        evidence=evidence,
        accepted_conclusion=accepted.to_dict(),
        started=started,
    )


def _pair_declaration(
    declaration: Mapping[str, Any],
    *,
    order: int,
    declaration_id: str,
    segment: Segment,
    material: CourseMaterial,
    ledger: ConclusionLedger,
    started: float,
) -> Dict[str, Any]:
    left, right = _pair_operands(declaration)
    observation = evaluate_pair(segment.rule, left, right)
    requested = str(
        declaration.get("claim")
        or declaration.get("query")
        or declaration.get("requested")
        or "both"
    )

    if requested in {"category", "same_category", "category_equivalence"}:
        if observation["category_equal"] is None:
            status = INSUFFICIENT_EVIDENCE
        elif observation["category_equal"]:
            status = observation["observation_class"]
        else:
            status = COUNTEREXAMPLE
        conclusion_kind = "same_category"
    elif requested in {"value", "same_value", "value_equality"}:
        if observation["value_equal"] is None:
            status = INSUFFICIENT_EVIDENCE
        elif observation["value_equal"]:
            status = VALUE_PRESERVED
        else:
            status = COUNTEREXAMPLE
        conclusion_kind = "same_value"
    else:
        status = observation["observation_class"]
        conclusion_kind = (
            "same_value" if observation["value_equal"] else "same_category"
        )

    accepted = None
    if status in {CATEGORY_ONLY, VALUE_PRESERVED, ACCEPTED}:
        claim = {
            "kind": conclusion_kind,
            "left": left if left is not _MISSING else None,
            "right": right if right is not _MISSING else None,
        }
        accepted_conclusion = ledger.accept(
            course_id=material.course_id,
            segment=segment,
            declaration_id=declaration_id,
            declaration_index=order,
            kind=conclusion_kind,
            claim=claim,
            evidence=observation,
            raw_values={"left": claim["left"], "right": claim["right"]},
        )
        accepted = accepted_conclusion.to_dict()

    return _result(
        order=order,
        declaration_id=declaration_id,
        segment_id=segment.segment_id,
        status=status,
        summary=(
            "Category and original-value propositions were evaluated independently"
        ),
        propositions=observation["propositions"],
        evidence={"rule": segment.rule.summary(), "observation": observation},
        accepted_conclusion=accepted,
        started=started,
    )


def _filter_declaration(
    declaration: Mapping[str, Any],
    *,
    order: int,
    declaration_id: str,
    segment: Segment,
    material: CourseMaterial,
    ledger: ConclusionLedger,
    started: float,
) -> Dict[str, Any]:
    list_pair = _list_pair(declaration)
    if list_pair is None:
        raise EquivalentKeysError("Filter declaration requires before/after lists")
    before, after = list_pair
    retain_category = declaration.get("retain_category", segment.filter_category)
    comparison = compare_filter_lists(segment.rule, before, after, retain_category)
    requested = str(
        declaration.get("claim")
        or declaration.get("query")
        or declaration.get("requested")
        or "replacement"
    )

    proposition_specs = [
        ("filter_count_preserved", comparison["count_preserved"]),
        (
            "filter_category_signature_preserved",
            comparison["category_signature_preserved"],
        ),
        ("filter_output_equal", comparison["output_values_equal"]),
        ("source_values_equal", comparison["source_values_equal"]),
    ]
    propositions = [
        {"kind": kind, "verdict": verdict, "supported": verdict, "detail": comparison}
        for kind, verdict in proposition_specs
    ]

    if requested in {"count", "filter_count_preserved"}:
        status = CATEGORY_ONLY if comparison["count_preserved"] else COUNTEREXAMPLE
        conclusion_kind = "filter_count_preserved"
    elif requested in {"category", "category_signature"}:
        status = (
            CATEGORY_ONLY
            if comparison["category_signature_preserved"]
            else COUNTEREXAMPLE
        )
        conclusion_kind = "filter_category_signature_preserved"
    elif requested in {"output", "filter_output_equal", "value"}:
        status = (
            VALUE_PRESERVED if comparison["output_values_equal"] else COUNTEREXAMPLE
        )
        conclusion_kind = "filter_output_equal"
    elif requested in {"source", "source_values_equal"}:
        status = (
            VALUE_PRESERVED if comparison["source_values_equal"] else COUNTEREXAMPLE
        )
        conclusion_kind = "source_values_equal"
    else:
        status = comparison["observation_class"]
        conclusion_kind = (
            "filter_output_equal"
            if comparison["output_values_equal"]
            else "filter_category_signature_preserved"
        )

    accepted = None
    if status in {CATEGORY_ONLY, VALUE_PRESERVED, ACCEPTED}:
        claim = {
            "kind": conclusion_kind,
            "before": comparison["before"],
            "after": comparison["after"],
            "retain_category": retain_category,
        }
        accepted_conclusion = ledger.accept(
            course_id=material.course_id,
            segment=segment,
            declaration_id=declaration_id,
            declaration_index=order,
            kind=conclusion_kind,
            claim=claim,
            evidence=comparison,
            raw_values={
                "before": comparison["before"],
                "after": comparison["after"],
                "before_filtered": comparison["before_filtered"],
                "after_filtered": comparison["after_filtered"],
            },
        )
        accepted = accepted_conclusion.to_dict()

    return _result(
        order=order,
        declaration_id=declaration_id,
        segment_id=segment.segment_id,
        status=status,
        summary="Filter count, category signature, actual output, and source identity were checked separately",
        propositions=propositions,
        evidence={"rule": segment.rule.summary(), "comparison": comparison},
        accepted_conclusion=accepted,
        started=started,
    )


def _generic_declaration(
    declaration: Mapping[str, Any],
    *,
    order: int,
    declaration_id: str,
    segment: Segment,
    material: CourseMaterial,
    ledger: ConclusionLedger,
    started: float,
) -> Dict[str, Any]:
    verdict, detail = evaluate_predicate(declaration, segment)
    kind = str(declaration.get("kind") or declaration.get("type") or "claim")
    if verdict is None:
        status = INSUFFICIENT_EVIDENCE
    elif verdict is False:
        status = COUNTEREXAMPLE
    else:
        status = _accepted_status(kind, detail)

    accepted = None
    if status in {CATEGORY_ONLY, VALUE_PRESERVED, ACCEPTED}:
        accepted_conclusion = ledger.accept(
            course_id=material.course_id,
            segment=segment,
            declaration_id=declaration_id,
            declaration_index=order,
            kind=kind,
            claim=dict(declaration),
            evidence=detail,
            raw_values=_raw_values_from_detail(detail),
        )
        accepted = accepted_conclusion.to_dict()

    return _result(
        order=order,
        declaration_id=declaration_id,
        segment_id=segment.segment_id,
        status=status,
        summary="Declarative proposition evaluated against its segment rule",
        propositions=[{"kind": kind, "verdict": verdict, "supported": verdict is True, "detail": detail}],
        evidence={"rule": segment.rule.summary(), "detail": detail},
        accepted_conclusion=accepted,
        started=started,
    )


def evaluate_declaration(
    declaration: Dict[str, Any],
    order: int,
    material: CourseMaterial,
    ledger: ConclusionLedger,
) -> Dict[str, Any]:
    started = time.perf_counter()
    declaration_id = str(
        declaration.get("id")
        or declaration.get("declaration_id")
        or f"declaration-{order + 1:03d}"
    )
    segment_id = declaration.get("segment_id") or declaration.get("section_id") or declaration.get("segment")
    segment = material.segment_for(None if segment_id is None else str(segment_id))
    if segment is None:
        return _result(
            order=order,
            declaration_id=declaration_id,
            segment_id=str(segment_id) if segment_id is not None else None,
            status=INVALID_DECLARATION,
            summary=f"Unknown segment {segment_id!r}",
            error="unknown_segment",
            started=started,
        )

    try:
        if "premises" in declaration or "conclusion" in declaration or declaration.get("kind") == "candidate":
            return _evaluate_candidate(
                declaration,
                order=order,
                declaration_id=declaration_id,
                segment=segment,
                material=material,
                ledger=ledger,
                started=started,
            )
        if _list_pair(declaration) is not None and (
            "before" in declaration
            or "after" in declaration
            or "source" in declaration
            or "target" in declaration
            or "replacement" in declaration
        ):
            return _filter_declaration(
                declaration,
                order=order,
                declaration_id=declaration_id,
                segment=segment,
                material=material,
                ledger=ledger,
                started=started,
            )
        if _pair_operands(declaration)[0] is not _MISSING:
            return _pair_declaration(
                declaration,
                order=order,
                declaration_id=declaration_id,
                segment=segment,
                material=material,
                ledger=ledger,
                started=started,
            )
        return _generic_declaration(
            declaration,
            order=order,
            declaration_id=declaration_id,
            segment=segment,
            material=material,
            ledger=ledger,
            started=started,
        )
    except (EquivalentKeysError, KeyError, TypeError, ValueError) as exc:
        return _result(
            order=order,
            declaration_id=declaration_id,
            segment_id=segment.segment_id,
            status=INVALID_DECLARATION,
            summary="Declaration could not be evaluated",
            error=f"{type(exc).__name__}: {exc}",
            started=started,
        )


def _prune_value(value: Any) -> Any:
    if isinstance(value, dict):
        pruned: Dict[str, Any] = {}
        for key, item in value.items():
            if key in {"stdout", "stderr", "stdout_tail", "stderr_tail", "log", "source"} and isinstance(item, str):
                pruned[key] = item[-MAX_TEXT_CHARS:]
            else:
                pruned[key] = _prune_value(item)
        return pruned
    if isinstance(value, list):
        if len(value) <= MAX_WITNESS_ITEMS:
            return [_prune_value(item) for item in value]
        kept = [_prune_value(item) for item in value[:MAX_WITNESS_ITEMS]]
        kept.append({"_truncated_items": len(value) - MAX_WITNESS_ITEMS})
        return kept
    if isinstance(value, str) and len(value) > MAX_TEXT_CHARS:
        return value[:MAX_TEXT_CHARS] + f"\n...[truncated {len(value) - MAX_TEXT_CHARS} chars]"
    return value


def prune_report(report: Dict[str, Any]) -> Dict[str, Any]:
    for result in report.get("results", []):
        if isinstance(result, dict):
            result["evidence"] = _prune_value(result.get("evidence", {}))
            result["propositions"] = _prune_value(result.get("propositions", []))
    return report


def enforce_evidence_limit(
    report: Dict[str, Any], limit_bytes: int = MAX_EVIDENCE_BYTES
) -> bytes:
    payload = render_json(report).encode("utf-8")
    if len(payload) <= limit_bytes:
        return payload

    prune_report(report)
    payload = render_json(report).encode("utf-8")
    if len(payload) <= limit_bytes:
        report["evidence_truncated"] = True
        return payload

    report["evidence_truncated"] = True
    for result in report.get("results", []):
        if isinstance(result, dict):
            result["evidence"] = {"omitted": True, "reason": "evidence budget exceeded"}
            result["propositions"] = [
                {
                    "kind": item.get("kind"),
                    "verdict": item.get("verdict"),
                    "supported": item.get("supported"),
                }
                for item in result.get("propositions", [])
                if isinstance(item, dict)
            ]
    payload = render_json(report).encode("utf-8")
    if len(payload) > limit_bytes:
        raise EquivalentKeysError(
            f"Report evidence is {len(payload)} bytes; limit is {limit_bytes}"
        )
    return payload


def process_material(
    material: Any,
    *,
    course_entry: Any = None,
    max_evidence_bytes: int = MAX_EVIDENCE_BYTES,
) -> Dict[str, Any]:
    """Process all declarations in original order without stopping on one item."""
    document = CourseMaterial.from_dict(material)
    entry = course_entry
    if entry is None and isinstance(material, dict):
        entry = material.get("course_entry")
    ledger = ConclusionLedger.from_entry(entry)

    started = time.perf_counter()
    results = [
        evaluate_declaration(declaration, index, document, ledger)
        for index, declaration in enumerate(document.declarations)
    ]
    elapsed = time.perf_counter() - started
    status_counts = Counter(result["status"] for result in results)

    report: Dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "course_id": document.course_id,
        "segment_count": len(document.segments),
        "segments": [segment.to_dict() for segment in document.segments],
        "declaration_count": len(results),
        "results": results,
        "course_entry": ledger.export(),
        "summary": {
            "total": len(results),
            "declaration_count": len(results),
            "status_counts": dict(sorted(status_counts.items())),
            "accepted_conclusions": len(ledger),
            "elapsed_seconds": round(elapsed, 6),
        },
        "limits": {
            "max_evidence_bytes": max_evidence_bytes,
            "max_processing_seconds_after_warmup": MAX_BENCHMARK_SECONDS,
        },
        "status_legend_zh": dict(STATUS_LABELS_ZH),
    }
    enforce_evidence_limit(report, max_evidence_bytes)
    return report


def build_benchmark_material(count: int = 100) -> Dict[str, Any]:
    templates = [
        {
            "kind": "candidate",
            "premises": [{"kind": "same_category", "left": 4, "right": 6}],
            "conclusion": {"kind": "same_category", "left": 4, "right": 6},
        },
        {
            "kind": "candidate",
            "premises": [{"kind": "same_category", "left": 4, "right": 6}],
            "conclusion": {"kind": "same_value", "left": 4, "right": 6},
        },
        {
            "kind": "candidate",
            "premises": [{"kind": "same_category", "left": 4, "right": 7}],
            "conclusion": {"kind": "same_value", "left": 4, "right": 7},
        },
        {
            "kind": "candidate",
            "premises": [{"kind": "same_category", "left": 4, "right": 4}],
            "conclusion": {"kind": "same_value", "left": 4, "right": 4},
        },
    ]
    declarations: List[Dict[str, Any]] = []
    for index in range(count):
        declaration = json.loads(canonical_json(templates[index % len(templates)]))
        declaration["id"] = f"benchmark-{index + 1:03d}"
        declarations.append(declaration)
    return {
        "schema": SCHEMA_VERSION,
        "course_id": "equivalent-keys-benchmark-76152",
        "rules": {"parity": {"rule_id": "parity", "kind": "parity"}},
        "segments": [
            {"id": "parity", "rule": "parity", "filter_category": "even"}
        ],
        "declarations": declarations,
    }


def run_benchmark(count: int = 100) -> Dict[str, Any]:
    material = build_benchmark_material(count)
    process_material(material)
    started = time.perf_counter()
    report = process_material(material)
    elapsed = time.perf_counter() - started
    payload = render_json(report).encode("utf-8")
    status_counts = report["summary"]["status_counts"]
    return {
        "case_id": "coq-equivalent-keys",
        "declarations": count,
        "warmup_runs": 1,
        "elapsed_seconds": round(elapsed, 6),
        "limit_seconds": MAX_BENCHMARK_SECONDS,
        "evidence_bytes": len(payload),
        "evidence_limit_bytes": MAX_EVIDENCE_BYTES,
        "status_counts": status_counts,
        "ok": elapsed <= MAX_BENCHMARK_SECONDS and len(payload) <= MAX_EVIDENCE_BYTES,
    }


def default_coq_source() -> Path:
    configured = os.environ.get("ALECTRYON_EQUIVALENT_KEYS_V")
    if configured:
        return Path(configured)
    module_path = Path(__file__).resolve()
    return module_path.parents[1] / "recipes" / "equivalent_keys" / "EquivalentKeys.v"


def verify_coq_exercise(
    source: Optional[Union[Path, str]] = None,
    coqc_bin: str = "coqc",
    timeout_seconds: float = 30.0,
    annotate: bool = True,
) -> Dict[str, Any]:
    """Compile the Coq exercise and optionally segment it with Alectryon."""
    source_path = Path(source or default_coq_source()).resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"Coq exercise not found: {source_path}")
    resolved_coqc = shutil.which(coqc_bin) or coqc_bin
    started = time.perf_counter()
    command = [
        resolved_coqc,
        "-color",
        "no",
        "-quiet",
        "-q",
        str(source_path),
    ]
    completed = subprocess.run(
        command,
        cwd=str(source_path.parent),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_seconds,
    )
    receipt: Dict[str, Any] = {
        "source": str(source_path),
        "argv": command,
        "exit_code": completed.returncode,
        "seconds": round(time.perf_counter() - started, 3),
        "stdout_tail": completed.stdout[-MAX_TEXT_CHARS:],
        "stderr_tail": completed.stderr[-MAX_TEXT_CHARS:],
        "ok": completed.returncode == 0,
    }

    if receipt["ok"] and annotate:
        try:
            from .coqc_time import CoqcTime

            driver = CoqcTime(fpath=str(source_path), binpath=resolved_coqc)
            driver.CLI_ARGS = ("-time", "-color", "no", "-quiet", "-q")
            chunks = driver.annotate([source_path.read_text(encoding="utf-8")])
            sentences = [
                str(fragment.contents)
                for chunk in chunks
                for fragment in chunk
                if type(fragment).__name__ == "Sentence"
            ]
            receipt["alectryon"] = {
                "driver": "CoqcTime",
                "sentence_count": len(sentences),
                "sentences": sentences[:100],
            }
        except Exception as exc:  # pragma: no cover - environment-dependent replay
            receipt["annotation_error"] = f"{type(exc).__name__}: {exc}"
    return receipt


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m alectryon.equivalent_keys",
        description="Report category equivalence versus exact original-key equality.",
    )
    parser.add_argument("material", nargs="?", help="Path to course material JSON")
    parser.add_argument("--output", "-o", help="Write report JSON to this path")
    parser.add_argument(
        "--entry-output", help="Write the exportable accepted-conclusion course entry"
    )
    parser.add_argument("--course-entry", help="Load a prior public course entry JSON")
    parser.add_argument(
        "--benchmark", action="store_true", help="Run the 100-declaration resource check"
    )
    parser.add_argument("--count", type=int, default=100, help="Benchmark declaration count")
    parser.add_argument(
        "--verify-coq",
        nargs="?",
        const="",
        default=None,
        help="Compile and replay the Coq exercise; optional source path",
    )
    parser.add_argument("--coqc", default="coqc", help="coqc executable")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")
    parser.add_argument(
        "--max-evidence-bytes",
        type=int,
        default=MAX_EVIDENCE_BYTES,
        help="Maximum report evidence size in bytes",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.benchmark:
            result = run_benchmark(args.count)
            print(render_json(result, pretty=True))
            return 0 if result["ok"] else 2

        if args.verify_coq is not None:
            receipt = verify_coq_exercise(
                args.verify_coq or None, coqc_bin=args.coqc
            )
            print(render_json(receipt, pretty=True))
            return 0 if receipt["ok"] else 1

        if not args.material:
            parser.print_help(sys.stderr)
            return 2

        material_path = Path(args.material)
        material = json.loads(material_path.read_text(encoding="utf-8"))
        course_entry = None
        if args.course_entry:
            course_entry = json.loads(
                Path(args.course_entry).read_text(encoding="utf-8")
            )

        report = process_material(
            material,
            course_entry=course_entry,
            max_evidence_bytes=args.max_evidence_bytes,
        )
        enforce_evidence_limit(report, args.max_evidence_bytes)
        rendered = render_json(report, pretty=args.pretty)
        if args.output:
            output_path = Path(args.output)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered + ("\n" if args.pretty else ""))

        if args.entry_output:
            entry_path = Path(args.entry_output)
            entry_path.parent.mkdir(parents=True, exist_ok=True)
            entry_path.write_text(
                render_json(report["course_entry"], pretty=True), encoding="utf-8"
            )
        return 0
    except (OSError, json.JSONDecodeError, EquivalentKeysError) as exc:
        print(f"equivalent-keys: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
