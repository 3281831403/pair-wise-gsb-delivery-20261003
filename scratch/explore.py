import tomlkit
from tomlkit.items import Null

src = '''steps = [
    "run",  # before
    # group
    "ship",
    "run",  # after
]
'''
doc = tomlkit.parse(src)
arr = doc["steps"]
print("=== as_string ===")
print(arr.as_string())
print("=== groups ===")
for i, g in enumerate(arr._value):
    print(i, "indent=", repr(g.indent.s if g.indent is not None else None),
          "value=", repr(g.value.as_string() if g.value is not None else None),
          "comma=", repr(g.comma.s if g.comma is not None else None),
          "comment=", repr(g.comment.as_string() if g.comment is not None else None))
print("=== index_map ===", arr._index_map)
print("=== list ===", list(arr))
