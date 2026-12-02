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
arr.reorder([2, 0])
out = doc.as_string()
print(out)
print("reparse order:", list(tomlkit.parse(out)["steps"]))
assert out == '''steps = [
    "run",  # after
    # group
    "run",  # before
]
'''
print("EXACT MATCH")
