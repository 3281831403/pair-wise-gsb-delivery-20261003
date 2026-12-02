import copy
import tomlkit
from tomlkit.items import Null, Whitespace

def _is_value_group(g):
    return g.value is not None and not isinstance(g.value, Null)

def reorder(arr, order):
    length = len(arr)
    norm, seen = [], set()
    for raw in order:
        i = int(raw)
        if i < 0:
            i += length
        if not 0 <= i < length:
            raise IndexError("array index out of range")
        if i in seen:
            raise ValueError(f"duplicate index in order: {i}")
        seen.add(i)
        norm.append(i)

    value_positions = [p for p, g in enumerate(arr._value) if _is_value_group(g)]
    selected_positions = [value_positions[i] for i in norm]
    selected_set = set(selected_positions)
    selected_groups = [copy.copy(arr._value[p]) for p in selected_positions]

    new_groups, si = [], 0
    for pos, g in enumerate(arr._value):
        if pos in selected_set:
            new_groups.append(selected_groups[si]); si += 1
        elif not _is_value_group(g):
            new_groups.append(g)

    # detect single-line separator used between value groups
    sep = ""
    for g in arr._value:
        if _is_value_group(g) and g.indent is not None and "\n" not in g.indent.s and g.indent.s.strip() == "":
            sep = g.indent.s
            break

    rendered = 0
    for g in new_groups:
        if not _is_value_group(g):
            continue
        if rendered == 0:
            if g.indent is not None and "\n" not in g.indent.s:
                g.indent = None
        else:
            if g.indent is None or "\n" not in g.indent.s:
                g.indent = Whitespace(sep) if sep else None
        rendered += 1

    last_value_idx = max((k for k, g in enumerate(new_groups) if _is_value_group(g)), default=-1)
    multiline = arr._multiline or any(g.indent is not None and "\n" in g.indent.s for g in new_groups)
    for k, g in enumerate(new_groups):
        if not _is_value_group(g):
            continue
        if k == last_value_idx and not multiline:
            g.comma = None
        elif g.comma is None:
            g.comma = Whitespace(",")

    arr._value = new_groups
    list.clear(arr)
    list.extend(arr, [g.value for g in new_groups if _is_value_group(g)])
    arr._reindex()


cases = [
    ("x=[1, 2, 3]\n", [2, 0]),
    ("x=[1,2,3]\n", [2, 1, 0]),
    ("x=[1, 2, 3]\n", [0, 1, 2]),
    ("x=[1, 2, 3]\n", [2]),
    ("x=[1, 2, 3]\n", []),
    ("x=[1, # note\n 2, 3]\n", [2, 0]),
    ("x=[\n 1,\n 2,\n 3,\n]\n", [2, 0]),
    ("x=[]\n", []),
]
for src, order in cases:
    arr = tomlkit.parse(src)["x"]
    reorder(arr, order)
    out = arr.as_string()
    reparsed = list(tomlkit.parse("x=" + out)["x"])
    expected = [tomlkit.parse(src)["x"][i] for i in order]
    print(("ok " if reparsed == expected else "BAD"), repr(src), order, "->", repr(out))
