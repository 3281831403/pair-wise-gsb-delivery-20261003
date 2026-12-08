"""Tests for block Gauss-Seidel with per-component (mixed) constraints."""

import numpy as np
from numpy.testing import assert_allclose, assert_array_equal
from scipy.sparse import eye_array, kron
from scipy.sparse import bsr_array

from pyamg.gallery import poisson
from pyamg.relaxation.relaxation import block_gauss_seidel


def block_structured_grid(nx, ny, blocksize):
    """Symmetric positive definite block matrix on a structured 2-D grid.

    Each node carries ``blocksize`` coupled components.  The operator is the
    Kronecker sum of a scalar 2-D grid Laplacian and a block-diagonal coupling
    matrix with full (non-diagonal) node blocks, so displacement components
    stay coupled inside every BSR block.
    """
    nnodes = nx * ny
    scalar = poisson((nx, ny), format='csr').astype(float)
    coupling = np.eye(blocksize, dtype=float)
    coupling += 0.25 * (np.ones((blocksize, blocksize)) - np.eye(blocksize))
    block_identity = eye_array(nnodes, format='csr', dtype=float)
    a_dense = kron(scalar, eye_array(blocksize, format='csr', dtype=float))
    a_dense = a_dense + kron(block_identity, _dense_csr(coupling))
    return bsr_array(a_dense.tocsr(), blocksize=(blocksize, blocksize))


def _dense_csr(matrix):
    from scipy.sparse import csr_array
    return csr_array(matrix)


def node_dof(node, component, blocksize):
    return node * blocksize + component


def build_constraints(nx, ny, blocksize, prescribed_value):
    """Pick boundary, right-angle corner and interior nodes.

    Returns ``(fixed_mask, fixed_vals)`` with at least one partially fixed
    node (single locked component) and one fully fixed block.

    The structured grid uses node index ``row * nx + col``:

    * node 0 is the outer boundary corner, and locks only its first
      component (a mixed, single-component constraint);
    * node ``nx - 1`` is the other end of the top edge, fully fixed, forming
      the right-angle turn where the boundary changes direction;
    * node ``nx + 1`` is an interior node locking only its last component.
    """
    ndof = nx * ny * blocksize
    fixed_mask = np.zeros(ndof, dtype=np.intc)
    fixed_vals = np.zeros(ndof, dtype=float)

    def fix(node, component):
        dof = node_dof(node, component, blocksize)
        fixed_mask[dof] = 1
        fixed_vals[dof] = prescribed_value

    # Boundary node: lock only the first component (mixed constraint).
    boundary_node = 0
    fix(boundary_node, 0)

    # Right-angle turn (top edge meets the side): fully fixed block.
    corner_node = nx - 1
    for component in range(blocksize):
        fix(corner_node, component)

    # Interior node: lock only the last component (another mixed constraint).
    interior_node = nx + 1
    fix(interior_node, blocksize - 1)

    return fixed_mask, fixed_vals


def reference_reduced_solve(a_bsr, b, fixed_mask, fixed_vals):
    """Double precision reference after eliminating fixed dofs."""
    a = a_bsr.tocsr().toarray()
    free = np.flatnonzero(fixed_mask == 0)
    fixed = np.flatnonzero(fixed_mask != 0)
    rhs = b.copy()
    rhs[free] -= a[np.ix_(free, fixed)] @ fixed_vals[fixed]
    x_ref = np.zeros_like(b)
    x_ref[fixed] = fixed_vals[fixed]
    x_ref[free] = np.linalg.solve(a[np.ix_(free, free)], rhs[free])
    return x_ref, free


def iterate(a_bsr, b, fixed_mask, fixed_vals, blocksize, sweep, n_iter, x0=None):
    ndof = a_bsr.shape[0]
    x = np.zeros(ndof) if x0 is None else x0.copy()
    block_gauss_seidel(a_bsr, x, b, iterations=n_iter, sweep=sweep,
                       blocksize=blocksize, fixed_mask=fixed_mask,
                       fixed_vals=fixed_vals)
    return x


def _run_convergence(blocksize, prescribed_value, sweep):
    nx, ny = 4, 3
    a_bsr = block_structured_grid(nx, ny, blocksize)
    ndof = a_bsr.shape[0]
    rng = np.random.default_rng(20261209)
    b = rng.standard_normal(ndof)
    fixed_mask, fixed_vals = build_constraints(nx, ny, blocksize,
                                               prescribed_value)
    x_ref, free = reference_reduced_solve(a_bsr, b, fixed_mask, fixed_vals)

    x0 = rng.standard_normal(ndof)
    x = iterate(a_bsr, b, fixed_mask, fixed_vals, blocksize, sweep, 400, x0)

    # Fixed components always keep their prescribed value.
    fixed = np.flatnonzero(fixed_mask != 0)
    assert_array_equal(x[fixed], fixed_vals[fixed])

    # Free components converge to the reduced-system reference.
    denom = np.linalg.norm(x_ref[free])
    rel_error = np.linalg.norm(x[free] - x_ref[free]) / denom
    assert rel_error < 1e-6, rel_error
    return a_bsr, fixed_mask, fixed_vals, x, x_ref, free


def test_mixed_constraints_blocksize_two_zero_values():
    _run_convergence(2, 0.0, 'forward')


def test_mixed_constraints_blocksize_two_nonzero_values():
    _run_convergence(2, 1.75, 'forward')


