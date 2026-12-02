import tomlkit

src = '''steps = [
    "run",  # before
    # group
    "ship",
    "run",  # after
]
'''
doc = tomlkit.parse(src)
arr = doc["steps"]
# manual: delete ship (index 1), then move first run (index 0) to end
del arr[1]
print("after del ship:")
print(repr(arr.as_string()))
first = arr.pop(0)
arr.append(first)
print("after move:")
print(repr(arr.as_string()))
print(arr.as_string())
print("reparse:", tomlkit.parse("x=" + arr.as_string())["x"] == ["run", "run"])
