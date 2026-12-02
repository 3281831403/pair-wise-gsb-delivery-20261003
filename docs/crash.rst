When tests crash
================

If a test crashes a worker, pytest-xdist will automatically restart that worker
and report the test’s failure. You can use the ``--max-worker-restart`` option
to limit the number of worker restarts that are allowed, or disable restarting
altogether using ``--max-worker-restart 0``.

When using ``--dist=loadscope`` (or the related ``loadfile`` and ``loadgroup``
distributions), you can opt in to ``--loadscope-crash-takeover``. In this mode,
only tests which were dispatched to the crashed worker but had not started yet
are reassigned. Tests which already produced reports keep those results, while
the test which was running when the worker was lost is reported through the
usual worker-crash report and is not run again. The reassigned tests may be
executed by a different worker, so scope fixtures are set up again there.

Without ``--loadscope-crash-takeover``, the previous behavior is preserved: the
unfinished scope is requeued, including the crashed test, and the
``pytest_handlecrashitem`` hook can customize how that crash item is handled.