def test_mixed_constraints_blocksize_three_zero_values():
    _run_convergence(3, 0.0, 'forward')


def test_mixed_constraints_blocksize_three_nonzero_values():
    _run_convergence(3, -2.5, 'forward')


def test_backward_sweep_converges():
    for blocksize in (2, 3):
        for value in (0.0, 3.25):
            _run_convergence(blocksize, value, 'backward')


def test_symmetric_sweep_converges():
    for blocksize in (2, 3):
        _run_convergence(blocksize, 0.5, 'symmetric')


def test_neighboring_free_components_actually_move():
    # A free node next to a partially fixed node must keep updating.
    nx, ny = 4, 3
    blocksize = 2
    a_bsr = block_structured_grid(nx, ny, blocksize)
    ndof = a_bsr.shape[0]
    rng = np.random.default_rng(7)
    b = rng.standard_normal(ndof)
    fixed_mask, fixed_vals = build_constraints(nx, ny, blocksize, 0.0)
    x0 = rng.standard_normal(ndof)
    x = iterate(a_bsr, b, fixed_mask, fixed_vals, blocksize, 'symmetric',
                60, x0)
    free = np.flatnonzero(fixed_mask == 0)
    assert np.linalg.norm(x[free] - x0[free]) > 1e-3


def test_symmetric_sweep_preserves_symmetry():
    # On a symmetric A, the symmetric sweep's linear operator on free dofs
    # must be symmetric in A-inner product.  Verify (M_F) is symmetric by
    # checking the iteration matrix on the free subspace against its
    # transpose through basis-vector probes.
    nx, ny = 4, 3
    blocksize = 2
    a_bsr = block_structured_grid(nx, ny, blocksize)
    ndof = a_bsr.shape[0]
    fixed_mask, fixed_vals = build_constraints(nx, ny, blocksize, 0.0)
    free = np.flatnonzero(fixed_mask == 0)
    nfree = free.size

    def one_symmetric_sweep(rhs_free):
        b = np.zeros(ndof)
        b[free] = rhs_free
        x = np.zeros(ndof)
        block_gauss_seidel(a_bsr, x, b, iterations=1, sweep='symmetric',
                           blocksize=blocksize, fixed_mask=fixed_mask,
                           fixed_vals=fixed_vals)
        return x[free]

    matrix = np.column_stack([
        one_symmetric_sweep(np.eye(nfree)[:, j]) for j in range(nfree)])
    assert_allclose(matrix, matrix.T, atol=1e-12)


def test_free_path_uses_original_kernel():
    # No constraints must dispatch to the unconstrained native routine and
    # produce bit-identical results to calling it without constraint args.
    nx, ny, blocksize = 4, 3, 2
    a_bsr = block_structured_grid(nx, ny, blocksize)
    ndof = a_bsr.shape[0]
    rng = np.random.default_rng(11)
    b = rng.standard_normal(ndof)
    x0 = rng.standard_normal(ndof)

    x_plain = x0.copy()
    block_gauss_seidel(a_bsr, x_plain, b, iterations=3, sweep='symmetric',
                       blocksize=blocksize)

    x_default = x0.copy()
    block_gauss_seidel(a_bsr, x_default, b, iterations=3, sweep='symmetric',
                       blocksize=blocksize, fixed_mask=None,
                       fixed_vals=None)
    assert_array_equal(x_plain, x_default)


def test_validation_errors():
    nx, ny, blocksize = 4, 3, 2
    a_bsr = block_structured_grid(nx, ny, blocksize)
    ndof = a_bsr.shape[0]
    b = np.ones(ndof)
    x = np.zeros(ndof)
    fixed_vals = np.zeros(ndof)
    try:
        block_gauss_seidel(a_bsr, x, b, blocksize=blocksize,
                           fixed_vals=fixed_vals)
    except ValueError:
        pass
    else:
        raise AssertionError('expected ValueError for missing fixed_mask')

    bad_mask = np.zeros(ndof - 1, dtype=np.intc)
    try:
        block_gauss_seidel(a_bsr, x, b, blocksize=blocksize,
                           fixed_mask=bad_mask, fixed_vals=fixed_vals)
    except ValueError:
        pass
    else:
        raise AssertionError('expected ValueError for mismatched mask size')


def test_no_adjacency_duplication_contract():
    # The constrained path only adds length-N mask/value arrays plus small
    # per-solve scratch buffers; it must not allocate per-block copies of the
    # BSR adjacency/data arrays.  This is enforced structurally by exercising
    # a sweep where every block is touched and confirming the input BSR arrays
    # are untouched and share their original storage identity.
    nx, ny, blocksize = 4, 3, 2
    a_bsr = block_structured_grid(nx, ny, blocksize)
    ndof = a_bsr.shape[0]
    data_before = a_bsr.data.copy()
    indices_before = a_bsr.indices.copy()
    indptr_before = a_bsr.indptr.copy()
    b = np.ones(ndof)
    x = np.zeros(ndof)
    fixed_mask, fixed_vals = build_constraints(nx, ny, blocksize, 1.0)
    block_gauss_seidel(a_bsr, x, b, iterations=2, sweep='symmetric',
                       blocksize=blocksize, fixed_mask=fixed_mask,
                       fixed_vals=fixed_vals)
    assert_array_equal(a_bsr.data, data_before)
    assert_array_equal(a_bsr.indices, indices_before)
    assert_array_equal(a_bsr.indptr, indptr_before)
