# Level-set cut-cell integration

This package implements the geometric side of the degenerate cut-cell audit.
It is pure Python (NumPy), so it runs without rebuilding the native MFEM
wheel and complements the moment-fitting path exercised in
`test/test_levelset_cut_degenerate.py`.

## Geometry model

* `phi > 0` is the retained material, `phi < 0` is outside.
* `geometry.py` clips convex 2D cells against the zero level set. A cell is a
  genuine cut only when an edge **strictly** changes sign. A level set that
  touches a vertex or edge without a strict crossing is reported as
  `CellClass.VERTEX_TOUCH` with an empty polygon and an explanatory `reason`,
  so the empty contribution is explicit rather than a zero-area artifact.
* `snapshot.GeometricState` is an immutable per-sampling record holding every
  clipped polygon and interface segment. Surface and volume integration read
  the same state, which is how the two passes are guaranteed to describe the
  same geometry. Re-sampling creates a new state with empty coefficient
  caches.

## Integration

`integrate.CutIntegrator` computes, from one state:

* retained area / volume integrals on fan-triangulated polygons,
* interface (surface) integrals and the integral of the signed outward normal
  on Gauss-Legendre segment rules,
* a divergence-theorem cross-check between volume and closed-boundary flux.

`rel_err` returns `None` for near-zero references so that a vanishing normal
integral is judged on absolute error instead of producing a misleading
relative-error failure.

## Level sets

* `AnalyticLevelSet`, `CircleLevelSet`, `PlaneLevelSet` are reference fields.
* `P1LevelSet` / `P2LevelSet` sample a field on per-cell bilinear or
  quadratic-serendipity nodal sets (the "two orders" serial comparison).
* `AffineLevelSet` pulls physical points through an invertible affine map,
  used to turn a circle into a thin ellipse / sliver with known integrals.

## Tests

```
python -m pytest test/test_cutcell_geometry.py
python -m pytest test/test_cutcell_serial.py
python -m pytest test/test_cutcell_scaling.py
```

The C++ mirror of the clipping rule lives in `cutcell/cpp`; run it under
AddressSanitizer/UBSan, including the embedded-Python callback mode, with
`cutcell/cpp/build_python_asan.sh` on the Linux guest.
