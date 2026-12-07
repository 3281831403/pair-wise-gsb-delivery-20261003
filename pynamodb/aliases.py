"""
Compatibility aliases and deserialization provenance.

PynamoDB attributes normally have one persisted DynamoDB name (``attr_name``).
This module adds an explicit, opt-in way to declare historical persisted names
for the same Python attribute.  Selection is based on the keys actually present
in a raw DynamoDB item, not on the resulting Python value, so an explicit empty
canonical value is never accidentally replaced by a legacy alias.
"""

from dataclasses import asdict
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import Dict
from typing import Iterable
from typing import Mapping
from typing import Optional
from typing import Sequence
from typing import Tuple
from typing import Type
from typing import TYPE_CHECKING
from typing import Union

from pynamodb.constants import NULL
from pynamodb.expressions.util import PATH_SEGMENT_REGEX

if TYPE_CHECKING:
    from pynamodb.attributes import Attribute
    from pynamodb.attributes import AttributeContainer
    from pynamodb.expressions.update import Action


SELECTION_CANONICAL = 'canonical'
SELECTION_LEGACY_ALIAS = 'legacy_alias'
SELECTION_MISSING = 'missing'

STATUS_SELECTED = 'selected'
STATUS_EXPLICIT_EMPTY = 'explicit_empty'
STATUS_EXPLICIT_NULL = 'explicit_null'
STATUS_DEFAULT = 'default'
STATUS_MISSING = 'missing'

POLICY_CANONICAL = 'canonical'
POLICY_SOURCE = 'source'
POLICY_DUAL = 'dual'
POLICY_NONE = 'none'

AliasNameInput = Union[str, Sequence[str], None]
ProjectionInput = Optional[Iterable[Any]]


def normalize_alias_names(*values: Any, exclude: Optional[str] = None) -> Tuple[str, ...]:
    """Return a deduplicated tuple of declared DynamoDB alias names."""
    names: list = []
    for value in values:
        if value is None:
            continue
        if isinstance(value, str):
            candidates: Iterable[Any] = (value,)
        else:
            try:
                candidates = tuple(value)
            except TypeError:
                candidates = (value,)
        for candidate in candidates:
            if not isinstance(candidate, str):
                raise TypeError('Attribute aliases must be strings, got {!r}'.format(candidate))
            if not candidate:
                raise ValueError('Attribute alias names must not be empty')
            if exclude is not None and candidate == exclude:
                continue
            if candidate not in names:
                names.append(candidate)
    return tuple(names)


def projection_document_paths(projection: ProjectionInput) -> Tuple[str, ...]:
    """Convert the supported projection inputs to dotted document paths."""
    if projection is None:
        return ()
    if isinstance(projection, str):
        items: Tuple[Any, ...] = (projection,)
    else:
        try:
            items = tuple(projection)
        except TypeError:
            items = (projection,)

    paths = []
    for item in items:
        if isinstance(item, str):
            path = item
        elif hasattr(item, 'attr_path'):
            path = '.'.join(str(segment) for segment in item.attr_path)
        elif hasattr(item, 'path'):
            path = '.'.join(str(segment) for segment in item.path)
        else:
            path = str(item)
        paths.append(path)
    return tuple(paths)


def projection_root_name(document_path: str) -> str:
    """Return the top-level DynamoDB attribute name for a projection path."""
    root = document_path.split('.', 1)[0]
    match = PATH_SEGMENT_REGEX.match(root)
    return match.group(1) if match else root


def _is_explicit_empty_attribute_value(attribute_value: Any) -> bool:
    if not isinstance(attribute_value, Mapping) or not attribute_value:
        return False
    if NULL in attribute_value:
        return True
    for value in attribute_value.values():
        if value == '' or value == b'':
            return True
        if isinstance(value, (list, tuple, set, frozenset, Mapping)) and len(value) == 0:
            return True
    return False


