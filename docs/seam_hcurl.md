# Coarse/fine tangential seam H(curl) case

The dedicated serial entry is `examples/seam_hcurl.py`.  It uses PyMFEM's
`ND_FECollection` H(curl) space and performs real essential true-DOF
elimination for boundary attribute `1` only.  Boundary attribute `2` remains
an unprescribed natural outer segment and is reported as the control case.

The input mesh is `data/seam_hcurl.mesh`.  It contains:

- a thick coarse column at `0 <= x <= 1` with element attribute `10`;
- four thin columns at `1 <= x <= 2` with element attribute `20`;
- four matching vertical subdivisions, producing four seam edges where the
  adjacent quadrilateral edge orientations are opposite;
- bottom boundary attribute `1` with the prescribed nonhomogeneous tangential
  field;
- a connected left/top/right outer chain with boundary attribute `2` and no
  imposed tangential value.

The manufactured field is smooth and has zero curl on the attribute-2 chain,
so the mixed boundary problem is self-consistent.  The RHS is the exact
`curl curl E + E` field for the assembled curl-curl plus mass operator.

## Commands

Run the complete order 1/2 and refinement 0/1 matrix:

```bash
python examples/seam_hcurl.py --mode matrix --strict \
  --json-output seam-hcurl-results.json
```

Run one current-mesh case:

```bash
python examples/seam_hcurl.py --mode case --order 2 --refine 1
```

The original `examples/ex31.py` entry also forwards to this acceptance matrix
when invoked with `--seam-case`.

Run the repository tests:

```bash
pytest -q test/test_seam_hcurl.py
```

Build and run the native ASan/UBSan lifecycle checker against the MFEM shared
library supplied by the PyMFEM wheel:

```bash
MFEM_PREFIX=/path/to/mfem/external/ser \
  bash examples/run_seam_hcurl_asan.sh
```

The ASan wrapper is `examples/run_seam_hcurl_asan.sh`; the C++ checker is
`test/cpp/seam_hcurl_asan.cpp`; it runs order 1 on the
coarse mesh, order 2 on the coarse mesh, and order 1 after one uniform
refinement.

## Reported quantities

- `self_consistency_error`: relative residual of the eliminated discrete
  system after PCG.
- `prescribed_constraint_error_max/RMS`: difference between recovered essential
  DOFs and a fresh projection of the prescribed coefficient.
- `seam.jump_max`: difference between canonical tangential samples evaluated
  from the two adjacent elements.
- `seam.orientation_artifact_jump_max`: spurious sign jump produced if the
  opposite element-local edge orientation is ignored.
- `outer_boundary.prescribed.*` and `outer_boundary.unprescribed.*`:
  quadrature-based tangential errors on attributes `1` and `2`.
- `global_hcurl_error`: MFEM H(curl) error against the manufactured field and
  its curl.
- `seam_edge_ids` and `boundary_edge_ids_by_attribute`: identifiers from the
  mesh/FES currently in use.  Order switching rebuilds the space and diagnostics;
  refinement changes the edge identifiers and counts.

The diagnostic traversal is streaming over element-edge and boundary-element
incidences.  It retains only the small seam/boundary records and quadrature
buffers; it does not build a dense global edge relation.

## Verified results

The following values were obtained with PyMFEM 4.10.0 in the serial Linux
guest environment:

| order | refine | edges | H(curl) error | self-consistency | seam RMS | correct seam jump | ignored-orientation artifact | prescribed outer RMS | free outer RMS |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 0 | 49 | `1.085379e-01` | `3.231e-08` | `6.710254e-02` | `0.000e+00` | `2.661e-01` | `4.341326e-02` | `3.936783e-02` |
| 1 | 1 | 178 | `5.274666e-02` | `1.263e-07` | `2.935962e-02` | `0.000e+00` | `3.496e-01` | `2.194583e-02` | `1.713590e-02` |
| 2 | 0 | 49 | `1.657968e-02` | `1.298e-07` | `5.889988e-03` | `6.939e-18` | `4.354e-01` | `8.497482e-03` | `6.128903e-03` |
| 2 | 1 | 178 | `4.217779e-03` | `8.493e-08` | `1.396845e-03` | `3.469e-18` | `4.667e-01` | `2.159150e-03` | `1.529054e-03` |

All matrix checks pass with `--strict`; `pytest -q test/test_seam_hcurl.py`
reports `4 passed`.  The ASan/UBSan C++ checker exits `0`, reports no
sanitizer diagnostic, and reproduces the same first three rows as the Python
entry.
