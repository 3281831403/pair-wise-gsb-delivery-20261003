import tomlkit

def show(arr, label):
    print("---", label)
    for i, g in enumerate(arr._value):
        print(i, "indent=", repr(g.indent.s if g.indent is not None else None),
              "value=", repr(g.value.as_string() if g.value is not None and g.value.as_string() else None),
              "comma=", repr(g.comma.s if g.comma is not None else None),
              "comment=", repr(g.comment.as_string() if g.comment is not None else None))
    print("index_map", arr._index_map)

src = '''steps = [
    "run",  # before
    # group
    "ship",
    "run",  # after
]
'''
doc = tomlkit.parse(src)
arr = doc["steps"]
show(arr, "initial")
del arr[1]
show(arr, "after del ship")
first = arr.pop(0)
print("popped:", repr(first))
show(arr, "after pop(0)")
arr.append(first)
show(arr, "after append")
print(arr.as_string())