@dataclass(frozen=True)
class AttributeSource:
    """
    Provenance for one Python attribute after reading a raw DynamoDB item.

    ``selected_name`` is the exact top-level key from which the value was read.
    The other fields describe which candidate names were visible and whether the
    read projection allowed the canonical name to be evaluated.
    """

    python_name: str
    canonical_name: str
    selected_name: Optional[str]
    selection: str
    status: str
    candidate_names: Tuple[str, ...]
    present_names: Tuple[str, ...]
    requested_projection: Tuple[str, ...]
    requested_root_names: Tuple[str, ...]
    observed_names: Tuple[str, ...]
    projection_active: bool
    canonical_requested: bool
    canonical_observed: bool
    complete: bool
    aliases_configured: bool = False
    reason: str = ''

    @property
    def from_canonical(self) -> bool:
        return self.selection == SELECTION_CANONICAL

    @property
    def from_alias(self) -> bool:
        return self.selection == SELECTION_LEGACY_ALIAS

    @property
    def explicit_empty(self) -> bool:
        return self.status in (STATUS_EXPLICIT_EMPTY, STATUS_EXPLICIT_NULL)

    def to_dict(self) -> Dict[str, Any]:
        return dict(asdict(self))


@dataclass(frozen=True)
class ReadDiagnostics:
    """The observed scope and per-attribute selection results for one read."""

    requested_projection: Tuple[str, ...]
    requested_root_names: Tuple[str, ...]
    observed_names: Tuple[str, ...]
    projection_active: bool
    complete: bool
    sources: Dict[str, AttributeSource] = field(default_factory=dict)
    unmapped_names: Tuple[str, ...] = ()

    @classmethod
    def empty(cls) -> 'ReadDiagnostics':
        return cls((), (), (), False, True, {}, ())

    def source_for(self, python_name: str) -> Optional[AttributeSource]:
        return self.sources.get(python_name)

    def to_dict(self) -> Dict[str, Any]:
        return {
            'requested_projection': list(self.requested_projection),
            'requested_root_names': list(self.requested_root_names),
            'observed_names': list(self.observed_names),
            'projection_active': self.projection_active,
            'complete': self.complete,
            'unmapped_names': list(self.unmapped_names),
            'sources': {name: source.to_dict() for name, source in self.sources.items()},
        }


def build_read_diagnostics(
    model_cls: Type['AttributeContainer'],
    raw_item: Mapping[str, Mapping[str, Any]],
    projection: ProjectionInput = None,
) -> ReadDiagnostics:
    """Resolve candidate names and build a serializable provenance report."""
    raw_item = raw_item or {}
    observed_names = tuple(raw_item.keys())
    requested_paths = projection_document_paths(projection)
    requested_roots = tuple(projection_root_name(path) for path in requested_paths)
    projection_active = projection is not None

    sources: Dict[str, AttributeSource] = {}
    known_names = set()

    for python_name, attribute in model_cls.get_attributes().items():
        canonical_name = attribute.attr_name or python_name
        aliases = normalize_alias_names(
            getattr(attribute, 'compatible_aliases', ()),
            exclude=canonical_name,
        )
        candidate_names = tuple(dict.fromkeys((canonical_name,) + aliases))
        known_names.update(candidate_names)
        present_names = tuple(name for name in candidate_names if name in raw_item)
        selected_name = next((name for name in candidate_names if name in raw_item), None)
        canonical_observed = canonical_name in raw_item
        canonical_requested = canonical_name in requested_roots or python_name in requested_roots

        if selected_name is None:
            selection = SELECTION_MISSING
            if attribute.default is not None:
                status = STATUS_DEFAULT
                reason = 'default_value_used'
            else:
                status = STATUS_MISSING
                reason = 'no_candidate_present'
        elif selected_name == canonical_name:
            selection = SELECTION_CANONICAL
            attribute_value = raw_item[canonical_name]
            if isinstance(attribute_value, Mapping) and NULL in attribute_value:
                status = STATUS_EXPLICIT_NULL
                reason = 'canonical_explicit_null'
            elif _is_explicit_empty_attribute_value(attribute_value):
                status = STATUS_EXPLICIT_EMPTY
                reason = 'canonical_explicit_empty'
            else:
                status = STATUS_SELECTED
                reason = 'canonical_selected'
        else:
            selection = SELECTION_LEGACY_ALIAS
            attribute_value = raw_item[selected_name]
            if isinstance(attribute_value, Mapping) and NULL in attribute_value:
                status = STATUS_EXPLICIT_NULL
                reason = 'legacy_alias_explicit_null'
            elif _is_explicit_empty_attribute_value(attribute_value):
                status = STATUS_EXPLICIT_EMPTY
                reason = 'legacy_alias_explicit_empty'
            else:
                status = STATUS_SELECTED
                reason = 'legacy_alias_selected'

        if selected_name == canonical_name:
            complete = True
        elif projection_active:
            complete = canonical_requested or canonical_observed
            if not complete and reason == 'legacy_alias_selected':
                reason = 'canonical_not_observed_in_projection'
        else:
            complete = True

        sources[python_name] = AttributeSource(
            python_name=python_name,
            canonical_name=canonical_name,
            selected_name=selected_name,
            selection=selection,
            status=status,
            candidate_names=candidate_names,
            present_names=present_names,
            requested_projection=requested_paths,
            requested_root_names=requested_roots,
            observed_names=observed_names,
            projection_active=projection_active,
            canonical_requested=canonical_requested,
            canonical_observed=canonical_observed,
            complete=complete,
            aliases_configured=bool(aliases),
            reason=reason,
        )

    unmapped_names = tuple(name for name in observed_names if name not in known_names)
    complete = all(source.complete for source in sources.values())
    return ReadDiagnostics(
        requested_projection=requested_paths,
        requested_root_names=requested_roots,
        observed_names=observed_names,
        projection_active=projection_active,
        complete=complete,
        sources=sources,
        unmapped_names=unmapped_names,
    )


