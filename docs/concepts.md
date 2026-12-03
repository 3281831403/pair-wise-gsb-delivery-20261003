# Concepts

This library has two main abstractions:

- {any}`WheelSource`: Serves as source of information about a wheel file.
- {any}`WheelDestination`: Handles all file writing and post-installation
  processing.

## WheelSource

These objects represent a wheel file, abstracting away how the actual file is
stored or accessed.

This allows the core install logic to be used with in-memory wheel files, or
unzipped-on-disk wheel, or with {any}`zipfile.ZipFile` objects from an on-disk
wheel, or something else entirely.

This protocol/abstraction is designed to be implementable without a direct
dependency on this library. This allows for other libraries in the Python
packaging ecosystem to provide implementations of the protocol, allowing for
more code reuse opportunities.

One of the benefits of this fully described interface is the possibility to
decouple the implementation of additional validation on wheels (such as
validating the RECORD entries in a wheel match the actual contents of the wheel,
or enforcing signing requirements) based on what the specific use case demands.

## WheelDestination

These objects are responsible for handling the writing-to-filesystem
interactions, determining RECORD file entries and post-install actions (like
generating .pyc files). While this is a lot of responsibility, this was
explicitly provided to make it possible for custom `WheelDestination`
implementations to be more powerful and flexible.

Most of these tasks can either be delegated to utilities provided in this
library (eg: script generation), or to the Python standard library (eg:
generating `.pyc` files).

## Preflight and wheel-internal collisions

`installer.build_installation_plan` performs the install as a dry run: it
applies the wheel's scheme rules, asks the destination where every member and
generated entry-point script would land, and builds a single index of those
concrete locations. The returned plan is the only mapping used while writing,
so placement is never recomputed after the check.

Two distinct wheel members resolving to the same location are a *wheel-internal
collision*. They are reported up front (via
`installer.exceptions.WheelInternalCollision`, naming both source members and
the shared target) before any directory or file is created. This is independent
of the destination's `overwrite_existing` option: that option only governs
files already present on disk before the install, never two members of the same
wheel. Identical contents do not change this -- preflight never inspects bytes
to merge entries, so the mapping stays deterministic.

Whether paths that differ only in letter case collide is controlled by the
destination's case convention rather than the machine running the installer.
A case-insensitive deployment target treats `A.py` and `a.py` as one location
even though they look different in the archive.
