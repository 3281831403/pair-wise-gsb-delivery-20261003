"""Collision handling on the configurable-hash (MetaRing) ring.

Two distinct nodes can hash a vnode to the exact same ring point. The ring
used to store a single node per point, so when the winner left the shared
point vanished even though another node still contributed to it. These
tests pin the explicit candidate bookkeeping:

* every contributor to a point is recorded with its contribution count;
* the latest contributor holds the point and lookups are unchanged when no
  collision is involved;
* removing the holder fails over to the previous contributor without
  recomputing any surviving node's virtual points;
* a node whose own vnodes collide is still removed exactly as many times as
  it contributed, so the effective member count never relies on a single
  flat point -> node dictionary;
* lowering a node's weight only rewrites that node and never disturbs the
  ordering of candidates that did not take part in the update.

A fixed hash function keeps the ring tiny and fully deterministic instead
of relying on accidental md5 collisions.
"""

import pytest

from uhashring import HashRing

# node vnode ("<name>-<w>") -> fixed ring point.
POINT_MAP = {
    "A-0": 10,
    "B-0": 10,
    "B-1": 10,  # B contributes twice to point 10 (self collision)
    "C-0": 30,
    "D-0": 10,
}


def fixed_hash(key):
    """Deterministic small-ring hash.

    Node vnodes use the explicit POINT_MAP above; lookup keys hash to their
    integer suffix so their position on the ring is obvious.
    """
    if key in POINT_MAP:
        return POINT_MAP[key]
    return int(key.rsplit("-", 1)[1])


def make_ring(nodes):
    return HashRing(nodes=nodes, hash_fn=fixed_hash, vnodes=1)


def build_ring():
    # insertion order A, B then C makes B the latest contributor at 10.
    ring = make_ring(["A"])
    ring["B"] = {"vnodes": 2}
    ring["C"] = {"vnodes": 1}
    return ring


def test_colliding_point_keeps_every_candidate_and_explains_holder():
    ring = build_ring()

    assert ring.get_points() == [(10, "B"), (30, "C")]

    candidates = ring.get_candidates(10)
    assert candidates == {"A": 1, "B": 2}
    assert list(candidates) == ["A", "B"]
    # the latest contributor is the effective holder used by lookups.
    assert ring.ring[10] == "B"
    assert ring.get_node("key-5") == "B"
    assert ring.get_node("key-9") == "B"

    # a collision-free point reports a single contributor and is unchanged.
    assert ring.get_candidates(30) == {"C": 1}
    assert ring.get_node("key-20") == "C"
    assert ring.get_node("key-29") == "C"


def test_removing_winner_fails_over_to_remaining_candidate():
    ring = build_ring()
    # keys hash just before a point so they land on that point's holder
    # (a key hashing exactly to a point resolves to the next greater one).
    keys = ["key-5", "key-9", "key-20", "key-29"]
    before = {key: ring.get_node(key) for key in keys}
    assert before == {"key-5": "B", "key-9": "B", "key-20": "C", "key-29": "C"}

    del ring["B"]

    # point 10 survives, A now holds it; C's point is untouched.
    assert ring.get_points() == [(10, "A"), (30, "C")]
    assert ring.get_candidates(10) == {"A": 1}
    assert ring.ring[10] == "A"

    after = {key: ring.get_node(key) for key in keys}
    assert after == {"key-5": "A", "key-9": "A", "key-20": "C", "key-29": "C"}
    assert set(ring.get_nodes()) == {"A", "C"}


def test_removing_the_loser_keeps_the_winner_and_point():
    ring = build_ring()

    del ring["A"]

    # B already held point 10 and keeps it; C is unaffected.
    assert ring.get_points() == [(10, "B"), (30, "C")]
    assert ring.get_candidates(10) == {"B": 2}
    assert ring.get_node("key-9") == "B"
    assert ring.get_node("key-29") == "C"


