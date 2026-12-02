import tomlkit

for src in ["x=[1, 2, 3]\n",
            "x=[1,2,3]\n",
            "x=[1, # note\n 2, 3]\n",
            "x=[\n 1,\n 2,\n 3,\n]\n"]:
    arr = tomlkit.parse(src)["x"]
    print("SRC:", repr(src))
    for i, g in enumerate(arr._value):
        print("  ", i,
              "indent=", repr(g.indent.s if g.indent is not None else None),
              "value=", repr(g.value.as_string() if g.value is not None else None),
              "comma=", repr(g.comma.s if g.comma is not None else None),
              "comment=", repr(g.comment.as_string() if g.comment is not None else None))
    print("   index_map", arr._index_map)
