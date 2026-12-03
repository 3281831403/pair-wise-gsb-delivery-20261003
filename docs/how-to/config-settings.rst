#######################
 Backend Configuration
#######################

The ``--config-setting`` (or ``-C``) flag passes options to your `build backend
<https://packaging.python.org/en/latest/glossary/#term-Build-Backend>`_. Consult your backend's documentation for the
settings it accepts; the examples below illustrate how to pass them through build.

Settings also apply when generating metadata with ``--metadata``, including when the backend needs to build a wheel to
obtain its metadata.

**************
 Basic syntax
**************

The basic syntax is:

.. code-block:: console

    $ python -m build -C KEY=VALUE

Or for options without values:

.. code-block:: console

    $ python -m build -C KEY=

.. note::

    build also accepts the bare ``-C KEY`` form (without ``=``) and reads it as ``-C KEY=``, but warns you because pip
    rejects it. Write ``-C KEY=`` to keep the command working in both tools.

Multiple settings can be provided:

.. code-block:: console

    $ python -m build -C KEY1=VALUE1 -C KEY2=VALUE2

.. raw:: html

    <span id="id1"></span>

************
 Setuptools
************

Setuptools requires a special ``--build-option`` wrapper for most settings.

Build numbers
=============

To add a build number to your wheel:

.. code-block:: console

    $ python -m build --wheel \
        -C--build-option=bdist_wheel \
        -C--build-option=--build-number \
        -C--build-option=123

This creates a wheel named ``package-1.0.0-123-py3-none-any.whl``.

Compiler selection
==================

To specify a compiler on Windows:

.. code-block:: console

    $ python -m build \
        -C--build-option=build_ext \
        -C--build-option=--compiler \
        -C--build-option=mingw32

.. note::

    Each argument must be a separate ``-C`` flag. Setuptools processes these as separate command-line arguments.

Getting help
============

To see available setuptools build options:

.. code-block:: console

    $ python -m build -C--build-option=--help

*******************
 scikit-build-core
*******************

scikit-build-core uses a more intuitive dotted syntax.

CMake options
=============

.. code-block:: console

    $ python -m build \
        -Ccmake.define.BUILD_TESTING=OFF \
        -Ccmake.define.CMAKE_BUILD_TYPE=Release

.. _scikit-build-core-logging:

Logging
=======

For example, scikit-build-core uses ``logging.level`` to control its own logging:

.. code-block:: console

    $ python -m build -Clogging.level=INFO

To also show compiler commands, enable ``build.verbose``:

.. code-block:: console

    $ python -m build --wheel -Cbuild.verbose=true -Clogging.level=INFO

For build's own output controls, see :ref:`build-verbosity`. See the `scikit-build-core verbosity documentation
<https://scikit-build-core.readthedocs.io/en/stable/configuration/index.html#verbosity>`_ for details.

Install target
==============

.. code-block:: console

    $ python -m build -Cinstall.strip=false

Multiple options:

.. code-block:: console

    $ python -m build \
        -Clogging.level=DEBUG \
        -Ccmake.define.USE_CUDA=ON \
        -Cinstall.components=runtime

**************
 meson-python
**************

Meson-python passes options directly to meson.

Setup options
=============

.. code-block:: console

    $ python -m build -Csetup-args=-Doption=value

Compile options
===============

.. code-block:: console

    $ python -m build \
        -Csetup-args=-Dbuildtype=release \
        -Csetup-args=-Db_ndebug=true

***********
 hatchling
***********

Hatchling supports various build options.

Reproducible builds
===================

.. code-block:: console

    $ python -m build -Creproducible=true

Shared data
===========

.. code-block:: console

    $ python -m build -Cshared-data=/custom/path

***********
 flit-core
***********

Flit-core has minimal configuration options as it focuses on simplicity.

*************
 poetry-core
*************

Poetry-core currently does not support configuration settings via the command line.

*************************
 Using ``--config-json``
*************************

For complex nested configuration, use ``--config-json`` instead:

.. code-block:: console

    $ python -m build --config-json='{"cmake": {"define": {"VAR1": "value1", "VAR2": "value2"}}}'

This is particularly useful in CI/CD scripts where configuration can be generated programmatically.

.. note::

    ``--config-setting`` and ``--config-json`` cannot be used together unless ``--layered-config`` is
    passed; see :ref:`layered-config-settings`.

.. _layered-config-settings:

********************************
 Layered configuration plans
********************************

A shared JSON configuration can act as the baseline for several release lines, while per-target
``--config-setting`` flags add the settings that differ for one invocation. Pass ``--layered-config`` to
merge the JSON object (the lower-priority baseline layer) with the CLI settings (the highest-priority
layer) into one snapshot that is used for both the build dependency query and the actual build.

Repeated CLI keys are collected into lists in command-line order. When the same key is a list in both
layers the lists are concatenated in layer and occurrence order: a baseline ``["a", "b"]`` together with
``-Clist=c -Clist=d`` resolves to ``["a", "b", "c", "d"]``. Ordinary single values are overridden by the
higher-priority layer. JSON values keep their native types -- an explicit ``null`` is preserved and stays
distinguishable from a key that was never provided -- and the backend still validates the resulting format.

Use ``--config-merge-policy KEY=append|replace`` to declare how a repeatable key is merged:

.. code-block:: console

    $ python -m build --layered-config \
        --config-json='{"list": ["a", "b"], "optional": null}' \
        -Clist=c -Clist=d \
        --config-merge-policy=list=append

``append`` concatenates the lower-layer list with the higher-layer values (the default when both layers
provide lists); ``replace`` lets the higher-priority value win even when the baseline is a list. A list
versus scalar shape conflict without a matching policy raises an error naming the setting key and the
conflicting layers. The plan is built from deep copies, so mutating the baseline after the plan is created
does not affect that run. Single ``--config-json`` or ``--config-setting`` invocations without
``--layered-config`` keep their original behavior.

***************
 Common Issues
***************

Options starting with hyphens
=============================

If your option starts with a hyphen, you must use the ``=`` syntax to prevent build from interpreting it as its own
flag:

.. code-block:: console

    $ python -m build -C=--my-setting

Not ``-C --my-setting`` which would fail.

Backend not recognizing options
===============================

If your backend doesn't recognize an option:

1. Check your backend's documentation for the correct syntax
2. Verify you're using the latest version of the backend
3. Some backends only support certain options in newer versions

.. _backend-documentation:

*******************************
 Finding backend documentation
*******************************

- `Setuptools <https://setuptools.pypa.io/>`_
- `scikit-build-core <https://scikit-build-core.readthedocs.io/>`_
- `meson-python <https://meson-python.readthedocs.io/>`_
- `hatchling <https://hatch.pypa.io/latest/config/build/>`_
- `flit-core <https://flit.pypa.io/>`_
- `poetry-core <https://python-poetry.org/docs/>`_
- `pdm-backend <https://pdm-backend.fming.dev/>`_

**********
 See also
**********

- :doc:`basic-usage` for general build commands
- :doc:`../reference/cli` for all command-line options
- :doc:`../explanation/build-backends` to understand how backends work