def test_self_collision_is_accounted_for_on_removal():
    # B alone owns point 10 but contributes two vnodes there.
    ring = HashRing(nodes={"B": {"vnodes": 2}}, hash_fn=fixed_hash, vnodes=1)

    assert ring.size == 1
    assert ring.distribution == {"B": 2}
    assert ring.get_candidates(10) == {"B": 2}

    del ring["B"]

    # both contributions are withdrawn before the point may disappear:
    # no stale entry, no KeyError on later lookups.
    assert ring.ring == {}
    assert ring.get_candidates(10) == {}
    assert ring.distribution == {}
    assert ring.get_node("key-10") is None


def test_lowering_weight_only_rewrites_the_updated_node_ordering():
    ring = build_ring()
    ring["D"] = {"vnodes": 1}  # D is now the latest contributor at point 10
    assert ring.get_candidates(10) == {"A": 1, "B": 2, "D": 1}
    assert ring.ring[10] == "D"

    # shrink B from two vnodes at point 10 down to one.
    ring["B"] = {"vnodes": 1}

    candidates = ring.get_candidates(10)
    # B keeps its historical place; A and D never took part in the update
    # and so keep their own ordering and ownership.
    assert list(candidates) == ["A", "B", "D"]
    assert candidates == {"A": 1, "B": 1, "D": 1}
    assert ring.ring[10] == "D"
    assert ring.get_candidates(30) == {"C": 1}


def test_weight_decrease_can_withdraw_a_node_from_a_shared_point():
    ring = build_ring()
    assert ring.get_candidates(10) == {"A": 1, "B": 2}

    # zero vnodes withdraws B from point 10 even though A remains.
    ring["B"] = {"vnodes": 0}

    assert ring.get_candidates(10) == {"A": 1}
    assert ring.ring[10] == "A"
    assert ring.get_node("key-9") == "A"


def test_rebuilding_does_not_recompute_surviving_nodes_points():
    ring = build_ring()
    surviving = {
        point: dict(candidates) for point, candidates in ring.runtime._candidates.items()
    }

    del ring["B"]
    ring["B"] = {"vnodes": 2}

    # A and C contributions survive the remove/re-add cycle untouched.
    assert ring.runtime._candidates == surviving
    assert ring.get_candidates(10) == {"A": 1, "B": 2}
    assert ring.get_candidates(30) == {"C": 1}


def test_regenerate_matches_a_fresh_ring_including_collision_holder():
    nodes = {
        "A": {"vnodes": 1},
        "B": {"vnodes": 2},
        "D": {"vnodes": 1},
        "C": {"vnodes": 1},
    }
    fresh = make_ring(nodes)

    incremental = make_ring(["A"])
    incremental["B"] = {"vnodes": 2}
    incremental["D"] = {"vnodes": 1}
    incremental["C"] = {"vnodes": 1}
    incremental.regenerate()

    assert incremental.ring == fresh.ring
    assert incremental.runtime._candidates == fresh.runtime._candidates
    assert incremental.distribution == fresh.distribution
    # latest contributor holds the shared point in both constructions.
    assert fresh.ring[10] == incremental.ring[10] == "D"


def test_unknown_point_and_ketama_candidates():
    ring = build_ring()
    assert ring.get_candidates(999) == {}

    ketama_ring = HashRing(nodes=["node1"], hash_fn="ketama")
    point, node = ketama_ring.get_points()[0]
    assert ketama_ring.get_candidates(point) == {node: 1}
    assert ketama_ring.get_candidates(-1) == {}


def test_print_continuum_reports_contributors(capsys):
    ring = build_ring()
    ring.print_continuum()
    out = capsys.readouterr().out

    assert "Numpoints in continuum: 2" in out
    assert "B (10) candidates: A:1, B:2" in out
    assert "C (30)" in out


def test_removing_unknown_node_still_raises():
    ring = build_ring()
    with pytest.raises(KeyError):
        ring.remove_node("nope")
