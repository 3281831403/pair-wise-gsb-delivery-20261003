import tomlkit

cases = [
    ("x=[1, 2, 3]\n", [2, 0], "[3, 1]"),
    ("x=[1,2,3]\n", [2, 1, 0], "[3,2,1]"),
    ("x=[1, 2, 3]\n", [0, 1, 2], "[1, 2, 3]"),
    ("x=[1, 2, 3]\n", [2], "[3]"),
    ("x=[1, 2, 3]\n", [], "[]"),
    ("x=[]\n", [], "[]"),
]
for src, order, expected in cases:
    arr = tomlkit.parse(src)["x"]
    arr.reorder(order)
    got = arr.as_string()
    reparsed = list(tomlkit.parse("x=" + got)["x"])
    want = [tomlkit.parse(src)["x"][i] for i in order]
    status = "ok" if got == expected and reparsed == want else "BAD"
    print(status, repr(src), order, "->", repr(got))

# identity, not value: two equal strings stay distinguishable
src = 'steps = ["run", "ship", "run"]\n'
arr = tomlkit.parse(src)["steps"]
arr.reorder([2, 0])
print("identity reorder:", arr.as_string(), list(arr))

# untouched document isolation: two arrays in one doc, edit only one
src2 = "a = [1, 2, 3]\nb = [9, 8, 7]\n"
doc2 = tomlkit.parse(src2)
doc2["a"].reorder([2, 0])
print(doc2.as_string())

# negative index and errors
arr = tomlkit.parse("x=[10, 20, 30]\n")["x"]
arr.reorder([-1, -3])
print("negative:", arr.as_string())
for bad in ([3], [-4], [0, 0]):
    a = tomlkit.parse("x=[1,2,3]\n")["x"]
    try:
        a.reorder(bad)
        print(bad, "NO ERROR")
    except (IndexError, ValueError) as e:
        print(bad, type(e).__name__)
