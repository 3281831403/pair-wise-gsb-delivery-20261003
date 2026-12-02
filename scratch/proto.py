import copy
import tomlkit
from tomlkit.items import Null, Whitespace

def reorder(arr, order):
    length = len(arr)
    norm = []
    seen = set()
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

    value_positions = [pos for pos, g in enumerate(arr._value)
                       if g.value is not None and not isinstance(g.value, Null)]
    selected_positions = [value_positions[i] for i in norm]
    selected_set = set(selected_positions)
    selected_groups = [copy.copy(arr._value[pos]) for pos in selected_positions]

    new_groups = []
    si = 0
    for pos, g in enumerate(arr._value):
        if pos in selected_set:
            new_groups.append(selected_groups[si])
            si += 1
        elif g.value is None or isinstance(g.value, Null):
            new_groups.append(g)  # structural group stays put

    # fix leading indent of the first rendered group
    if new_groups:
        first = new_groups[0]
        if first.indent is not None and "\n" not in first.indent.s:
            first.indent = None

    # fix commas: find last value-bearing group position
    last_value_idx = max(
        (k for k, g in enumerate(new_groups)
         if g.value is not None and not isinstance(g.value, Null)),
        default=-1,
    )
    multiline = arr._multiline or any(
        g.indent is not None and "\n" in g.indent.s for g in new_groups
    )
    for k, g in enumerate(new_groups):
        if g.value is None or isinstance(g.value, Null):
            continue
        if k == last_value_idx and not multiline:
            g.comma = None
        elif g.comma is None:
            g.comma = Whitespace(",")

    arr._value = new_groups
    # rebuild list values
    list.clear(arr)
    list.extend(arr, [g.value for pos, g in enumerate(new_groups)
                      if g.value is not None and not isinstance(g.value, Null)])
    arr._reindex()


src = '''steps = [
    "run",  # before
    # group
    "ship",
    "run",  # after
]
'''
doc = tomlkit.parse(src)
arr = doc["steps"]
reorder(arr, [2, 0])
print(arr.as_string())
print("reparse:", tomlkit.parse("x=" + arr.as_string())["x"])
