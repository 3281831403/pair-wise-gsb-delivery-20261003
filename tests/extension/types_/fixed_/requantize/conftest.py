import os


# Scratch directories created by the RTL simulation test live under a name
# starting with an underscore; never let pytest try to collect them.
collect_ignore_glob = ["_tmp_requantize*", "_tmp_requantize*/*"]

# Also cover the older in-tree scratch layout if it is ever created.
collect_ignore = [
    name for name in os.listdir(os.path.dirname(os.path.abspath(__file__)))
    if name.startswith("_tmp_requantize")
]
