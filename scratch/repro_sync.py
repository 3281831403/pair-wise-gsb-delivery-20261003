import tenacity

events = []


def record(tag, rs):
    events.append(
        (
            tag,
            rs.fn.__name__,
            rs.attempt_number,
            rs.retry_object.statistics["attempt_number"],
        )
    )


@tenacity.retry(
    retry=tenacity.retry_if_exception_type(RuntimeError),
    wait=tenacity.wait_fixed(0.01),
    stop=tenacity.stop_after_attempt(3),
    before=lambda rs: record("before", rs),
    after=lambda rs: record("after", rs),
    before_sleep=lambda rs: record("sleep", rs),
)
def outer():
    if not getattr(outer, "_failed", False):
        outer._failed = True
        raise RuntimeError("first outer failure")
    return inner()


@tenacity.retry(
    retry=tenacity.retry_if_exception_type(RuntimeError),
    stop=tenacity.stop_after_attempt(3),
    before=lambda rs: record("before", rs),
    after=lambda rs: record("after", rs),
)
def inner():
    return "inner-ok"


result = outer()
print("result:", result)
for e in events:
    print(e)
print("outer.statistics:", outer.statistics)
print("inner.statistics:", inner.statistics)
