# High-accuracy thin-layer anisotropic diffusion

This subpackage solves the steady-state boundary value problem

```
-div(K grad T) = f
```

on a 2-D domain where the symmetric positive-definite conductivity `K` jumps
across thin material layers.  Layer diffusivities may differ by six orders of
magnitude and the material orientation can run obliquely or curve through a
fixed background mesh.

## Why a dedicated discretization

A standard P1 solution is smooth but its element-wise gradient is piecewise
constant and jumps at a material interface, so a single probe reports a
discontinuous normal flux even when the global residual is tiny.  Two design
choices address this:

1. **Conforming cut mesh.**  Every background triangle crossed by an
   interface is split by inserting the intersection points as real mesh nodes
   and re-triangulating each material polygon (`conform.py`).  The interface
   therefore sits on element edges, the gradient kink is representable by the
   P1 space, and a piecewise-linear manufactured solution is recovered to
   machine precision even when the band cuts obliquely through the grid.
2. **Side-aware flux recovery.**  Nodal gradients are recovered by
   area-weighted averaging over elements restricted to one material side
   (`flux.py`).  Interface probes sample only nodes on the requested side, so
   host and band normal fluxes are reported separately and remain conservative.

All large objects stay in sparse, linear-sized storage.  Boundary refinement
adds nodes only along the 1-D interface rather than over the whole domain.

## Verification cases

* **Straight narrow layer** (`cases.straight_layer_case`): a flux-continuous
  piecewise-linear manufactured solution with known two-sided normal fluxes.
  Checked against analytic boundary quantities on two coarse grid levels, for
  both an interface aligned with grid edges and one cutting obliquely through
  the mesh.
* **Curved thin layer** (`cases.curved_layer_case`): a wavy band on a
  Cartesian mesh, compared against an independent sparse direct solve of the
  identical discrete system.

Acceptance targets are an interface temperature error below `1e-6` and an
effective normal-flux error below `1e-4`.

## Serial entry point

```python
from pyamg.thinlayer import straight_layer_case, solve

case = straight_layer_case(96, half_width=0.05, theta=np.pi / 6)
solution = solve(case.problem, case.dirichlet_nodes, case.dirichlet_values)
```

`solve` uses PyAMG algebraic multigrid as a Krylov preconditioner;
`reference_solve` uses a sparse direct factorization of the same operator.
The native C++ path (`native=True`) runs an equivalent Jacobi-preconditioned
conjugate gradient in `pyamg.amg_core.thinlayer`.

## Native build and AddressSanitizer

The native extension is built with the prepared LLVM-mingw toolchain through
`scripts/build_native.ps1` (release) or `-Asan`.  Because the bundled kitware
ninja deadlocks under this host's process supervision, the build replays
meson's compile and link commands directly via
`scripts/manual_native_build.ps1`.

Under Windows ASan, numpy's bundled OpenBLAS uses a foreign allocator that
the sanitizer cannot own.  The ASan scenarios therefore live in the
scipy/BLAS-free `asan_harness/` and are run with a plain interpreter rather
than pytest:

```
ASAN_OPTIONS=detect_leaks=0:windows_hook_legacy_allocators=0:verify_foreign_allocs=0 \
    python asan_harness/run_asan.py
```