def serialize_attribute_value(attribute: 'Attribute', value: Any) -> Dict[str, Any]:
    """Serialize one Python value into a DynamoDB AttributeValue mapping."""
    serialized = attribute.serialize(value)
    if serialized is None:
        if not getattr(attribute, 'null', False):
            from pynamodb.exceptions import AttributeNullError
            raise AttributeNullError(attribute.attr_name)
        return {NULL: True}
    return {attribute.attr_type: serialized}


@dataclass(frozen=True)
class AliasWriteDecision:
    python_name: str
    canonical_name: str
    source_name: Optional[str]
    value: Any
    write_names: Tuple[str, ...]
    remove_names: Tuple[str, ...]
    attribute_values: Dict[str, Dict[str, Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class AliasWritePlan:
    decisions: Tuple[AliasWriteDecision, ...]
    actions: Tuple['Action', ...]
    write_names: Tuple[str, ...]
    remove_names: Tuple[str, ...]
    preserved_names: Tuple[str, ...]

    def merge_raw_record(self, raw_item: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """
        Return a copy of ``raw_item`` with planned writes/removals applied.

        Keys not involved in the plan are untouched, which makes this helper
        useful for checking migration behavior against small raw records without
        contacting DynamoDB.
        """
        merged = dict(raw_item or {})
        for decision in self.decisions:
            for name, attribute_value in decision.attribute_values.items():
                merged[name] = attribute_value
            for name in decision.remove_names:
                merged.pop(name, None)
        for name in self.remove_names:
            merged.pop(name, None)
        return merged


def _build_name_actions(name: str, attribute: 'Attribute', value: Any) -> 'Action':
    from pynamodb.expressions.operand import Path
    from pynamodb.expressions.operand import Value
    from pynamodb.expressions.update import SetAction

    return SetAction(Path([name]), Value(value, attribute=attribute))


def _build_remove_action(name: str) -> 'Action':
    from pynamodb.expressions.operand import Path

    return Path([name]).remove()


def build_alias_write_plan(
    container: 'AttributeContainer',
    *,
    policy: str = POLICY_CANONICAL,
    remove_legacy_aliases: bool = False,
    attributes: Optional[Sequence[str]] = None,
    remove_names: Optional[Sequence[str]] = None,
) -> AliasWritePlan:
    """
    Build explicit update actions and raw-record decisions for alias migration.

    The default policy writes only the canonical DynamoDB name.  Legacy names
    are retained unless removal is explicitly requested through
    ``remove_legacy_aliases`` or ``remove_names``.  The generated actions are
    ordinary :class:`~pynamodb.expressions.update.Action` objects and therefore
    only affect the named fields when submitted through ``Model.update``.
    """
    if policy not in (POLICY_CANONICAL, POLICY_SOURCE, POLICY_DUAL, POLICY_NONE):
        raise ValueError(
            'Unknown alias write policy {!r}; expected one of {}'.format(
                policy,
                (POLICY_CANONICAL, POLICY_SOURCE, POLICY_DUAL, POLICY_NONE),
            )
        )

    model_cls = type(container)
    diagnostics = container.read_diagnostics
    selected_attributes = set(attributes) if attributes is not None else None
    explicit_remove_names = normalize_alias_names(remove_names)

    alias_owner: Dict[str, str] = {}
    declared_alias_names = set()
    for python_name, attribute in model_cls.get_attributes().items():
        for alias_name in getattr(attribute, 'compatible_aliases', ()) or ():
            alias_owner[alias_name] = python_name
            declared_alias_names.add(alias_name)

    for name in explicit_remove_names:
        if name not in declared_alias_names:
            raise ValueError('No declared compatible alias named {!r}'.format(name))

    actions = []
    decisions = []
    write_names = []
    remove_names = list(explicit_remove_names)
    action_remove_names = set(explicit_remove_names)

    for python_name, attribute in model_cls.get_attributes().items():
        aliases = normalize_alias_names(
            getattr(attribute, 'compatible_aliases', ()),
            exclude=attribute.attr_name or python_name,
        )
        if not aliases:
            continue
        if selected_attributes is not None and python_name not in selected_attributes:
            continue

        canonical_name = attribute.attr_name or python_name
        source = diagnostics.source_for(python_name)
        source_name = source.selected_name if source is not None else None
        value = getattr(container, python_name, None)

        if policy == POLICY_CANONICAL:
            target_names = (canonical_name,)
        elif policy == POLICY_SOURCE:
            target_names = (source_name or canonical_name,)
        elif policy == POLICY_DUAL:
            target_names = (canonical_name,) + aliases
        else:
            target_names = ()

        field_remove_names = []
        if remove_legacy_aliases:
            field_remove_names.extend(name for name in aliases if name not in target_names)
        for name in explicit_remove_names:
            if alias_owner.get(name) == python_name and name not in target_names:
                field_remove_names.append(name)
        field_remove_names = list(dict.fromkeys(field_remove_names))

        attribute_values = {
            name: serialize_attribute_value(attribute, value) for name in target_names
        }
        for name in target_names:
            actions.append(_build_name_actions(name, attribute, value))
            write_names.append(name)
        for name in field_remove_names:
            if name not in remove_names:
                remove_names.append(name)
            if name not in action_remove_names:
                actions.append(_build_remove_action(name))
                action_remove_names.add(name)

        decisions.append(AliasWriteDecision(
            python_name=python_name,
            canonical_name=canonical_name,
            source_name=source_name,
            value=value,
            write_names=target_names,
            remove_names=tuple(field_remove_names),
            attribute_values=attribute_values,
        ))

    for name in explicit_remove_names:
        if name not in action_remove_names:
            actions.append(_build_remove_action(name))
            action_remove_names.add(name)

    raw_item = getattr(container, '_raw_attribute_values', {}) or {}
    involved_names = set(write_names) | set(remove_names)
    preserved_names = tuple(name for name in raw_item.keys() if name not in involved_names)

    return AliasWritePlan(
        decisions=tuple(decisions),
        actions=tuple(actions),
        write_names=tuple(dict.fromkeys(write_names)),
        remove_names=tuple(dict.fromkeys(remove_names)),
        preserved_names=preserved_names,
    )
