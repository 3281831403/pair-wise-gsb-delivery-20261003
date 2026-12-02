import sys; sys.path.insert(0, "scratch")
from proto2 import reorder
import tomlkit

# structural group only after removing all values
src = "x=[\n 1,\n # note\n 2,\n]\n"
arr = tomlkit.parse(src)["x"]
reorder(arr, [1])
print("structural-only:", repr(arr.as_string()))
print("reparse:", list(tomlkit.parse("x=" + arr.as_string())["x"]))

# negative index
arr2 = tomlkit.parse("x=[10, 20, 30]\n")["x"]
reorder(arr2, [-1, -3])
print("negative:", arr2.as_string())

# errors
for bad in ([3], [-4], [0, 0], [1, 1]):
    a = tomlkit.parse("x=[1,2,3]\n")["x"]
    try:
        reorder(a, bad)
        print(bad, "NO ERROR (bad)")
    except (IndexError, ValueError) as e:
        print(bad, type(e).__name__, e)
