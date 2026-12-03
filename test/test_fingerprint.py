import hashlib

import pytest

import msgpack
from msgpack import ExtType, Packer, Timestamp, unpackb
from msgpack.exceptions import DuplicateMapKey, FingerprintError
from msgpack.fingerprint import (
    MODE_PAIRS,
    MODE_PRESERVE,
    OrderedMap,
    canonical_bytes,
    canonical_fingerprint,
    canonical_pack,
    canonicalize,
    decode_manifest,
)


@pytest.fixture
def packer():
    return Packer()


def test_reordered_unambiguous_maps_share_fingerprint(packer):
    # Nodes A and B give the same entries in different orders.
    node_a = packer.pack_map_pairs([("k", 1), (b"k", 2), ("a", 3)])
    node_b = packer.pack_map_pairs([("a", 3), (b"k", 2), ("k", 1)])
    assert node_a != node_b
    assert canonical_fingerprint(node_a) == canonical_fingerprint(node_b)
    assert canonical_bytes(node_a) == canonical_bytes(node_b)


def test_text_and_binary_keys_stay_distinct(packer):
    # "k" and b"k" look alike but are different keys with different wire types.
    node = packer.pack_map_pairs([("k", 1), (b"k", 2)])
    decoded = decode_manifest(node)
    assert isinstance(decoded, OrderedMap)
    assert [type(key) for key, _ in decoded] == [str, bytes]

    re_packed = canonical_bytes(node)
    # str key uses the raw/str format (a1), bytes key uses bin8 (c4 01).
    assert b"\xa1k" in re_packed
    assert b"\xc4\x01k" in re_packed
    # A normal reader still gets two distinct, correctly typed keys.
    plain = unpackb(re_packed)
    assert plain == {"k": 1, b"k": 2}


def test_sorted_text_keys_come_before_binary_keys():
    tree = OrderedMap([(b"a", 1), ("a", 2), (b"b", 3), ("b", 4)])
    packed = canonical_pack(tree)
    decoded = decode_manifest(packed)
    assert [key for key, _ in decoded] == ["a", "b", b"a", b"b"]


def test_duplicate_text_key_is_retained_by_decoder(packer):
    node = packer.pack_map_pairs([("k", 1), ("k", 9), (b"k", 2)])
    decoded = decode_manifest(node)
    assert decoded.pairs == [("k", 1), ("k", 9), (b"k", 2)]
    assert len(decoded) == 3


def test_canonical_mode_rejects_duplicate_same_typed_key(packer):
    node = packer.pack_map_pairs([("k", 1), ("k", 9), (b"k", 2)])
    with pytest.raises(DuplicateMapKey) as excinfo:
        canonical_fingerprint(node)
    assert excinfo.value.key == "k"
    assert isinstance(excinfo.value, FingerprintError)


def test_str_and_bytes_with_same_value_are_not_duplicates(packer):
    node = packer.pack_map_pairs([("k", 1), (b"k", 2)])
    # One text key and one binary key: equal surface value but distinct types,
    # so canonical mode is valid and order-independent.
    assert canonical_fingerprint(node) == canonical_fingerprint(
        packer.pack_map_pairs([(b"k", 2), ("k", 1)])
    )


def test_pairs_mode_keeps_duplicates_pairwise_and_stable(packer):
    first = packer.pack_map_pairs([("k", 1), ("k", 9), (b"k", 2)])
    same = packer.pack_map_pairs([(b"k", 2), ("k", 1), ("k", 9)])
    reordered_values = packer.pack_map_pairs([("k", 9), ("k", 1), (b"k", 2)])

    # Stable sort: identical typed entries converge regardless of input order.
    assert canonical_bytes(first, mode=MODE_PAIRS) == canonical_bytes(same, mode=MODE_PAIRS)
    # Swapping the repeated values is observable: the pair order matters.
    assert canonical_bytes(first, mode=MODE_PAIRS) != canonical_bytes(
        reordered_values, mode=MODE_PAIRS
    )

    decoded = decode_manifest(canonical_bytes(first, mode=MODE_PAIRS))
    assert decoded.pairs == [("k", 1), ("k", 9), (b"k", 2)]


def test_preserve_mode_keeps_exact_stream_order(packer):
    first = packer.pack_map_pairs([("k", 1), ("k", 9), (b"k", 2)])
    other = packer.pack_map_pairs([(b"k", 2), ("k", 1), ("k", 9)])
    assert canonical_bytes(first, mode=MODE_PRESERVE) == first
    assert canonical_bytes(other, mode=MODE_PRESERVE) == other
    assert canonical_bytes(first, mode=MODE_PRESERVE) != canonical_bytes(
        other, mode=MODE_PRESERVE
    )


