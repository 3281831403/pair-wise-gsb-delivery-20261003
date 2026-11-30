# Futures

::: pykka.Future

## Collecting futures with a shared deadline

A group of futures often represents a single business request whose whole
wait should share one budget. Create a [`Deadline`][pykka.Deadline] and pass
it to [`get_all()`][pykka.get_all]; every wait then spends only the time
still remaining, so nested collection layers handed the same deadline all
draw from the same budget:

```python
import pykka

deadline = pykka.Deadline.after(5)

try:
    results = pykka.get_all(futures, deadline=deadline)
except pykka.DeadlineExceeded as exc:
    # Values collected before the budget ran out, in input order.
    results = exc.results
    # Futures that were still incomplete; they are not cancelled.
    for future in exc.unfinished:
        ...  # keep waiting or handle later
```

The classic per-future behavior is unchanged: pass `timeout=` instead and
each future independently gets that many seconds, raising
[`Timeout`][pykka.Timeout]. A future that itself encapsulates a `Timeout`
exception keeps raising it and is never confused with the shared deadline
running out.

::: pykka.Deadline

::: pykka.get_all
