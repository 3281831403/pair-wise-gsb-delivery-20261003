import tenacity


@tenacity.retry(stop=tenacity.stop_after_attempt(3))
def once() -> int:
    return 1


once()
view = once.statistics
print("keys:", sorted(view.keys()))
print("items keys:", sorted(k for k, _ in view.items()))
print("values count:", len(list(view.values())))
print("copy:", type(view.copy()).__name__, dict(view.copy()))
print("setdefault:", view.setdefault("attempt_number", 999))


# During an in-flight call, items()/keys() must follow the live context too.
@tenacity.retry(stop=tenacity.stop_after_attempt(3))
def live() -> int:
    keys = list(live.statistics.keys())
    assert "attempt_number" in keys, keys
    items = dict(live.statistics.items())
    assert items["attempt_number"] == 1
    return 7


assert live() == 7
print("in-flight keys/items ok")
