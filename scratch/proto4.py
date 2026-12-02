import sys; sys.path.insert(0, "scratch")
from proto2 import reorder, _is_value_group
import tomlkit

src = "x=[\n 1,\n # note\n 2,\n]\n"
arr = tomlkit.parse(src)["x"]
reorder(arr, [1])
for i, g in enumerate(arr._value):
    print(i, "indent=", repr(g.indent.s if g.indent is not None else None),
          "value=", repr(g.value.as_string() if g.value is not None else None),
          "comma=", repr(g.comma.s if g.comma is not None else None),
          "comment=", repr(g.comment.as_string() if g.comment is not None else None))
