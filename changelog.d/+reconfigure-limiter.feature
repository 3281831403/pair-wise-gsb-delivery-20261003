Added ``AsyncLimiter.reconfigure()`` to switch a limiter to new rate
settings in place. The ledger is settled at the old rate before the switch
and the outstanding balance carries over; waiting requests that can never
fit the new limit fail with ``ImpossibleCapacityError`` and cancelled
requests are pruned. Invalid settings raise ``ReconfigurationError`` and
leave the limiter running unchanged, while ``AsyncLimiter.reconfigured``
reports whether a switch has taken effect.
