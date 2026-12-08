#!/usr/bin/env python3

from pantograph.server import Server
from pantograph.expr import Site
from pantograph.branch import BranchExplorer, CombineStatus


def existential_split(server, expr):
    root = server.goal_start(expr)
    split = server.goal_tactic(root, "apply Exists.intro")
    return server.goal_tactic(split, "apply And.intro", site=Site(goal_id=0))


if __name__ == "__main__":
    server = Server(options={"printDependentMVars": True})
    explorer = BranchExplorer(server, max_checkpoints=4)

    # Two branches share the existential witness. With a common witness (2)
    # both conjuncts hold and the combination continues to a complete proof.
    split = existential_split(server, "∃ (w : Nat), w ≤ 3 ∧ w ≥ 1")
    handle = explorer.open_split(split)

    explorer.advance(handle, 0, "exact 2", site=Site(goal_id=2))
    explorer.advance(handle, 0, "decide", site=Site(goal_id=0))
    explorer.advance(handle, 0, "decide", site=Site(goal_id=0))

    explorer.advance(handle, 1, "exact 2", site=Site(goal_id=2))
    explorer.advance(handle, 1, "decide", site=Site(goal_id=1))

    result = explorer.combine(handle, 0, 1)
    print("common witness:", result.status, "solved:", result.is_solved)
    assert result.status == CombineStatus.CONTINUES and result.is_solved

    # When the two branches pin the shared witness to incompatible values the
    # combination conflicts; the original branches stay available for a retry.
    bad_split = existential_split(server, "∃ (w : Nat), w ≤ 1 ∧ w ≥ 3")
    bad_handle = explorer.open_split(bad_split)
    explorer.advance(bad_handle, 0, "exact 0", site=Site(goal_id=2))
    explorer.advance(bad_handle, 0, "decide", site=Site(goal_id=0))
    explorer.advance(bad_handle, 1, "exact 3", site=Site(goal_id=2))
    explorer.advance(bad_handle, 1, "decide", site=Site(goal_id=1))

    clash = explorer.combine(bad_handle, 0, 1)
    print("incompatible witnesses:", clash.status, "->", clash.conflict)
    assert clash.status == CombineStatus.CONFLICT and clash.state is None
    print("open branch 0 still has:", [g.target for g in explorer.branch(bad_handle, 0).goals])