def test_nested_maps_reuse_the_same_rules_recursively():
    tree_a = OrderedMap(
        [
            ("outer", OrderedMap([("b", 1), ("a", OrderedMap([("z", 9), ("y", 8)]))])),
            ("keep", [3, 1, 2]),
        ]
    )
    tree_b = OrderedMap(
        [
            ("keep", [3, 1, 2]),
            ("outer", OrderedMap([("a", OrderedMap([("y", 8), ("z", 9)])), ("b", 1)])),
        ]
    )
    assert canonical_pack(tree_a) == canonical_pack(tree_b)

    decoded = decode_manifest(canonical_pack(tree_a))
    outer = dict(decoded.pairs)["outer"]
    assert [key for key, _ in outer] == ["a", "b"]
    assert dict(outer.pairs)["a"].pairs == [("y", 8), ("z", 9)]
    # Arrays keep their meaningful element order.
    assert dict(decoded.pairs)["keep"] == [3, 1, 2]


def test_nested_duplicate_is_detected_at_each_level():
    bad = OrderedMap([("m", OrderedMap([("a", 1), ("a", 2)]))])
    with pytest.raises(DuplicateMapKey):
        canonical_pack(bad)


def test_ext_type_and_binary_length_are_preserved():
    tree = OrderedMap(
        [
            ("ext", ExtType(7, b"ab")),
            ("bin", b"\x00\x01\x02"),
        ]
    )
    packed = canonical_pack(tree)
    decoded = decode_manifest(packed)
    assert dict(decoded.pairs)["ext"] == ExtType(7, b"ab")
    assert dict(decoded.pairs)["bin"] == b"\x00\x01\x02"
    # fixext2 header (d5) with code 07, and bin8 header (c4) with length 03.
    assert b"\xd5\x07ab" in packed
    assert b"\xc4\x03\x00\x01\x02" in packed


def test_timestamp_is_preserved():
    ts = Timestamp(42, 123)
    packed = canonical_pack(OrderedMap([("ts", ts)]))
    assert decode_manifest(packed).pairs[0][1] == ts


def test_fingerprint_matches_sha256_of_canonical_bytes(packer):
    node = packer.pack_map_pairs([("k", 1), (b"k", 2)])
    digest = canonical_fingerprint(node)
    assert digest == hashlib.sha256(canonical_bytes(node)).hexdigest()
    assert len(digest) == 64


def test_fingerprint_accepts_alternative_hash(packer):
    node = packer.pack_map_pairs([("k", 1)])
    assert canonical_fingerprint(node, alg="sha1") == hashlib.sha1(
        canonical_bytes(node)
    ).hexdigest()


def test_leaf_and_array_inputs(packer):
    assert canonical_bytes(msgpack.packb(42)) == msgpack.packb(42)
    array = msgpack.packb([1, 2, 3])
    assert canonical_bytes(array) == array


def test_empty_map(packer):
    empty = packer.pack_map_header(0)
    assert canonical_bytes(empty) == b"\x80"
    assert decode_manifest(empty) == OrderedMap([])


def test_map_above_fixmap_uses_map16_header(packer):
    pairs = [(f"k{i:04d}", i) for i in range(20)]
    forward = packer.pack_map_pairs(pairs)
    reverse = packer.pack_map_pairs(list(reversed(pairs)))
    canonical = canonical_bytes(forward)
    assert canonical == canonical_bytes(reverse)
    assert canonical[:1] == b"\xde"  # map16 header, not fixmap


def test_canonicalize_does_not_mutate_input():
    tree = OrderedMap([(b"a", 1), ("a", 2)])
    normalized = canonicalize(tree)
    assert [key for key, _ in tree] == [b"a", "a"]
    assert [key for key, _ in normalized] == ["a", b"a"]


def test_invalid_mode_raises():
    with pytest.raises(ValueError):
        canonical_pack(OrderedMap([("a", 1)]), mode="bogus")


def test_ordered_map_equality():
    assert OrderedMap([("a", 1), ("b", 2)]) == OrderedMap([("a", 1), ("b", 2)])
    assert OrderedMap([("a", 1), ("b", 2)]) == {"a": 1, "b": 2}
    assert OrderedMap([("a", 1), ("a", 2)]) != {"a": 2}
    assert (OrderedMap([("a", 1)]) == 42) is False


def test_in_memory_tuple_is_supported():
    assert canonical_pack(("a", 1)) == msgpack.packb(["a", 1])


def test_canonical_bytes_round_trip_through_standard_reader(packer):
    node = packer.pack_map_pairs(
        [("text", "v"), (b"text", b"v"), ("n", packer.pack_map_pairs([("y", 1), ("x", 2)]))]
    )
    # The inner map was packed as an opaque blob; canonical bytes keep it byte
    # identical because the decoder only reorders real MessagePack maps.
    assert unpackb(canonical_bytes(node), strict_map_key=False) == unpackb(
        node, strict_map_key=False
    )
