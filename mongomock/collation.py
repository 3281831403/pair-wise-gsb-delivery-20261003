"""Reusable comparison rules for collation-aware queries and indexes."""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping

from mongomock import helpers


DEFAULT_STRENGTH = 3


def normalize_collation(collation):
    """Return a plain document describing a collation configuration.

    ``None`` keeps the historical binary comparison behavior.  Mappings are
    copied and pymongo ``Collation`` instances are converted through their
    ``document`` property.
    """
    if collation is None:
        return None
    if isinstance(collation, Collation):
        return dict(collation.document)
    if isinstance(collation, str):
        raise NotImplementedError(
            'String collation specifications are not supported; pass a Collation or a mapping'
        )
    if isinstance(collation, Mapping):
        return dict(collation)
    document = getattr(collation, 'document', None)
    if isinstance(document, Mapping):
        return dict(document)
    raise TypeError(
        f'collation must be a string, mapping, or Collation instance, got {type(collation)!r}'
    )


class Collation:
    """A small, reusable collation configuration.

    This mirrors the parts of MongoDB's collation document that matter for
    equality checks in mongomock: case sensitivity, accent sensitivity, and
    Unicode normalization.
    """

    def __init__(self, spec=None, **options):
        if spec is None:
            document = dict(options)
        elif isinstance(spec, str):
            document = {'locale': spec, **options}
        else:
            document = normalize_collation(spec) or {}
            document.update(options)
        self.document = document

    @property
    def strength(self):
        return self.document.get('strength', DEFAULT_STRENGTH)

    def comparator(self):
        return CollationComparator(self.document)


class CollationComparator:
    """Normalize values so equality follows a collation configuration."""

    def __init__(self, spec=None):
        document = normalize_collation(spec) or {}
        self.document = document
        strength = document.get('strength')
        self.strength = DEFAULT_STRENGTH if strength is None else strength
        self.case_level = bool(document.get('caseLevel', False))
        # Canonical Unicode equivalence is the useful default here.  Callers
        # can explicitly disable it with ``normalization=False``.
        self.normalization = document.get('normalization', True)

    def _normalize_string(self, value):
        normalized = value
        if self.normalization:
            normalized = unicodedata.normalize('NFD', normalized)
        if self.strength <= 1:
            normalized = ''.join(
                char
                for char in unicodedata.normalize('NFD', normalized)
                if not unicodedata.combining(char)
            )
        if self.strength <= 2 and not self.case_level:
            normalized = normalized.casefold()
        return normalized

    def key(self, value):
        """Return a comparison key for a value."""
        if isinstance(value, str):
            return self._normalize_string(value)
        if isinstance(value, Mapping):
            return helpers.hashdict({key: self.key(item) for key, item in value.items()})
        if isinstance(value, (list, tuple)):
            return tuple(self.key(item) for item in value)
        if isinstance(value, set):
            return frozenset(self.key(item) for item in value)
        return value

    def equals(self, left, right):
        return self.key(left) == self.key(right)


def get_comparator(collation):
    """Return a comparator for a configuration, or ``None`` for binary rules."""
    if collation is None:
        return None
    if isinstance(collation, CollationComparator):
        return collation
    if isinstance(collation, Collation):
        if collation.document.get('locale') == 'simple':
            return None
        return collation.comparator()
    document = normalize_collation(collation)
    if document.get('locale') == 'simple':
        return None
    return CollationComparator(document)


def values_equal(comparator, left, right):
    if comparator is None:
        return left == right
    return comparator.equals(left, right)


def freeze(value):
    """Convert nested values into a hashable representation."""
    if isinstance(value, Mapping):
        return helpers.hashdict({key: freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(item) for item in value)
    if isinstance(value, set):
        return frozenset(freeze(item) for item in value)
    return value
