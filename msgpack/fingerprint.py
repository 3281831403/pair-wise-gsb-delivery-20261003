"""Deterministic fingerprints for MessagePack manifests.

The regular :func:`msgpack.packb` output is not a safe fingerprint on its own:
MessagePack maps are unordered, and a Python ``dict`` silently collapses keys
that occur more than once.  This module adds a separate, explicit
verification entry point that decodes a manifest without rebuilding it through
``dict`` and produces canonical bytes plus a stable digest.

Maps are decoded into :class:`OrderedMap`, an ordered list of
``(key, value)`` pairs.  That keeps every entry intact, including:

* keys that occur more than once in the same map, and
* keys that look identical but have different types, such as the text key
  ``"k"`` and the binary key ``b"k"``.

Three modes decide how map entries are ordered.  Arrays are always left in
their original order because array position is meaningful, and extension
types, timestamps and binary payloads are re-emitted with their original
type, code and byte length.

``mode="canonical"`` (default)
    Map keys are sorted into one total order.  Text ``str`` keys always sort
    before binary ``bytes`` keys, so the two are never compared as equal.
    This mode is only valid when every typed key occurs exactly once; a
    repeated key raises :class:`~msgpack.exceptions.DuplicateMapKey` because
    reordering entries whose relative order may carry business meaning would
    produce an ambiguous fingerprint.

``mode="pairs"``
    Keys are sorted with a stable sort, but every entry is retained.
    Repeated keys stay adjacent and keep their original relative order, so
    two manifests can be checked pair by pair.  Manifests whose repeated
    values appear in a different order intentionally produce different bytes.

``mode="preserve"``
    No map is reordered at all.  The entries are emitted in the exact order
    read from the stream, so the output only matches when the inputs were
    already equivalent apart from nested canonicalization.
"""

import hashlib

from . import Packer, unpackb
from .ext import ExtType, Timestamp
from .exceptions import DuplicateMapKey

MODE_CANONICAL = "canonical"
MODE_PAIRS = "pairs"
MODE_PRESERVE = "preserve"
_MODES = (MODE_CANONICAL, MODE_PAIRS, MODE_PRESERVE)


class OrderedMap:
    """A map stored as an ordered list of ``(key, value)`` pairs.

    Unlike a Python ``dict``, it keeps every entry, including a key that
    appears several times and keys that differ only by type (``"k"`` versus
    ``b"k"``).  The pair order is simply the order read from the MessagePack
    stream; this class never reorganizes the input.
    """

    __slots__ = ("pairs",)

    def __init__(self, pairs):
        self.pairs = [(key, value) for key, value in pairs]

    def __iter__(self):
        return iter(self.pairs)

    def __len__(self):
        return len(self.pairs)

    def __eq__(self, other):
        if isinstance(other, OrderedMap):
            return self.pairs == other.pairs
        if isinstance(other, dict):
            return len(self.pairs) == len(other) and all(
                key in other and other[key] == value for key, value in self.pairs
            )
        return NotImplemented

    def __repr__(self):
        return "OrderedMap(%r)" % (self.pairs,)


def decode_manifest(packed, *, unicode_errors="strict"):
    """Decode MessagePack *packed* into a tree that preserves every map entry.

    Each map becomes an :class:`OrderedMap` holding the exact
    ``(key, value)`` pairs in stream order.  Maps are never built through a
    Python ``dict``, so repeated keys are not collapsed and a text key stays
    distinguishable from a binary key that has the same surface value.

    Only ``str`` and ``bytes`` map keys are accepted, matching the unpacker
    default of ``strict_map_key=True``.
    """
    return unpackb(
        packed,
        object_pairs_hook=OrderedMap,
        raw=False,
        strict_map_key=True,
        unicode_errors=unicode_errors,
        use_list=True,
    )


def _key_sort_token(pair):
    key = pair[0]
    # Tag text keys before binary keys so ``"k"`` and ``b"k"`` never compare
    # equal, even when the binary payload is valid UTF-8.
    if isinstance(key, str):
        return 0, key.encode("utf-8")
    return 1, key


def _normalize(node, mode):
    # ExtType is a namedtuple (hence a tuple) and Timestamp is a leaf value;
    # handle them before the generic list/tuple branches so their type is kept.
    if isinstance(node, (ExtType, Timestamp)):
        return node
    if isinstance(node, OrderedMap):
        pairs = [(key, _normalize(value, mode)) for key, value in node.pairs]
        if mode == MODE_PRESERVE:
            ordered = pairs
        else:
            # ``sorted`` is stable: equal keys keep their original relative
            # order, which is what mode="pairs" relies on.
            ordered = sorted(pairs, key=_key_sort_token)
            if mode == MODE_CANONICAL:
                _reject_duplicate_keys(ordered)
        return OrderedMap(ordered)
    if isinstance(node, list):
        return [_normalize(item, mode) for item in node]
    if isinstance(node, tuple):
        return tuple(_normalize(item, mode) for item in node)
    return node


def _reject_duplicate_keys(ordered_pairs):
    for index in range(1, len(ordered_pairs)):
        previous = ordered_pairs[index - 1][0]
        current = ordered_pairs[index][0]
        # Equality alone is not enough: ``"k" == b"k"`` is already False, but
        # the explicit type check documents that only same-typed repeats count.
        if type(previous) is type(current) and previous == current:
            raise DuplicateMapKey(current)


def canonicalize(obj, *, mode=MODE_CANONICAL):
    """Return a normalized copy of the decoded manifest tree *obj*.

    The same rules are applied recursively to every nested map.  *mode* must
    be one of :data:`MODE_CANONICAL`, :data:`MODE_PAIRS` or
    :data:`MODE_PRESERVE`.
    """
    if mode not in _MODES:
        raise ValueError("mode must be one of %r" % (_MODES,))
    return _normalize(obj, mode)


_packer = Packer()


def _emit(node, write):
    if isinstance(node, OrderedMap):
        write(_packer.pack_map_header(len(node.pairs)))
        for key, value in node.pairs:
            _emit(key, write)
            _emit(value, write)
    elif isinstance(node, ExtType):
        write(_packer.pack(node))
    elif isinstance(node, (list, tuple)):
        write(_packer.pack_array_header(len(node)))
        for item in node:
            _emit(item, write)
    else:
        # Scalars, bytes, str and Timestamp go through the regular Packer, so
        # their wire type and byte length are preserved.
        write(_packer.pack(node))


def canonical_pack(obj, *, mode=MODE_CANONICAL):
    """Canonicalize *obj* and serialize it back to MessagePack bytes."""
    normalized = canonicalize(obj, mode=mode)
    chunks = []
    _emit(normalized, chunks.append)
    return b"".join(chunks)


def canonical_bytes(packed, *, mode=MODE_CANONICAL):
    """Return the canonical MessagePack bytes for the manifest *packed*."""
    return canonical_pack(decode_manifest(packed), mode=mode)


def canonical_fingerprint(packed, *, mode=MODE_CANONICAL, alg="sha256"):
    """Return a stable hex digest for the MessagePack manifest *packed*.

    Two unambiguous manifests produce the same digest exactly when their
    canonical bytes are equal.  In ``canonical`` mode a manifest with a
    repeated key raises :class:`~msgpack.exceptions.DuplicateMapKey` instead
    of returning a digest that could hide a meaningful ordering difference.
    """
    return hashlib.new(alg, canonical_bytes(packed, mode=mode)).hexdigest()
