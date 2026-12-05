.. _dispatch_apps:

Dispatch to multiple ASGI applications
======================================

It is often useful serve multiple ASGI applications at once, under
differing root paths. Hypercorn does not support this directly, but
the ``DispatcherMiddleware`` included with Hypercorn can. This
middleware allows multiple applications to be served on different
mounts.

The ``DispatcherMiddleware`` takes a dictionary of applications keyed
by the root path. The order of entry in this dictionary is important,
as the root paths will be checked in this order. Hence it is important
to add ``/a/b`` before ``/a`` or the latter will match everything
first. Also note that the root path should not include the trailing
slash.

An example usage is to to serve a graphql application alongside a
static file serving application. Using the graphql app is called
``graphql_app`` serving everything with the root path ``/graphql`` and
a static file app called ``static_app`` serving everything else i.e. a
root path of ``/`` the ``DispatcherMiddleware`` can be setup as,

.. code-block:: python

    from hypercorn.middleware import DispatcherMiddleware

    dispatcher_app = DispatcherMiddleware({
        "/graphql": graphql_app,
        "/": static_app,
    })

which can then be served by hypercorn,

.. code-block:: shell

    $ hypercorn module:dispatcher_app

Lifespan policies per mount
---------------------------

The plain ``DispatcherMiddleware`` only reports startup once every
mount is ready. The ``LifespanDispatcher`` instead lets each mount
declare its own lifespan policy with a ``MountSpec``:

.. code-block:: python

    from hypercorn.middleware import LifespanDispatcher, MountSpec

    dispatcher_app = LifespanDispatcher(
        {
            # Critical mounts: if startup fails, the whole startup fails
            # after the already ready mounts have been shut down cleanly.
            "/api": MountSpec(api_app, required=True),
            # Optional internal state page: a failure retires this mount
            # and the rest keep serving.
            "/status": MountSpec(status_app, required=False),
            # A mount that never answers is bounded by its own deadline.
            "/slow": MountSpec(slow_app, required=False, startup_timeout=5.0),
        },
        report_path="lifespan-report.json",
    )

Bare applications are accepted as shorthand for a required mount
without a startup deadline, so omitting the policies keeps the normal
startup and shutdown behaviour. The outer lifespan always emits exactly
one startup verdict. Requests routed to a retired mount receive a
``503`` response whose ``x-lifespan-mount-status`` header and body
describe the deactivation reason.

``dispatcher_app.report`` holds a ``LifespanReport`` with the verdict
and, for every mount, its final status, failure reason, traceback, the
control intents actually sent and the full event course. Passing
``report_path`` additionally persists this report as JSON once the
lifespan ends.
