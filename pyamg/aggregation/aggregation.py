"""Support for aggregation-based AMG."""


from warnings import warn
import numbers
import numpy as np
from scipy.sparse import csr_array, issparse, SparseEfficiencyWarning

from ..multilevel import MultilevelSolver
from ..relaxation.smoothing import change_smoothers
from ..util.utils import eliminate_diag_dom_nodes, get_blocksize, asfptype, \
    levelize_strength_or_aggregation, levelize_smooth_or_improve_candidates, \
    filter_operator, unamal
from ..strength import classical_strength_of_connection, \
    symmetric_strength_of_connection, evolution_strength_of_connection, \
    energy_based_strength_of_connection, distance_strength_of_connection, \
    algebraic_distance, affinity_distance
from .aggregate import standard_aggregation, naive_aggregation,\
    lloyd_aggregation, balanced_lloyd_aggregation,\
    metis_aggregation, pairwise_aggregation
from .tentative import fit_candidates
from .smooth import jacobi_prolongation_smoother, \
    richardson_prolongation_smoother, energy_prolongation_smoother

from ..relaxation.utils import relaxation_as_linear_operator


class TransferBudgetError(MemoryError):
    """Raised when a transfer-operator storage budget cannot be satisfied."""


def _parse_transfer_budget(budget):
    if budget is None:
        return None

    if isinstance(budget, numbers.Number):
        budget = {'max_nnz': budget}
    elif not isinstance(budget, dict):
        raise TypeError('transfer_budget must be None, a positive number, or a dict')

    allowed = {'max_nnz', 'include_restriction'}
    unknown = set(budget) - allowed
    if unknown:
        unknown_name = ', '.join(sorted(unknown))
        raise ValueError(f'Unknown transfer_budget option(s): {unknown_name}')

    max_nnz = budget.get('max_nnz')
    if not isinstance(max_nnz, numbers.Number) or isinstance(max_nnz, bool):
        raise TypeError('transfer_budget["max_nnz"] must be a positive number')
    if max_nnz <= 0:
        raise ValueError('transfer_budget["max_nnz"] must be positive')

    include_restriction = bool(budget.get('include_restriction', True))
    return {'max_nnz': int(np.ceil(max_nnz)),
            'include_restriction': include_restriction,
            'used_nnz': 0,
            'reserved_nnz': 0,
            'level_nnz': []}


def _transfer_nnz(P, R, include_restriction):
    nnz = int(P.nnz)
    if include_restriction and R is not None:
        nnz += int(R.nnz)
    return nnz


def _sparsity_pattern(operator, allowed_nnz):
    pattern = operator.tocsr().copy()
    block_values = pattern.data.reshape(pattern.nnz, -1)
    magnitude = np.abs(block_values).max(axis=1)

    if allowed_nnz < pattern.nnz:
        keep_count = max(0, int(allowed_nnz))
        if keep_count == 0:
            keep = np.zeros(pattern.nnz, dtype=bool)
        else:
            discard = np.argpartition(magnitude, pattern.nnz - keep_count - 1)
            discard = discard[:pattern.nnz - keep_count]
            keep = np.ones(pattern.nnz, dtype=bool)
            keep[discard] = False
        pattern.data[~keep] = 0

    pattern = pattern.tocsr()
    pattern.sum_duplicates()
    pattern.eliminate_zeros()
    pattern.data[:] = np.ones(1, dtype=operator.dtype)
    return pattern


