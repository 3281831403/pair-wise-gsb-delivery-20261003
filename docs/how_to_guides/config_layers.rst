.. _how_to_config_layers:

Layered configuration preview
============================

Hypercorn can read configuration from three places, in ascending order of
precedence:

#. the **base** configuration file (the ``--config`` file, TOML/Python);
#. the **runtime** override present at the deployment/runtime location
   (``--runtime-config`` / ``--override-config``);
#. the **command line** fields explicitly passed to the process.

The classic ``Config.from_toml``, ``Config.from_pyfile``,
``Config.from_object`` and ``Config.from_mapping`` entry points still work
unchanged.  For operations that need to know *which layer* produced a value,
use :func:`hypercorn.config_layers.preview_config`, which builds a read-only
:class:`~hypercorn.config_layers.LayeredConfig` preview.

Preview result
--------------

The preview holds the normalized :class:`~hypercorn.config.Config` as
``preview.config`` and a ``FieldTrace`` for every field in
``preview.traces`` (also available as ``preview.fields``).  Each trace reports:

* ``value`` / ``final_value`` -- the normalized final value;
* ``adopted_layer`` (``base``, ``runtime``, ``cli`` or ``default``) -- the
  layer that supplied the winning declaration;
* ``status`` -- ``default``, ``declared``, ``overridden`` or ``cleared``;
* ``raw`` -- the original declaration at the adopted layer (for example
  ``"/mount/"`` before the ``root_path`` trailing-slash normalization);
* ``declarations`` -- every layer's mention of the field, including
  ``absent`` entries;
* ``overridden_values`` / ``overridden_value`` -- the lower-layer values that
  were shadowed;
* ``compare()`` -- a ``layer -> {raw, value, state}`` mapping for comparing
  the same field across layers.

Three ways a field can be "not a normal value" are kept distinct:

* **Explicit clear** -- a layer declares an empty list, e.g.
  ``server_names = []``.  This wins over the base list and the trace status
  is ``cleared``.  The :data:`~hypercorn.config_layers.CLEAR` sentinel marks
  the same intent in a mapping.
* **Withdraw this layer's override** -- pass the
  :data:`~hypercorn.config_layers.WITHDRAW` sentinel as a layer value, or
  call :meth:`hypercorn.config_layers.ConfigLayer.withdraw`.  The layer is
  recorded as ``withdrawn`` and resolution falls through to the lower layer.
* **Not mentioned at all** -- the key is absent from the layer mapping, so the
  declaration state is ``absent`` and the lower value is inherited.

Validation and publishing
-------------------------

The preview runs structured validation (for example a negative
``workers``, an unknown ``worker_class``, or the combination
``use_reloader = true`` with ``workers = 0`` which raises
``Cannot reload without workers`` at run time).  ``preview.ok`` is ``True``
only when there are no error-severity issues; ``preview.report()`` renders a
human-readable provenance report and ``preview.to_json()`` /
``preview.to_dict()`` give the machine-readable form.

A preview never starts the server.  Use
:func:`hypercorn.config_layers.publish_preview` (or
:meth:`LayeredConfig.publish`) to activate a valid preview through an
activator callable (``hypercorn.run.run`` by default).  An invalid preview is
not activated: the activator is not called and the currently effective
configuration keeps running until the inputs are fixed and a new preview is
published.  :class:`~hypercorn.config_layers.ConfigurationRelease` keeps the
last published ``active_config`` for this release flow; tests can pass a
local stub as the activator.

Example
-------

Given a base file ``base.toml``::

    server_names = ["base.example.com"]
    root_path = "/mount/"

and a runtime override ``runtime.toml``::

    server_names = []
    workers = 0

the command line explicitly enables the reloader (the run mode) but does not
mention ``server_names``::

    from unittest.mock import Mock

    from hypercorn.config_layers import ConfigurationRelease, preview_config

    preview = preview_config(
        base="base.toml",
        runtime="runtime.toml",
        cli={"use_reloader": True},
    )

    preview.trace("server_names").status
    # "cleared" -- the runtime layer explicitly emptied the list
    preview.trace("server_names").adopted_layer
    # "runtime"
    preview.trace("server_names").overridden_value
    # ["base.example.com"]
    preview.trace("root_path").value
    # "/mount" -- the base mount prefix is normalized and retained
    preview.ok
    # False -- the workers=0 + use_reloader combination is invalid
    [issue.code for issue in preview.errors]
    # ["reload_without_workers"]

    activator = Mock()  # local activation stub
    release = ConfigurationRelease(activator=activator)
    release.publish(preview)
    activator.called
    # False -- the invalid preview does not replace the active config

After fixing ``runtime.toml`` (``workers = 1``) and rebuilding with the same
inputs, ``preview.ok`` is ``True`` and ``release.publish(preview)`` calls the
activator with the normalized :class:`~hypercorn.config.Config` whose
``server_names`` is ``[]`` and ``root_path`` is ``"/mount"``.

Command line
------------

The same layered preview is available from the ``hypercorn`` command::

    hypercorn --preview \
        --config base.toml \
        --runtime-config runtime.toml \
        --reload \
        asgi:App

Add ``--preview-json`` for JSON output.  The command prints the provenance
report and exits with status ``0`` when the preview is valid and ``1`` when
it contains validation errors; it never starts the server.  Without
``--preview`` the command behaves exactly as before and runs the server.
