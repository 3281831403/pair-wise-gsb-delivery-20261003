#!/usr/bin/env python3
"""Small Pantograph helper for checking Lean files and stepping through goals."""
import sys
from pathlib import Path

from pantograph.server import Server


def check(server: Server, path: Path) -> int:
    code = path.read_text(encoding="utf-8")
    read_header = code.lstrip().startswith("import")
    try:
        units = server.check_compile(code, new_constants=True, read_header=read_header)
    except Exception as exc:
        print(f"ERROR: {exc}")
        return 1
    failed = False
    for unit in units:
        for msg in unit.messages:
            print(f"{msg.pos.line}:{msg.pos.column}: {msg.severity.name}: {msg.data}")
            if msg.severity.name == "ERROR":
                failed = True
    if not failed:
        print(f"OK: {path} ({len(units)} units)")
        return 0
    return 1


def prove(server: Server, statement: str, tactics: list[str]) -> int:
    state = server.goal_start(statement)
    print(f"goal: {state.goals[0].target}")
    for tactic in tactics:
        try:
            state = server.goal_tactic(state, tactic=tactic)
        except Exception as exc:
            print(f"TACTIC FAILED ({tactic}): {exc}")
            return 1
        print(f"after `{tactic}`: {len(state.goals)} goal(s)")
        for goal in state.goals:
            print(f"  - {goal.target}")
    if not state.goals:
        print("PROVED")
        return 0
    print("UNFINISHED GOALS REMAIN")
    return 1


def main() -> int:
    server = Server(imports=["Init"])
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    mode = sys.argv[1]
    if mode == "check":
        return check(server, Path(sys.argv[2]))
    if mode == "prove":
        return prove(server, sys.argv[2], sys.argv[3:])
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
