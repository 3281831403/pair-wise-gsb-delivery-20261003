"""Plain-Python runner for the AddressSanitizer native scenarios.

Pytest eagerly imports numpy's full stack (including the bundled OpenBLAS
allocator), which the Windows ASan runtime cannot instrument.  This runner
exercises exactly the same native scenarios using only the BLAS-free helpers,
so the instrumented process stays free of foreign-allocator interception.

Run with an ASan-instrumented build and::

    ASAN_OPTIONS=detect_leaks=0:windows_hook_legacy_allocators=0 \\
        python asan_harness/run_asan.py
"""

import importlib.util
import os

import numpy as np


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(module_name, path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_mesh = _load("tl_mesh", os.path.join(ROOT, "pyamg", "thinlayer", "mesh.py"))
_conform = _load("tl_conform",
                  os.path.join(ROOT, "pyamg", "thinlayer", "conform.py"))
_driver = _load("tl_driver",
                 os.path.join(ROOT, "asan_harness", "native_driver.py"))
from pyamg.amg_core import thinlayer as native


class _Problem:
    def __init__(self, V, E, tags, K_host, K_band):
        self.V, self.E, self.element_tags = V, E, tags
        self.K_host, self.K_band = K_host, K_band


def _boundary_indices(V):
    on = (np.isclose(V[:, 0], 0.0) | np.isclose(V[:, 0], 1.0)
          | np.isclose(V[:, 1], 0.0) | np.isclose(V[:, 1], 1.0))
    return np.flatnonzero(on)


def _straight(nx, theta, half_width, contrast=1e6):
    V0, E0 = _mesh.build_structured_mesh(nx, nx)
    normal = np.array([np.cos(theta), np.sin(theta)])
    centre = np.array([0.5, 0.5])

    def level(points):
        return np.abs((np.atleast_2d(points) - centre) @ normal) \
            - half_width

    V, E, tags = _conform.build_conforming_cut_mesh(V0, E0, [level])
    problem = _Problem(V, E, tags,
                       _driver.rotated_tensor(theta, 1.0, 1.0),
                       _driver.rotated_tensor(theta, contrast, contrast))
    fixed = _boundary_indices(V)
    prescribed = (V[fixed] - centre) @ normal
    return problem, fixed, prescribed


def _check(name, condition):
    if not condition:
        raise AssertionError(f"ASan scenario failed: {name}")
    print(f"[ok] {name}")


def main():
    problem, fixed, prescribed = _straight(32, np.pi / 7.0, 0.05)
    x, info = _driver.build_and_solve(native, problem, fixed, prescribed)
    _check("straight layer solve",
           info["residual"] < 1e-9 and np.isfinite(x).all())

    # Curved band on a Cartesian mesh.
    V0, E0 = _mesh.build_structured_mesh(40, 40)

    def curved_level(points):
        points = np.atleast_2d(points)
        centreline = 0.5 + 0.1 * np.sin(2.0 * np.pi * points[:, 0])
        return np.abs(points[:, 1] - centreline) - 0.04

    V, E, tags = _conform.build_conforming_cut_mesh(V0, E0,
                                                    [curved_level])
    curved = _Problem(V, E, tags, np.eye(2), 1e6 * np.eye(2))
    fixed = _boundary_indices(V)
    prescribed = np.sin(np.pi * V[fixed, 0]) * V[fixed, 1]
    x, info = _driver.build_and_solve(native, curved, fixed, prescribed)
    _check("curved layer solve",
           info["residual"] < 1e-9 and np.isfinite(x).all())

    # Degenerate (single-cell) thin layer.
    deg, fixed, prescribed = _straight(40, 0.0, 0.0125)
    x, info = _driver.build_and_solve(native, deg, fixed, prescribed,
                                      maxiter=4000)
    _check("degenerate thin layer",
           np.isfinite(x).all() and info["residual"] < 1e-7)

    # Repeated allocate -> solve -> release cycles in one process.
    rep, fixed, prescribed = _straight(28, np.pi / 8.0, 0.05)
    first, _ = _driver.build_and_solve(native, rep, fixed, prescribed,
                                       maxiter=2000)
    last = first
    for _ in range(6):
        last, _ = _driver.build_and_solve(native, rep, fixed, prescribed,
                                          maxiter=2000)
    _check("repeated solve memory cycle", np.allclose(first, last, atol=1e-10))

    # One-sided flux kernel.
    flux = native.triangle_normal_flux(
        np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]]),
        np.array([0.0, 1.0, 0.0]), np.eye(2), np.array([1.0, 0.0]))
    _check("triangle flux kernel", np.isfinite(flux))

    print("All ASan native scenarios completed without sanitizer errors.")


if __name__ == "__main__":
    main()