def _required_sparsity_pattern(operator, required, allowed_nnz):
    blocksize = required.blocksize
    block_size = int(np.prod(blocksize))
    required_block_count = required.data.shape[0]
    required_pattern = required.tocsr().copy()
    required_pattern.data[:] = np.ones(1, dtype=operator.dtype)

    operator_block_count = operator.data.shape[0]
    if allowed_nnz >= operator.nnz:
        pattern = _sparsity_pattern(operator, operator_block_count)
        return pattern

    if block_size != 1:
        block_rows = csr_array(
            (np.ones(required.data.shape[0], dtype=required.dtype),
             required.indices.copy(), required.indptr.copy()),
            shape=(required.shape[0] // blocksize[0],
                   required.shape[1] // blocksize[1]))
        required_block_count = block_rows.data.shape[0]
        required_pattern = block_rows
        operator_block_rows = csr_array(
            (np.ones(operator.data.shape[0], dtype=operator.dtype),
             operator.indices.copy(), operator.indptr.copy()),
            shape=(operator.shape[0] // blocksize[0],
                   operator.shape[1] // blocksize[1]))
        allowed_blocks = int(np.ceil(allowed_nnz / block_size))
        extra_pattern = operator_block_rows - required_pattern
        extra_pattern.eliminate_zeros()
        extra_budget = allowed_blocks - required_block_count
        selected_extra = _sparsity_pattern(extra_pattern, extra_budget)
        pattern = required_pattern + selected_extra
        pattern.sum_duplicates()
        pattern.eliminate_zeros()
        pattern.data[:] = np.ones(1, dtype=operator.dtype)
        return unamal(pattern, blocksize[0], blocksize[1])

    candidate_pattern = required_pattern.copy()
    candidate_pattern.data[:] = np.ones(1, dtype=operator.dtype)
    extra_pattern = _sparsity_pattern(operator, operator_block_count)
    extra_pattern.data[:] = np.ones(1, dtype=operator.dtype)
    extra_pattern = extra_pattern - candidate_pattern
    extra_pattern.eliminate_zeros()
    extra_operator = extra_pattern

    extra_budget = int(allowed_nnz) - required_pattern.nnz
    selected_extra = _sparsity_pattern(extra_operator, extra_budget)
    pattern = required_pattern + selected_extra
    pattern.sum_duplicates()
    pattern.eliminate_zeros()
    pattern.data[:] = np.ones(1, dtype=operator.dtype)
    if block_size != 1:
        pattern = unamal(pattern, blocksize[0], blocksize[1])
    return pattern


def _project_transfer(operator, required, allowed_nnz, B_coarse, B_fine):
    pattern = _required_sparsity_pattern(operator, required, allowed_nnz)
    pattern = pattern.tobsr(required.blocksize)
    projected = filter_operator(
        operator, pattern,
        np.asarray(B_coarse, dtype=operator.dtype),
        np.asarray(B_fine, dtype=operator.dtype))
    return projected.asformat(operator.format)


def _future_minimum_transfer_nnz(A, T, B_coarse, strength, aggregate,
                                 max_levels, max_coarse,
                                 include_restriction):
    def unpack_arg(v):
        if isinstance(v, tuple):
            return v[0], v[1]
        return v, {}

    reserved_nnz = 0
    coarse_A = T.T.conjugate() @ A @ T
    coarse_A.symmetry = A.symmetry
    coarse_B = B_coarse

    for level in range(max_levels - 1):
        if int(coarse_A.shape[0] / get_blocksize(coarse_A)) <= max_coarse:
            break

        strength_fn, strength_kwargs = unpack_arg(strength[min(level, len(strength)-1)])
        aggregate_fn, aggregate_kwargs = unpack_arg(
            aggregate[min(level, len(aggregate)-1)])
        if strength_fn not in (None, 'symmetric', 'classical',
                               'evolution', 'energy_based') or\
                aggregate_fn != 'standard':
            unknown_nodes = int(coarse_A.shape[0] / T.blocksize[0])
            reserved_nnz += int(unknown_nodes * T.blocksize[1])
            if include_restriction:
                reserved_nnz += int(unknown_nodes * T.blocksize[1])
            break

        if strength_fn == 'symmetric':
            coarse_C = symmetric_strength_of_connection(
                coarse_A, **strength_kwargs)
        elif strength_fn == 'classical':
            coarse_C = classical_strength_of_connection(
                coarse_A, **strength_kwargs)
        elif strength_fn == 'evolution':
            coarse_C = evolution_strength_of_connection(
                coarse_A, coarse_B, **strength_kwargs)
        elif strength_fn == 'energy_based':
            coarse_C = energy_based_strength_of_connection(
                coarse_A, **strength_kwargs)
        else:
            coarse_C = coarse_A.tocsr()

        coarse_Agg, _ = standard_aggregation(coarse_C, **aggregate_kwargs)
        coarse_T, coarse_B = fit_candidates(coarse_Agg, coarse_B)
        level_nnz = int(coarse_T.nnz)
        reserved_nnz += level_nnz
        if include_restriction:
            reserved_nnz += level_nnz
        next_coarse_A = coarse_T.T.conjugate() @ coarse_A @ coarse_T
        next_coarse_A.symmetry = A.symmetry
        coarse_A = next_coarse_A

    return reserved_nnz


def _apply_transfer_budget(P, T, B_coarse, B_fine, R, TH, BH_coarse, BH_fine,
                           budget, symmetry, required_nnz):
    """Limit stored transfer nnz while keeping the candidate pattern."""
    include_restriction = budget['include_restriction']
    remaining_nnz = budget['max_nnz'] - budget['used_nnz']

    if required_nnz > remaining_nnz:
        raise TransferBudgetError(
            'Transfer budget cannot preserve the required candidate pattern: '
            f'{required_nnz} nonzeros are required, but only {remaining_nnz} '
            'remain in the budget.')

    available_nnz = remaining_nnz - budget.get('reserved_nnz', 0)
    if available_nnz < required_nnz:
        raise TransferBudgetError(
            'Transfer budget cannot preserve the required candidate pattern: '
            f'{required_nnz} nonzeros are required, but only {available_nnz} '
            'can be allocated after reserving later levels.')

    if include_restriction and TH is None:
        minimum_nnz = 2 * int(T.nnz)

        if minimum_nnz > available_nnz:
            raise TransferBudgetError(
                'Transfer budget cannot preserve the required candidate '
                f'pattern: {minimum_nnz} nonzeros are required, but only '
                f'{available_nnz} remain in the budget.')

        if P.nnz <= available_nnz // 2:
            stored_nnz = 2 * int(P.nnz)
        else:
            P = _project_transfer(
                P, T, available_nnz // 2 - available_nnz % 2,
                B_coarse, B_fine)
            if symmetry == 'symmetric':
                R = P.T
            else:
                R = P.T.conjugate()
            stored_nnz = int(P.nnz) + int(R.nnz)

            if stored_nnz > available_nnz:
                raise TransferBudgetError(
                    'Transfer budget could not be satisfied after enforcing '
                    'the near-nullspace constraints.')

        budget['used_nnz'] += stored_nnz
        budget['level_nnz'].append(stored_nnz)
        return P, R, stored_nnz

    if include_restriction and R is not None and TH is not None:
        operators = (P, R)
        tentative = (T, TH.T.conjugate())
        coarse_candidates = (B_coarse, BH_coarse)
        fine_candidates = (B_fine, BH_fine)
    else:
        operators = (P,)
        tentative = (T,)
        coarse_candidates = (B_coarse,)
        fine_candidates = (B_fine,)

    unfiltered_nnz = sum(int(operator.nnz) for operator in operators)
    if unfiltered_nnz <= available_nnz:
        stored_nnz = unfiltered_nnz
    else:
        minimum_share = [int(operator.nnz) for operator in tentative]
        extra_available = available_nnz - sum(minimum_share)
        extra_unfiltered = unfiltered_nnz - sum(minimum_share)
        allowed = minimum_share.copy()

        if extra_unfiltered > 0:
            shares = np.floor(
                extra_available
                * np.asarray(
                    [max(int(operator.nnz) - int(required.nnz), 0)
                     for operator, required in zip(operators, tentative, strict=True)],
                    dtype=float)
                / extra_unfiltered
            ).astype(int)
            for index, share in enumerate(shares):
                allowed[index] += int(share)

            remaining = extra_available - int(np.sum(shares))
            candidates = [
                index for index, operator in enumerate(operators)
                if allowed[index] < operator.nnz
            ]
            for index in candidates[:remaining]:
                allowed[index] += 1

        filtered = []
        for index, operator in enumerate(operators):
            filter_operator_matrix = operator
            required_operator = tentative[index]
            filter_coarse_candidates = coarse_candidates[index]
            filter_fine_candidates = fine_candidates[index]
            if index == 1 and TH is not None:
                filter_operator_matrix = operator.T.conjugate()
                required_operator = TH
                filter_coarse_candidates = BH_coarse
                filter_fine_candidates = BH_fine

            projected = _project_transfer(
                filter_operator_matrix, required_operator, allowed[index],
                filter_coarse_candidates, filter_fine_candidates)
            if projected.shape != operator.shape:
                projected = projected.T.conjugate()
            filtered.append(projected)

        P = filtered[0]
        if len(filtered) > 1:
            R = filtered[1]

        stored_nnz = _transfer_nnz(P, R, include_restriction)
        if stored_nnz > available_nnz:
            raise TransferBudgetError(
                'Transfer budget could not be satisfied after enforcing the '
                'near-nullspace constraints.')

    budget['used_nnz'] += stored_nnz
    budget['level_nnz'].append(stored_nnz)
    return P, R, stored_nnz


def smoothed_aggregation_solver(A, B=None, BH=None,
                                symmetry='hermitian', strength='symmetric',
                                aggregate='standard',
                                smooth=('jacobi', {'omega': 4.0/3.0}),
                                presmoother=('block_gauss_seidel',
                                             {'sweep': 'symmetric'}),
                                postsmoother=('block_gauss_seidel',
                                              {'sweep': 'symmetric'}),
                                improve_candidates=(('block_gauss_seidel',
                                                     {'sweep': 'symmetric',
                                                      'iterations': 4}),
                                                    None),
                                max_levels=10, max_coarse=10,
                                diagonal_dominance=False,
                                keep=False, transfer_budget=None, **kwargs):
    """Create a multilevel solver using classical-style Smoothed Aggregation (SA).

    Parameters
    ----------
    A : csr_array, bsr_array
        Sparse NxN matrix in CSR or BSR format.
    B : None, array
        Right near-nullspace candidates stored in the columns of an NxK array.
        The default value ``B=None`` is equivalent to ``B=ones((N,1))``.
    BH : None, array
        Left near-nullspace candidates stored in the columns of an NxK array.
        BH is only used if ``symmetry='nonsymmetric'``.
        The default value ``B=None`` is equivalent to ``BH=B.copy()``.
    symmetry : str
        - 'symmetric' refers to both real and complex symmetric.
        - 'hermitian' refers to both complex Hermitian and real Hermitian.
        - 'nonsymmetric' i.e. nonsymmetric in a hermitian sense.

        Note, in the strictly real case, symmetric and hermitian are the same.
        Note, this flag does not denote definiteness of the operator.
    strength : str, list
        Method used to determine the strength of connection between unknowns of
        the linear system.  Method-specific parameters may be passed in using a
        tuple, e.g. strength=('symmetric',{'theta' : 0.25 }). If strength=None,
        all nonzero entries of the matrix are considered strong.
        Choose from 'symmetric', 'classical', 'evolution', 'algebraic_distance',
        'affinity', ('predefined', {'C' : csr_array}), None.
    aggregate : str, list
        Method used to aggregate nodes.
        Choose from 'standard', 'lloyd', 'naive', 'pairwise',
        ('predefined', {'AggOp' : csr_array}).
    smooth : list
        Method used to smooth the tentative prolongator.  Method-specific
        parameters may be passed in using a tuple, e.g.  smooth=
        ('jacobi',{'filter' : True }).
        Choose from 'jacobi', 'richardson', 'energy', None.
    presmoother : tuple, str, list
        Defines the presmoother for the multilevel cycling.  The default block
        Gauss-Seidel option defaults to point-wise Gauss-Seidel, if the matrix
        is CSR or is a BSR matrix with blocksize of 1.
    postsmoother : tuple, str, list
        Same as presmoother, except defines the postsmoother.
    improve_candidates : tuple, str, list
        The ith entry defines the method used to improve the candidates B on
        level i.  If the list is shorter than max_levels, then the last entry
        will define the method for all levels lower.  If tuple or string, then
        this single relaxation descriptor defines improve_candidates on all
        levels.
        The list elements are relaxation descriptors of the form used for
        presmoother and postsmoother.  A value of None implies no action on B.
    max_levels : int
        Maximum number of levels to be used in the multilevel solver.
    max_coarse : int
        Maximum number of variables permitted on the coarse grid.
    diagonal_dominance : bool, tuple
        If True (or the first tuple entry is True), then avoid coarsening
        diagonally dominant rows.  The second tuple entry requires a
        dictionary, where the key value 'theta' is used to tune the diagonal
        dominance threshold.
    keep : bool
        Flag to indicate keeping extra operators in the hierarchy for
        diagnostics.  For example, if True, then strength of connection (C),
        tentative prolongation (T), and aggregation (AggOp) are kept.
    transfer_budget : None, int, float, dict
        Optional hard limit on stored transfer-operator nonzeros. A scalar is
        equivalent to ``{'max_nnz': scalar}``. The dictionary accepts:

        - ``'max_nnz'``: maximum total number of nonzeros stored in ``P`` and,
          by default, ``R`` over all levels.
        - ``'include_restriction'``: when False, count and filter only ``P``.

        Filtering always retains the tentative prolongator pattern, so the
        supplied near-nullspace candidates remain representable. A
        ``MemoryError`` is raised if the required pattern does not fit.
    **kwargs : dict
        Extra keywords passed to the Multilevel class

        =============   =======================================================
        cycle_type      ['V','W','F'], Structrure of multigrid cycle
        coarse_solver   ['splu', 'lu', 'cholesky, 'pinv', 'gauss_seidel', ... ]
                        Solver used at the coarsest level of the MG hierarchy.
                        Optionally, may be a tuple (fn, args), where fn is a
                        string such as ['splu', 'lu', ...] or a callable
                        function, and args is a dictionary of arguments to be
                        passed to fn.
        =============   =======================================================

        See MultiLevel class for more details.

    Returns
    -------
    MultilevelSolver
        Multigrid hierarchy of matrices and prolongation operators.

    See Also
    --------
    MultilevelSolver
    classical.ruge_stuben_solver
    aggregation.root_node_solver

    Notes
    -----
        - This method implements classical-style SA, not root-node style SA
          (see aggregation.rootnode_solver).  See [1]_.

        - The additional parameters are passed through as arguments to
          MultilevelSolver.  Refer to pyamg.MultilevelSolver for additional
          documentation.

        - At each level, four steps are executed in order to define the coarser
          level operator.

          1. Matrix A is given and used to derive a strength matrix, C.

          2. Based on the strength matrix, indices are grouped or aggregated.

          3. The aggregates define coarse nodes and a tentative prolongation
             operator T is defined by injection

          4. The tentative prolongation operator is smoothed by a relaxation
             scheme to improve the quality and extent of interpolation from the
             aggregates to fine nodes.

        - The parameters smooth, strength, aggregate, presmoother, postsmoother
          can be varied on a per level basis.  For different methods on
          different levels, use a list as input so that the i-th entry defines
          the method at the i-th level.  If there are more levels in the
          hierarchy than list entries, the last entry will define the method
          for all levels lower.

          Examples are:
          smooth=[('jacobi', {'omega':1.0}), None, 'jacobi']
          presmoother=[('block_gauss_seidel', {'sweep':symmetric}), 'sor']
          aggregate=['standard', 'naive']
          strength=[('symmetric', {'theta':0.25}), ('symmetric', {'theta':0.08})]

        - Predefined strength of connection and aggregation schemes can be
          specified.  These options are best used together, but aggregation can
          be predefined while strength of connection is not.

          For predefined strength of connection, use a list consisting of
          tuples of the form ('predefined', {'C' : C0}), where C0 is a
          csr_array and each degree-of-freedom in C0 represents a supernode.
          For instance to predefine a three-level hierarchy, use
          [('predefined', {'C' : C0}), ('predefined', {'C' : C1}) ].

          Similarly for predefined aggregation, use a list of tuples.  For
          instance to predefine a three-level hierarchy, use [('predefined',
          {'AggOp' : Agg0}), ('predefined', {'AggOp' : Agg1}) ], where the
          dimensions of A, Agg0 and Agg1 are compatible, i.e.  Agg0.shape[1] ==
          A.shape[0] and Agg1.shape[1] == Agg0.shape[0].  Each AggOp is a
          csr_array.

    References
    ----------
    .. [1] Vanek, P. and Mandel, J. and Brezina, M.,
       "Algebraic Multigrid by Smoothed Aggregation for
       Second and Fourth Order Elliptic Problems",
       Computing, vol. 56, no. 3, pp. 179--196, 1996.
       http://citeseer.ist.psu.edu/vanek96algebraic.html

    Examples
    --------
    >>> from pyamg import smoothed_aggregation_solver
    >>> from pyamg.gallery import poisson
    >>> from scipy.sparse.linalg import cg
    >>> import numpy as np
    >>> A = poisson((100,100), format='csr')           # matrix
    >>> b = np.ones((A.shape[0]))                      # RHS
    >>> ml = smoothed_aggregation_solver(A)            # AMG solver
    >>> M = ml.aspreconditioner(cycle='V')             # preconditioner
    >>> x,info = cg(A, b, rtol=1e-8, maxiter=30, M=M)   # solve with CG

    """
    if not issparse(A) or A.format not in ('bsr', 'csr'):
        try:
            A = csr_array(A)
            warn('Implicit conversion of A to CSR', SparseEfficiencyWarning)
        except Exception as e:
            raise TypeError('Argument A must have type csr_array or bsr_array, '
                            'or be convertible to csr_array') from e

    A = asfptype(A)
    transfer_budget = _parse_transfer_budget(transfer_budget)

    if symmetry not in ('symmetric', 'hermitian', 'nonsymmetric'):
        raise ValueError('Expected "symmetric", "nonsymmetric" or "hermitian" '
                         'for the symmetry parameter ')
    A.symmetry = symmetry

    if A.shape[0] != A.shape[1]:
        raise ValueError('expected square matrix')

    # Right near nullspace candidates use constant for each variable as default
    if B is None:
        B = np.kron(np.ones((int(A.shape[0]/get_blocksize(A)), 1), dtype=A.dtype),
                    np.eye(get_blocksize(A), dtype=A.dtype))
    else:
        B = np.asarray(B, dtype=A.dtype)
        if len(B.shape) == 1:
            B = B.reshape(-1, 1)
        if B.shape[0] != A.shape[0]:
            raise ValueError('The shape of near null-space modes B is incorrect')
        if B.shape[1] < get_blocksize(A):
            warn('Having less target vectors, B.shape[1], than blocksize of A '
                 'can degrade convergence factors.')

    # Left near nullspace candidates
    if A.symmetry == 'nonsymmetric':
        if BH is None:
            BH = B.copy()
        else:
            BH = np.asarray(BH, dtype=A.dtype)
            if len(BH.shape) == 1:
                BH = BH.reshape(-1, 1)
            if BH.shape[1] != B.shape[1]:
                raise ValueError('The number of left and right near null-space '
                                 'modes B and BH must be equal')
            if BH.shape[0] != A.shape[0]:
                raise ValueError('The shape of near null-space modes B is incorrect')

    # Levelize the user parameters, so that they become lists describing the
    # desired user option on each level.
    max_levels, max_coarse, strength =\
        levelize_strength_or_aggregation(strength, max_levels, max_coarse)
    max_levels, max_coarse, aggregate =\
        levelize_strength_or_aggregation(aggregate, max_levels, max_coarse)
    improve_candidates =\
        levelize_smooth_or_improve_candidates(improve_candidates, max_levels)
    smooth = levelize_smooth_or_improve_candidates(smooth, max_levels)

    # Construct multilevel structure
    levels = []
    levels.append(MultilevelSolver.Level())
    levels[-1].A = A          # matrix

    # Append near nullspace candidates
    levels[-1].B = B          # right candidates
    if A.symmetry == 'nonsymmetric':
        levels[-1].BH = BH    # left candidates

    while len(levels) < max_levels and\
            int(levels[-1].A.shape[0]/get_blocksize(levels[-1].A)) > max_coarse:
        _extend_hierarchy(levels, strength, aggregate, smooth,
                          improve_candidates, diagonal_dominance, keep,
                          transfer_budget, max_levels, max_coarse)

    ml = MultilevelSolver(levels, **kwargs)
    if transfer_budget is not None:
        ml.transfer_budget = transfer_budget
        ml.transfer_budget_nnz = transfer_budget['used_nnz']
        ml.transfer_budget_exceeded = (
            ml.transfer_budget_nnz > transfer_budget['max_nnz'])
        ml.transfer_budget_level_nnz = transfer_budget['level_nnz']
    change_smoothers(ml, presmoother, postsmoother)
    return ml


def _extend_hierarchy(levels, strength, aggregate, smooth, improve_candidates,
                      diagonal_dominance=False, keep=True,
                      transfer_budget=None, max_levels=10, max_coarse=10):
    """Extend the multigrid hierarchy.

    Service routine to implement the strength of connection, aggregation,
    tentative prolongation construction, and prolongation smoothing.  Called by
    smoothed_aggregation_solver.

    """
    def unpack_arg(v):
        if isinstance(v, tuple):
            return v[0], v[1]
        return v, {}

    A = levels[-1].A
    B = levels[-1].B
    AH = None
    BH = None
    TH = None
    if A.symmetry == 'nonsymmetric':
        AH = A.T.conjugate().asformat(A.format)
        BH = levels[-1].BH

    # Compute the strength-of-connection matrix C, where larger
    # C[i,j] denote stronger couplings between i and j.
    fn, kwargs = unpack_arg(strength[len(levels)-1])
    if fn == 'symmetric':
        C = symmetric_strength_of_connection(A, **kwargs)
    elif fn == 'classical':
        C = classical_strength_of_connection(A, **kwargs)
    elif fn == 'distance':
        C = distance_strength_of_connection(A, **kwargs)
    elif fn in ('ode', 'evolution'):
        if 'B' in kwargs:
            C = evolution_strength_of_connection(A, **kwargs)
        else:
            C = evolution_strength_of_connection(A, B, **kwargs)
    elif fn == 'energy_based':
        C = energy_based_strength_of_connection(A, **kwargs)
    elif fn == 'predefined':
        C = kwargs['C'].tocsr()
    elif fn == 'algebraic_distance':
        C = algebraic_distance(A, **kwargs)
    elif fn == 'affinity':
        C = affinity_distance(A, **kwargs)
    elif fn is None:
        C = A.tocsr()
    else:
        raise ValueError(f'Unrecognized strength of connection method: {fn!s}')

    # Avoid coarsening diagonally dominant rows
    flag, kwargs = unpack_arg(diagonal_dominance)
    if flag:
        C = eliminate_diag_dom_nodes(A, C, **kwargs)

    # Compute the aggregation matrix AggOp (i.e., the nodal coarsening of A).
    # AggOp is a boolean matrix, where the sparsity pattern for the k-th column
    # denotes the fine-grid nodes agglomerated into k-th coarse-grid node.
    fn, kwargs = unpack_arg(aggregate[len(levels)-1])
    Cnodes = None
    if fn == 'standard':
        AggOp, Cnodes = standard_aggregation(C, **kwargs)
    elif fn == 'naive':
        AggOp, Cnodes = naive_aggregation(C, **kwargs)
    elif fn == 'lloyd':
        AggOp, Cnodes = lloyd_aggregation(C, **kwargs)
    elif fn == 'balanced lloyd':
        if 'pad' in kwargs:
            kwargs['A'] = A
        AggOp, Cnodes = balanced_lloyd_aggregation(C, **kwargs)
    elif fn == 'metis':
        AggOp = metis_aggregation(C, **kwargs)
    elif fn == 'pairwise':
        AggOp = pairwise_aggregation(A, **kwargs)[0]
    elif fn == 'predefined':
        AggOp = kwargs['AggOp'].tocsr()
    else:
        raise ValueError(f'Unrecognized aggregation method {fn!s}')

    # Improve near nullspace candidates by relaxing on A B = 0
    fn, kwargs = unpack_arg(improve_candidates[len(levels)-1])
    if fn is not None:
        b = np.zeros((A.shape[0], 1), dtype=A.dtype)
        B = relaxation_as_linear_operator((fn, kwargs), A, b) @ B
        levels[-1].B = B
        if A.symmetry == 'nonsymmetric':
            BH = relaxation_as_linear_operator((fn, kwargs), AH, b) @ BH
            levels[-1].BH = BH

    # Compute the tentative prolongator, T, which is a tentative interpolation
    # matrix from the coarse-grid to the fine-grid.  T exactly interpolates
    # B_fine = T B_coarse.
    B_fine = B
    BH_fine = BH
    T, B = fit_candidates(AggOp, B)
    if A.symmetry == 'nonsymmetric':
        TH, BH = fit_candidates(AggOp, BH)
    else:
        TH = None
        BH = None

    required_nnz = int(T.nnz)
    if transfer_budget is not None and transfer_budget['include_restriction']:
        required_nnz += int(TH.nnz if TH is not None else T.nnz)

    if transfer_budget is not None:
        transfer_budget['reserved_nnz'] = 0
        coarse_nodes = int(B.shape[0] / T.blocksize[0])
        another_level = (
            len(levels) + 1 < max_levels and coarse_nodes > max_coarse)
        if another_level:
            transfer_budget['reserved_nnz'] = _future_minimum_transfer_nnz(
                A, T, B, strength, aggregate,
                max_levels - len(levels), max_coarse,
                transfer_budget['include_restriction'])

    # Smooth the tentative prolongator, so that it's accuracy is greatly
    # improved for algebraically smooth error.
    fn, kwargs = unpack_arg(smooth[len(levels)-1])
    if fn == 'jacobi':
        P = jacobi_prolongation_smoother(A, T, C, B, **kwargs)
    elif fn == 'richardson':
        P = richardson_prolongation_smoother(A, T, **kwargs)
    elif fn == 'energy':
        P = energy_prolongation_smoother(A, T, C, B, None, (False, {}), **kwargs)
    elif fn is None:
        P = T
    else:
        raise ValueError(f'Unrecognized prolongation smoother method {fn!s}')

    # Compute the restriction matrix, R, which interpolates from the fine-grid
    # to the coarse-grid.  If A is nonsymmetric, then R must be constructed
    # based on A.H.  Otherwise R = P.H or P.T.
    symmetry = A.symmetry
    if symmetry == 'hermitian':
        R = P.T.conjugate()
    elif symmetry == 'symmetric':
        R = P.T
    elif symmetry == 'nonsymmetric':
        fn, kwargs = unpack_arg(smooth[len(levels)-1])
        if fn == 'jacobi':
            R = jacobi_prolongation_smoother(AH, TH, C, BH, **kwargs).T.conjugate()
        elif fn == 'richardson':
            R = richardson_prolongation_smoother(AH, TH, **kwargs).T.conjugate()
        elif fn == 'energy':
            R = energy_prolongation_smoother(AH, TH, C, BH, None, (False, {}),
                                             **kwargs)
            R = R.T.conjugate()
        elif fn is None:
            R = T.T.conjugate()
        else:
            raise ValueError(f'Unrecognized prolongation smoother method {fn!s}')
    else:
        raise ValueError('Unrecognized symmetry.')

    if transfer_budget is not None:
        P, R, transfer_nnz = _apply_transfer_budget(
            P, T, B, B_fine, R, TH, BH, BH_fine, transfer_budget, symmetry,
            required_nnz)
        levels[-1].transfer_nnz = transfer_nnz

    if keep:
        levels[-1].C = C            # strength of connection matrix
        levels[-1].AggOp = AggOp    # aggregation operator
        levels[-1].Cnodes = Cnodes  # centers used to generate aggregates
        levels[-1].T = T            # tentative prolongator
        if TH is not None:
            levels[-1].TH = TH

    levels[-1].P = P  # smoothed prolongator
    levels[-1].R = R  # restriction operator

    levels.append(MultilevelSolver.Level())
    A = R @ A @ P              # Galerkin operator
    A.symmetry = symmetry
    levels[-1].A = A
    levels[-1].B = B           # right near nullspace candidates

    if A.symmetry == 'nonsymmetric':
        levels[-1].BH = BH     # left near nullspace candidates
