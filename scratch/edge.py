import tomlkit

# docstring example
a = tomlkit.item(["a", "b", "c"])
a.reorder([2, 0])
print("docstring:", a.as_string())

# multiple standalone comments + delete first value
src = "x=[\n  1,\n  # c1\n  2,\n  # c2\n  3,\n]\n"
arr = tomlkit.parse(src)["x"]
arr.reorder([2, 1])
print(arr.as_string())
print("reparse:", list(tomlkit.parse("x=" + arr.as_string())["x"]))

# leading standalone comment, keep only later values
src2 = "x=[\n  # header\n  1,\n  2,\n]\n"
arr2 = tomlkit.parse(src2)["x"]
arr2.reorder([1])
print(arr2.as_string())
print("reparse:", list(tomlkit.parse("x=" + arr2.as_string())["x"]))

# round trip keeps identity references
doc = tomlkit.parse('steps = ["run", "ship", "run"]\n')
v0 = doc["steps"][0]
v2 = doc["steps"][2]
doc["steps"].reorder([2, 0])
print("identity preserved:", doc["steps"][0] is v2, doc["steps"][1] is v0)
