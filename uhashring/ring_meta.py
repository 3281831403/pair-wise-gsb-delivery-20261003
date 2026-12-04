from collections import Counter
from hashlib import md5


class MetaRing:
    """Implement a tunable consistent hashing ring."""

    # A ring point holds, for every node that contributed a vnode there,
    # how many of that node's vnodes hashed to it. The insertion order is
    # meaningful: the latest contributor wins ownership of the point and,
    # when it leaves, the previous contributor takes over without having to
    # recompute any of the surviving nodes' virtual points.

    def __init__(self, hash_fn):
        """Create a new HashRing.

        :param hash_fn: use this callable function to hash keys.
        """
        # point -> {nodename: number of this node's vnodes at this point}
        self._candidates = {}
        self._distribution = Counter()
        self._keys = []
        self._node_points = {}
        self._nodes = {}
        # point -> nodename currently holding the point, i.e. the latest
        # contributor in `_candidates`. This is what every lookup reads so
        # collision-free rings behave exactly as before.
        self._ring = {}

        if hash_fn and not hasattr(hash_fn, "__call__"):
            raise TypeError("hash_fn should be a callable function")
        self._hash_fn = hash_fn or (lambda key: int(md5(str(key).encode("utf-8")).hexdigest(), 16))

    def hashi(self, key):
        """Returns an integer derived from the md5 hash of the given key."""
        return self._hash_fn(key)

    def _add_point(self, node_name, point):
        """Record one vnode contribution of `node_name` at `point`.

        A node may hash several of its own vnodes to the same point, hence a
        contribution count is kept instead of a bare membership flag. A
        re-contribution bumps the count without changing the existing
        ordering, while a new contributor is appended last and becomes the
        point's holder.
        """
        candidates = self._candidates.setdefault(point, {})
        if node_name in candidates:
            candidates[node_name] += 1
            return
        candidates[node_name] = 1
        self._ring[point] = node_name

    def _rebuild_point(self, node_name, point, index):
        """Re-add a contribution while preserving the node's historical rank.

        Rebuilding a node (a weight/vnodes change or `regenerate()`) must be
        indistinguishable from building the ring again from its node
        configuration: the node keeps its original place among a point's
        candidates instead of being treated as a brand-new latest writer.
        Candidates that did not take part in the update keep their ordering.
        """
        candidates = self._candidates.setdefault(point, {})
        if node_name in candidates:
            candidates[node_name] += 1
            return
        rebuilt = {}
        for current, count in candidates.items():
            if len(rebuilt) == index:
                rebuilt[node_name] = 1
            rebuilt[current] = count
        if node_name not in rebuilt:
            rebuilt[node_name] = 1
        self._candidates[point] = rebuilt
        # ownership always follows the latest contributor, exactly like a
        # ring built from scratch, while the rebuilt node keeps its rank.
        self._ring[point] = next(reversed(rebuilt))

    def _drop_point_contribution(self, node_name, point):
        """Remove one recorded vnode contribution of `node_name` at `point`.

        The point only disappears once every candidate has withdrawn from
        it. If the holder leaves while another candidate remains, ownership
        falls back to the most recent remaining contributor.
        """
        candidates = self._candidates[point]
        candidates[node_name] -= 1
        if candidates[node_name]:
            return
        del candidates[node_name]
        if not candidates:
            del self._candidates[point]
            del self._ring[point]
        elif self._ring[point] == node_name:
            self._ring[point] = next(reversed(candidates))

    def _create_ring(self, nodes):
        """Generate a ketama compatible continuum/ring.

        Idempotent per node: any points previously created for a node are
        dropped before its fresh points are added, so calling this again
        (e.g. to change a node's weight, or via `regenerate()`) never
        double-counts or leaves stale entries behind.

        Only the given nodes are rebuilt: every other node keeps both its
        virtual points and its place in the candidate ordering, so lowering
        one node's weight never reshuffles nodes that did not participate
        in the update, and no other node's points are recomputed.
        """
        for node_name, node_conf in nodes:
            old_points = self._node_points.pop(node_name, [])
            # remember where this node ranked among each shared point's
            # candidates so its fresh points slot back into the same place.
            # This must be captured before dropping its contributions.
            old_ranks = {
                point: list(self._candidates.get(point, {})).index(node_name)
                for point in old_points
                if node_name in self._candidates.get(point, {})
            }
            for point in old_points:
                self._drop_point_contribution(node_name, point)
            self._distribution.pop(node_name, None)

            new_points = []
            for w in range(0, node_conf["vnodes"] * node_conf["weight"]):
                self._distribution[node_name] += 1
                point = self.hashi(f"{node_name}-{w}")
                if point in old_ranks:
                    self._rebuild_point(node_name, point, old_ranks[point])
                else:
                    self._add_point(node_name, point)
                new_points.append(point)
            self._node_points[node_name] = new_points
        self._keys = sorted(self._ring.keys())

    def _remove_node(self, node_name):
        """Remove the given node from the continuum/ring.

        :param node_name: the node name.
        """
        if node_name not in self._nodes:
            raise KeyError(
                "node '{}' not found, available nodes: {}".format(node_name, self._nodes.keys())
            )
        # Resolve both lookups before mutating any state: the removal must
        # be all-or-nothing, otherwise a desync between `_nodes` and
        # `_node_points` would leave `_nodes` already mutated while still
        # raising an error that falsely claims the node was never found.
        points = self._node_points[node_name]
        candidates = self._candidates

        self._nodes.pop(node_name)
        self._node_points.pop(node_name)
        self._distribution.pop(node_name)
        for point in points:
            if point in candidates and node_name in candidates[point]:
                self._drop_point_contribution(node_name, point)
        self._keys = sorted(self._ring.keys())

    def get_candidates(self, point):
        """Return the candidates holding a ring point.

        :param point: the ring point to inspect.
        :returns: an ordered dict mapping each contributing node to the
            number of its vnodes at the point, from the first contributor
            to the current holder. An empty dict is returned for an
            unknown point.
        """
        return dict(self._candidates.get(point, {}))
