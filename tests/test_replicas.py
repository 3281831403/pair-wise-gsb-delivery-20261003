"""Domain aware replica selection tests."""
import pytest

from uhashring import HashRing, ReplicaSelection

# one vnode per node, ring order is A, B, C, D, E
POINTS = {"A-0": 10, "B-0": 20, "C-0": 30, "D-0": 40, "E-0": 50}

# A and B share failure domain X
DOMAINS = {"A": "X", "B": "X", "C": "Y", "D": "Z", "E": "W"}


def hash_fn(key):
    # any lookup key lands before A, node points stay as configured
    return POINTS.get(key, 5)


def make_ring(nodes=("A", "B", "C", "D"), vnodes=1):
    return HashRing(nodes=list(nodes), hash_fn=hash_fn, vnodes=vnodes)


def nodenames(selection):
    return [node["nodename"] for node in selection.nodes]


def test_distinct_domains_are_preferred_in_ring_order():
    selection = make_ring().get_replicas("some-key", 3, domains=DOMAINS)

    assert isinstance(selection, ReplicaSelection)
    assert nodenames(selection) == ["A", "C", "D"]
    assert selection.domains == ["X", "Y", "Z"]
    assert selection.shortfall is None
    assert selection.complete
    assert len(selection) == 3


def test_first_eligible_node_on_the_ring_keeps_priority():
    eligible = lambda nodename, conf, fallback=False: nodename != "A"
    selection = make_ring().get_replicas("some-key", 3, domains=DOMAINS, eligible=eligible)

    # A is out, its domain mate B becomes the first replica
    assert nodenames(selection) == ["B", "C", "D"]
    assert selection.domains == ["X", "Y", "Z"]
    assert len(selection) == 3


def test_fallback_fills_from_used_domains_once_domains_run_out():
    down = {"D"}
    eligible = lambda nodename, conf, fallback=False: nodename not in down
    selection = make_ring().get_replicas(
        "some-key", 3, domains=DOMAINS, eligible=eligible, allow_fallback=True
    )

    # Z is out, B serves as the degraded third replica of domain X
    assert nodenames(selection) == ["A", "C", "B"]
    assert selection.domains == ["X", "Y"]
    assert selection.complete
    assert len(selection) == 3
    assert "only 2 eligible failure domain(s)" in selection.shortfall


def test_refusing_fallback_reports_the_same_shortfall():
    down = {"D"}
    eligible = lambda nodename, conf, fallback=False: nodename not in down

    refused = make_ring().get_replicas("some-key", 3, domains=DOMAINS, eligible=eligible)
    allowed = make_ring().get_replicas(
        "some-key", 3, domains=DOMAINS, eligible=eligible, allow_fallback=True
    )

    assert nodenames(refused) == ["A", "C"]
    assert not refused.complete
    assert len(refused) == 2
    assert refused.domains == allowed.domains == ["X", "Y"]
    assert refused.shortfall == allowed.shortfall


def test_standby_nodes_only_serve_combined_reads():
    def eligible(nodename, conf, fallback=False):
        # E is a standby node, only valid for fallback reads
        return fallback if nodename == "E" else True

    ring = make_ring(nodes=("A", "B", "C", "E"))

    refused = ring.get_replicas("some-key", 4, domains=DOMAINS, eligible=eligible)
    assert nodenames(refused) == ["A", "C"]
    # the standby node's domain W is not part of the domain distribution
    assert refused.domains == ["X", "Y"]
    assert len(refused) == 2

    allowed = ring.get_replicas(
        "some-key", 4, domains=DOMAINS, eligible=eligible, allow_fallback=True
    )
    assert nodenames(allowed) == ["A", "C", "B", "E"]
    assert allowed.domains == ["X", "Y"]
    assert len(allowed) == 4


def test_fallback_fill_follows_the_caller_specified_order():
    def eligible(nodename, conf, fallback=False):
        if nodename == "D":
            return False
        return fallback if nodename == "E" else True

    ring = make_ring(nodes=("A", "B", "C", "D", "E"))

    ring_order = ring.get_replicas(
        "some-key", 3, domains=DOMAINS, eligible=eligible, allow_fallback=True
    )
    assert nodenames(ring_order) == ["A", "C", "B"]

    caller_order = ring.get_replicas(
        "some-key",
        3,
        domains=DOMAINS,
        eligible=eligible,
        allow_fallback=True,
        fill_order=["E", "B"],
    )
    assert nodenames(caller_order) == ["A", "C", "E"]


def test_selection_never_reenters_the_ring_traversal():
    ring = make_ring(vnodes=3)
    calls = []

    def eligible(nodename, conf, fallback=False):
        calls.append((nodename, fallback))
        # business state change in the middle of a selection
        if "D" in ring.nodes:
            ring.remove_node("D")
        return True

    selection = ring.get_replicas("some-key", 3, domains=DOMAINS, eligible=eligible)

    # duplicate vnodes and the removal of D did not restart the walk,
    # each candidate was evaluated exactly once over the snapshot
    assert calls == [("A", False), ("B", False), ("C", False), ("D", False)]
    assert nodenames(selection) == ["A", "C", "D"]
    assert len(selection) == 3


def test_default_domain_is_the_node_itself():
    selection = make_ring().get_replicas("some-key", 3)

    assert nodenames(selection) == ["A", "B", "C"]
    assert selection.domains == ["A", "B", "C", "D"]
    assert selection.shortfall is None


def test_domains_may_be_given_as_a_callable():
    selection = make_ring().get_replicas(
        "some-key", 2, domains=lambda nodename, conf: DOMAINS[nodename]
    )

    assert nodenames(selection) == ["A", "C"]
    assert selection.domains == ["X", "Y", "Z"]
    assert len(selection) == 2


def test_empty_ring_reports_zero_eligible_domains():
    selection = HashRing().get_replicas("some-key", 3)

    assert selection.nodes == []
    assert selection.domains == []
    assert not selection.complete
    assert "only 0 eligible failure domain(s)" in selection.shortfall


def test_count_must_be_positive():
    with pytest.raises(ValueError):
        make_ring().get_replicas("some-key", 0)
