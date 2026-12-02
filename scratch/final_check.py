import tomlkit
src = (
    "steps = [\n"
    '    "run",  # before\n'
    "    # group\n"
    '    "ship",\n'
    '    "run",  # after\n'
    "]\n"
)
doc = tomlkit.parse(src)
doc["steps"].reorder([2, 0])  # original indices: run=0, ship=1, run=2
print(doc.as_string())
assert list(tomlkit.parse(doc.as_string())["steps"]) == ["run", "run"]
print("round-trip order OK")
