#!/usr/bin/env python3
"""Generate the 200 per-request blocks of ``quota_reads.v``.

Each request gets its own premise lemma and its own concrete reading, so two
requests that produce the same prefix can never be confused downstream: the
guarantees are looked up under the request they belong to.

The generator is intentionally tiny and deterministic; rerunning it rewrites
the marked region of ``quota_reads.v`` byte for byte.
"""

from pathlib import Path

N_REQUESTS = 200

# Every quota from 0 to 7 is exercised against sources of length 0 to 4,
# so the four boundary shapes (zero quota, empty source, exact read, overshoot)
# each recur many times across the 200 requests.
QUOTA_MOD = 8
LENGTH_MOD = 5

BEGIN = "(* BEGIN GENERATED REQUESTS *)"
END = "(* END GENERATED REQUESTS *)"


def list_literal(length: int) -> str:
    if length == 0:
        return "([]:list nat)"
    return "[" + ";".join(str(i + 1) for i in range(length)) + "]"


def request_block(index: int) -> str:
    quota = index % QUOTA_MOD
    length = index % LENGTH_MOD
    source = list_literal(length)
    name = f"request_{index:03d}"
    saturated = length <= quota
    lines = [
        f"Module {name}.",
        f"  Definition quota := {quota}.",
        f"  Definition source : list nat := {source}.",
        "",
        "  (* Premise: does the quota reach the tail? *)",
        f"  Example premise : Nat.leb (length source) quota = {str(saturated).lower()}.",
        "  Proof. reflexivity. Qed.",
        "",
        "  (* The concrete reading of this round. *)",
        f"  Example reading : firstn quota source = {expected(quota, length)}.",
        "  Proof. reflexivity. Qed.",
        "",
        "  (* Reusable bound: the reading <= quota. *)",
        "  Example bound : length (firstn quota source) <= quota.",
        "  Proof. apply firstn_le_length. Qed.",
        "End " + name + ".",
    ]
    return "\n".join(lines)


def expected(quota: int, length: int) -> str:
    taken = min(quota, length)
    if taken == 0:
        return "([]:list nat)"
    return "[" + ";".join(str(i + 1) for i in range(taken)) + "]"


def render() -> str:
    blocks = "\n\n".join(request_block(i) for i in range(N_REQUESTS))
    return f"{BEGIN}\n{blocks}\n{END}"


def main() -> None:
    target = Path(__file__).with_name("quota_reads.v")
    text = target.read_text()
    head, rest = text.split(BEGIN, 1)
    _, tail = rest.split(END, 1)
    target.write_text(head + render() + tail)


if __name__ == "__main__":
    main()
