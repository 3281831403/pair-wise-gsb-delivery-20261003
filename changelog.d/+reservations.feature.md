Added `AsyncLimiter.reserve()`, returning a `Reservation` that can later be
settled against the actually used amount (`Reservation.settle()`) or cancelled
(`Reservation.cancel()`); the unused, not-yet-leaked remainder is immediately
returned to the limiter. Settlement is idempotent and produces an inspectable
`ReservationResult`.
