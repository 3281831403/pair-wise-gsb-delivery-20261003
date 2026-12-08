"""Native C++ path exercised under AddressSanitizer.

These tests drive only the native extension so that, when the module is built
with ``-Db_sanitize=address``, every allocation and release in the cut
assembly, preconditioned solve and one-sided flux kernels is observed by the
sanitizer.  The scenarios cover the standard cases, a degenerate (near-zero
thickness) thin layer, and repeated solve/free cycles within one process.
"""

"""AddressSanitizer harness for the native thin-layer kernels.

This file deliberately avoids importing the ``pyamg.thinlayer`` package
initializer (which pulls in SciPy).  The numpy-only mesh and conform modules
are loaded directly from disk, and the native extension is imported on its
own, so the instrumented process never loads SciPy's OpenBLAS allocator.
"""

import importlib.util
import os

import numpy as np
import pytest


def _load(module_name, relative_path):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.isabs(relative_path):
        path = relative_path
    else:
        path = os.path.join(root, "pyamg", "thinlayer", relative_path)
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_mesh = _load("tl_mesh", "mesh.py")
_conform = _load("tl_conform", "conform.py")
_driver_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "native_driver.py")
_driver = _load("tl_driver", _driver_path)

build_structured_mesh = _mesh.build_structured_mesh
build_conforming_cut_mesh = _conform.build_conforming_cut_mesh
build_and_solve = _driver.build_and_solve
rotated_tensor = _driver.rotated_tensor

native = pytest.importorskip("pyamg.amg_core.thinlayer")

# Under Windows, pytest eagerly imports numpy's OpenBLAS allocator, which the
# AddressSanitizer runtime cannot instrument.  Execute these scenarios through
# ``run_asan.py`` instead; skip them when collected by an ordinary pytest run.
pytestmark = pytest.mark.skip(
    reason="run via asan_harness/run_asan.py under a sanitizer build")


class _Problem:
    def __init__(self, V, E, tags, K_host, K_band):
        self.V, self.E, self.element_tags = V, E, tags
        self.K_host, self.K_band = K_host, K_band


def _boundary_indices(V):
    xmin, xmax = V[:, 0].min(), V[:, 0].max()
    ymin, ymax = V[:, 1].min(), V[:, 1].max()
    on = (np.isclose(V[:, 0], xmin) | np.isclose(V[:, 0], xmax)
          | np.isclose(V[:, 1], ymin) | np.isclose(V[:, 1], ymax))
    return np.flatnonzero(on)


def _make_problem(nx, theta, half_width, contrast=1e6):
    V0, E0 = build_structured_mesh(nx, nx)
    c, s = np.cos(theta), np.sin(theta)
    normal = np.array([c, s])
    centre = np.array([0.5, 0.5])

    def level(points):
        points = np.atleast_2d(points)
        return np.abs((points - centre) @ normal) - half_width

    V, E, tags = build_conforming_cut_mesh(V0, E0, [level])
    K_host = rotated_tensor(theta, 1.0, 1.0)
    K_band = rotated_tensor(theta, contrast, contrast)
    problem = _Problem(V, E, tags, K_host, K_band)
    fixed = _boundary_indices(V)
    prescribed = (V[fixed] - centre) @ normal
    return problem, fixed, prescribed


def test_native_solve_straight_layer():
    problem, fixed, prescribed = _make_problem(32, np.pi / 7.0, 0.05)
    x, info = build_and_solve(native, problem, fixed, prescribed)
    assert info["residual"] < 1e-9
    assert np.isfinite(x).all()


def test_native_solve_curved_layer():
    # A curved band exercises non-straight level sets through the same kernel.
    V0, E0 = build_structured_mesh(40, 40)

    def level(points):
        points = np.atleast_2d(points)
        centreline = 0.5 + 0.1 * np.sin(2.0 * np.pi * points[:, 0])
        return np.abs(points[:, 1] - centreline) - 0.04

    V, E, tags = build_conforming_cut_mesh(V0, E0, [level])
    problem = _Problem(V, E, tags, np.eye(2), 1e6 * np.eye(2))
    fixed = _boundary_indices(V)
    prescribed = np.sin(np.pi * V[fixed, 0]) * V[fixed, 1]
    x, info = build_and_solve(native, problem, fixed, prescribed)
    assert info["residual"] < 1e-9
    assert np.isfinite(x).all()


def test_native_degenerate_thin_layer():
    # A band only one cell thick must not overflow or leak under ASan.
    problem, fixed, prescribed = _make_problem(40, 0.0, 0.0125)
    x, info = build_and_solve(native, problem, fixed, prescribed,
                              maxiter=4000)
    assert np.isfinite(x).all()
    assert info["residual"] < 1e-7


def test_native_repeated_solve_releases_memory():
    problem, fixed, prescribed = _make_problem(28, np.pi / 8.0, 0.05)
    x_first, _ = build_and_solve(native, problem, fixed, prescribed,
                                 maxiter=2000)
    # Repeat the full build/solve cycle explicitly to exercise allocation and
    # release several times within one instrumented process.
    last = None
    for _ in range(6):
        last, _ = build_and_solve(native, problem, fixed, prescribed,
                                  maxiter=2000)
    assert np.allclose(x_first, last, atol=1e-10)


def test_native_triangle_flux_kernel():
    coords = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]])
    temps = np.array([0.0, 1.0, 0.0])
    K = np.eye(2)
    normal = np.array([1.0, 0.0])
    flux = native.triangle_normal_flux(coords, temps, K, normal)
    assert np.isfinite(flux)
