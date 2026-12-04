``Queue.shutdown()`` (and the sync/async proxies) now returns a frozen
``ShutdownResult`` receipt that distinguishes buffered items discarded by an
immediate shutdown from items already handed to consumers but not yet
acknowledged with ``task_done()``. The receipt is produced once and returned by
every retry or concurrent shutdown, while ``join()`` keeps waiting for the
in-flight consumers; unacknowledged items are logged and are not marked failed.
