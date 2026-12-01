import pickle

import tenacity


# 1. Equality against a plain dict still works (dict.__eq__ reads storage).
@tenacity.retry(stop=tenacity.stop_after_attempt(3))
def once() -> int:
    return 1


once()
print(
    "eq plain dict:",
    once.statistics
    == {
        "start_time": once.statistics["start_time"],
        "attempt_number": 1,
        "idle_for": 0,
        "delay_since_first_attempt": 0,
    },
)
print("len/keys:", len(once.statistics), sorted(once.statistics))
print("get missing default:", once.statistics.get("nope", "def"))
print("contains:", "attempt_number" in once.statistics, "missing" in once.statistics)
print("repr:", repr(once.statistics))


# 2. Pickling a controller created via the decorator still works.
data = pickle.dumps(once.retry)
restored = pickle.loads(data)
print("pickle restored type:", type(restored).__name__)


# 3. retry_with keeps statistics isolated per returned wrapper.
@tenacity.retry(stop=tenacity.stop_after_attempt(5))
def flaky() -> int:
    flaky.calls += 1
    if flaky.calls < 3:
        raise RuntimeError
    return flaky.calls


flaky.calls = 0
one_shot = flaky.retry_with(stop=tenacity.stop_after_attempt(1))
try:
    one_shot()
except tenacity.RetryError:
    pass
print("one_shot stats:", one_shot.statistics["attempt_number"])
flaky()
print("flaky stats:", flaky.statistics["attempt_number"])


# 4. Nested different decorated functions: views stay independent at rest.
@tenacity.retry(stop=tenacity.stop_after_attempt(3))
def inner() -> str:
    return "i"


@tenacity.retry(
    retry=tenacity.retry_if_exception_type(RuntimeError),
    stop=tenacity.stop_after_attempt(3),
)
def outer() -> str:
    if not getattr(outer, "f", False):
        outer.f = True
        raise RuntimeError
    return inner()


print("nested result:", outer())
print("outer final:", outer.statistics["attempt_number"])
print("inner final:", inner.statistics["attempt_number"])
