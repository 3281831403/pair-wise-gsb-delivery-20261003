"""Directed reuse between two short goals.

The general lemma does not need the extra premise.  The local lemma has an
extra premise and its one-line proof uses it, so reuse works only in the
general -> local direction.
"""

from pantograph import (
    ComparisonBudget,
    ReuseCandidate,
    ReuseStatus,
    Server,
)


def candidate(server: Server, theorem: str, intros: str, proof: str):
    state0 = server.goal_start(theorem)
    state1 = server.goal_tactic(state0, tactic=intros)
    if len(state1.goals) != 1:
        raise RuntimeError(f"expected one goal, got {state1.goals}")
    return ReuseCandidate(state1, state1.goals[0], proof=proof)


def main():
    with Server() as server:
        general = candidate(
            server,
            "forall (a : Type) (s : a -> Prop) (x : a), s x -> s x ∨ s x",
            "intro a s x h",
            "Or.inl h",
        )
        local = candidate(
            server,
            "forall (a : Type) (s : a -> Prop) (x : a), "
            "s x -> s x ∨ s x -> s x ∨ s x",
            "intro a s x h h2",
            "h2",
        )

        report = server.goal_compare(
            general,
            local,
            budget=ComparisonBudget(max_steps=8, timeout_ms=2000),
        )
        print(report)
        print("forward:", report.forward.as_dict())
        print("reverse:", report.reverse.as_dict())

        if report.forward.status is ReuseStatus.REUSABLE:
            print("proof to fill:", report.forward.proof_to_fill)
            print(
                "target-only premises in the declaration:",
                report.forward.extra_premise_names,
            )
            print(
                "premises that would have to be added:",
                report.forward.added_premise_names,
            )
            print(
                "the local target is closed:",
                report.forward.closed_state.is_solved,
            )


if __name__ == "__main__":
    main()
