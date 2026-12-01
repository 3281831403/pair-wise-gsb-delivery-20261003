import tenacity

events = []


def record(tag, rs):
    events.append(
        (tag, rs.attempt_number, rs.retry_object.statistics.get("attempt_number"))
    )


@tenacity.retry(
    retry=tenacity.retry_if_exception_type(RuntimeError),
    wait=tenacity.wait_fixed(0.01),
    stop=tenacity.stop_after_attempt(5),
    before=lambda rs: record("before", rs),
    after=lambda rs: record("after", rs),
    before_sleep=lambda rs: record("sleep", rs),
)
def work(depth=0):
    # First attempt fails; the retry path invokes a nested successful call of
    # the *same* decorated function (see tests/test_issue_478.py).
    if depth == 0 and not getattr(work, "_failed", False):
        work._failed = True
        raise RuntimeError("boom")
    if depth == 0:
        return work(depth=1)
    return "ok"


print("result:", work())
for e in events:
    print(e)
print("final statistics:", work.statistics)
