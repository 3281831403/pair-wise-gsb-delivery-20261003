import copy, sys
sys.path.insert(0, "scratch")
from proto import reorder
import tomlkit

cases = [
    ("x=[1, 2, 3]\n", [2, 0]),       # reorder + delete middle, single line
    ("x=[1,2,3]\n", [2, 1, 0]),       # full reverse tight
    ("x=[1, 2, 3]\n", [0, 1, 2]),    # keep all same order
    ("x=[1, 2, 3]\n", [2]),          # keep one
    ("x=[1, 2, 3]\n", []),           # delete all
    ("x=[1, # note\n 2, 3]\n", [2, 0]),
    ("x=[\n 1,\n 2,\n 3,\n]\n", [2, 0]),
]
for src, order in cases:
    doc = tomlkit.parse(src)
    arr = doc["x"]
    reorder(arr, order)
    out = arr.as_string()
    reparsed = tomlkit.parse("x=" + out)["x"]
    expected = [tomlkit.parse(src)["x"][i] for i in order]
    ok = reparsed == expected
    print("SRC", repr(src), "order", order, "ok" if ok else "MISMATCH")
    print(out)
    print("reparsed:", list(reparsed), "expected:", expected)
    print("-" * 30)
