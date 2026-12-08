"""Test smoothed aggregation solver."""
import warnings
import numpy as np
from numpy.testing import TestCase, assert_approx_equal, \
    assert_array_almost_equal
from scipy import sparse
from scipy.sparse import SparseEfficiencyWarning
from scipy.sparse.linalg import gmres

from pyamg.util.utils import diag_sparse
from pyamg.gallery import poisson, linear_elasticity, \
    gauge_laplacian, load_example
from pyamg.aggregation.aggregation import (
    smoothed_aggregation_solver, TransferBudgetError)


def jump_diffusion_matrix(grid_size, jump=1e4):
    graph = poisson((grid_size, grid_size), format='csr').tolil()
    graph.setdiag(0)
    graph = graph.tocsr()

    coefficient = np.ones((grid_size, grid_size))
    coefficient[3:6, :] = jump
    coefficient[15:17, 5:10] = 1.0 / jump
    coefficient[9:11, 17:20] = 1.0 / jump

    rows, cols = graph.nonzero()
    edge_coefficient = np.sqrt(
        coefficient.ravel()[rows] * coefficient.ravel()[cols])
    data = graph.data * edge_coefficient
    A = sparse.csr_array(
        (data, (rows, cols)), shape=(grid_size**2, grid_size**2))
    A = A + sparse.diags(-np.asarray(A.sum(axis=1)).ravel() + 1.0)
    return A.tocsr()


class TestParameters(TestCase):
    def setUp(self):
        self.cases = []

        self.cases.append((poisson((100,), format='csr'), None))
        self.cases.append((poisson((10, 10), format='csr'), None))
        self.cases.append(linear_elasticity((7, 7), format='bsr'))

    def run_cases(self, opts):
        for A, B in self.cases:
            ml = smoothed_aggregation_solver(A, B, max_coarse=5, **opts)

            np.random.seed(1883275855)  # make tests repeatable

            x = np.random.rand(A.shape[0])
            b = A @ np.random.rand(A.shape[0])

            residuals = []
            x_sol = ml.solve(b, x0=x, maxiter=30, tol=1e-10, residuals=residuals)
            del x_sol
            convergence_ratio = (residuals[-1] / residuals[0])**(1.0 / len(residuals))
            assert convergence_ratio < 0.9

    def test_strength_of_connection(self):
        for strength in ['symmetric', 'evolution']:
            self.run_cases({'strength': strength})

    def test_aggregation_method(self):
        for aggregate in ['standard', 'lloyd', 'balanced lloyd']:
            self.run_cases({'aggregate': aggregate})

    def test_prolongation_smoother(self):
        for smooth in ['jacobi', 'richardson', 'energy']:
            self.run_cases({'smooth': smooth})

    def test_smoothers(self):
        smoothers = []
        smoothers.append('gauss_seidel')
        # smoothers.append( ('sor',{'omega':0.9}) )
        smoothers.append(('gauss_seidel', {'sweep': 'symmetric'}))

        for pre in smoothers:
            for post in smoothers:
                self.run_cases({'presmoother': pre, 'postsmoother': post})

    def test_coarse_solvers(self):
        solvers = []
        solvers.append('splu')
        solvers.append('lu')
        solvers.append('cg')
        solvers.append('gauss_seidel')
        solvers.append('block_gauss_seidel')
        solvers.append('gauss_seidel_nr')
        solvers.append('jacobi')

        for solver in solvers:
            self.run_cases({'coarse_solver': solver})

    def test_diagonal_dominance(self):
        diagonal_dominance = []
        diagonal_dominance.append((False, {'theta': 1.1}))
        diagonal_dominance.append((True, {'theta': 1.1}))
        diagonal_dominance.append(True)
        diagonal_dominance.append(False)

        for dd in diagonal_dominance:
            self.run_cases({'diagonal_dominance': dd})


class TestComplexParameters(TestCase):
    def setUp(self):
        self.cases = []

        # Consider "Helmholtz" like problems with an imaginary shift so that
        # the operator should still be SPD in a sense and SA should perform
        # well.
        # There are better near nullspace vectors than the default,
        #   but a constant should give a convergent solver, nonetheless.
        A = poisson((100,), format='csr')
        A = A + 1.0j * sparse.eye_array(A.shape[0], A.shape[1])
        self.cases.append((A, None))
        A = poisson((10, 10), format='csr')
        A = A + 1.0j * sparse.eye_array(A.shape[0], A.shape[1])
        self.cases.append((A, None))

    def run_cases(self, opts):
        for A, B in self.cases:
            ml = smoothed_aggregation_solver(A, B, max_coarse=5, **opts)

            np.random.seed(776825606)  # make tests repeatable

            x = np.random.rand(A.shape[0]) + 1.0j * np.random.rand(A.shape[0])
            b = A @ np.random.rand(A.shape[0])
            residuals = []

            x_sol = ml.solve(b, x0=x, maxiter=30, tol=1e-10, residuals=residuals)
            del x_sol
            convergence_ratio = (residuals[-1] / residuals[0])**(1.0 / len(residuals))
            assert convergence_ratio < 0.9

    def test_strength_of_connection(self):
        warnings.simplefilter('ignore', SparseEfficiencyWarning)
        for strength in ['classical', 'symmetric']:
            self.run_cases({'strength': strength})

    def test_aggregation_method(self):
        for aggregate in ['standard', 'lloyd', 'balanced lloyd']:
            self.run_cases({'aggregate': aggregate})

    def test_prolongation_smoother(self):
        for smooth in ['jacobi', 'richardson',
                       ('energy', {'krylov': 'cgnr', 'weighting': 'diagonal'}),
                       ('energy', {'krylov': 'gmres'})]:
            self.run_cases({'smooth': smooth})

    def test_smoothers(self):
        smoothers = []
        smoothers.append('gauss_seidel')
        smoothers.append(('gauss_seidel', {'sweep': 'symmetric'}))
        smoothers.append(('gauss_seidel_ne', {'sweep': 'symmetric'}))
        smoothers.append(('gauss_seidel_nr', {'sweep': 'symmetric'}))

        for pre in smoothers:
            for post in smoothers:
                self.run_cases({'presmoother': pre, 'postsmoother': post})

    def test_coarse_solvers(self):
        solvers = []
        solvers.append('splu')
        solvers.append('lu')
        solvers.append('cg')
        solvers.append('pinv')

        for solver in solvers:
            self.run_cases({'coarse_solver': solver})

    def test_diagonal_dominance(self):
        diagonal_dominance = []
        diagonal_dominance.append((False, {'theta': 1.1}))
        diagonal_dominance.append((True, {'theta': 1.1}))
        diagonal_dominance.append(True)
        diagonal_dominance.append(False)

        for dd in diagonal_dominance:
            self.run_cases({'diagonal_dominance': dd})


class TestSolverPerformance(TestCase):
    def setUp(self):
        self.cases = []

        A = poisson((5000,), format='csr')
        self.cases.append((A, None, 0.4, 'symmetric',
                           ('jacobi', {'omega': 4.0 / 3.0})))
        self.cases.append((A, None, 0.4, 'symmetric',
                           ('energy', {'krylov': 'cg'})))
        self.cases.append((A, None, 0.5, 'symmetric',
                           ('energy', {'krylov': 'gmres'})))

        A = poisson((60, 60), format='csr')
        self.cases.append((A, None, 0.42, 'symmetric',
                           ('jacobi', {'omega': 4.0 / 3.0})))
        self.cases.append((A, None, 0.42, 'symmetric',
                           ('energy', {'krylov': 'cg'})))
        self.cases.append((A, None, 0.42, 'symmetric',
                           ('energy', {'krylov': 'cgnr',
                                       'weighting': 'diagonal'})))

        A, B = linear_elasticity((50, 50), format='bsr')
        self.cases.append((A, B, 0.32, 'symmetric',
                           ('jacobi', {'omega': 4.0 / 3.0})))
        self.cases.append((A, B, 0.22, 'symmetric',
                           ('energy', {'krylov': 'cg'})))
        self.cases.append((A, B, 0.42, 'symmetric',
                           ('energy', {'krylov': 'cgnr',
                                       'weighting': 'diagonal'})))
        self.cases.append((A, B, 0.42, 'symmetric',
                           ('energy', {'krylov': 'gmres'})))

    def test_basic(self):
        """Check that method converges at a reasonable rate."""
        for A, B, c_factor, symmetry, smooth in self.cases:
            ml = smoothed_aggregation_solver(A, B, symmetry=symmetry,
                                             smooth=smooth, max_coarse=10)

            np.random.seed(3009521727)  # make tests repeatable

            x = np.random.rand(A.shape[0])
            b = A @ np.random.rand(A.shape[0])

            residuals = []
            x_sol = ml.solve(b, x0=x, maxiter=20, tol=1e-10,
                             residuals=residuals)
            del x_sol

            avg_convergence_ratio =\
                (residuals[-1] / residuals[0]) ** (1.0 / len(residuals))
            # print "Real Test:   %1.3e,  %1.3e,  %d,  %1.3e" % \
            #   (avg_convergence_ratio, c_factor, len(ml.levels),
            #    ml.operator_complexity())

            assert avg_convergence_ratio < c_factor

    def test_DAD(self):
        A = poisson((50, 50), format='csr')

        x = np.random.rand(A.shape[0])
        b = np.random.rand(A.shape[0])

        D = diag_sparse(1.0 / np.sqrt(10 ** (12 * np.random.rand(A.shape[0]) - 6)))
        D = D.tocsr()
        D_inv = diag_sparse(1.0 / D.data)

        # DAD = D @ A @ D

        B = np.ones((A.shape[0], 1))

        # TODO force 2 level method and check that result is the same
        kwargs = {'max_coarse': 1, 'max_levels': 2, 'coarse_solver': 'splu'}

        sa = smoothed_aggregation_solver(D @ A @ D, D_inv @ B, **kwargs)

        residuals = []
        x_sol = sa.solve(b, x0=x, maxiter=10, tol=1e-12, residuals=residuals)
        del x_sol

        avg_convergence_ratio =\
            (residuals[-1] / residuals[0]) ** (1.0 / len(residuals))

        # print "Diagonal Scaling Test:   %1.3e,  %1.3e" %
        # (avg_convergence_ratio, 0.25)
        assert avg_convergence_ratio < 0.25

    def test_improve_candidates(self):

        # test improve_candidates for the Poisson problem and elasticity, where
        # rho_scale is the amount that each successive improve_candidates
        # option should improve convergence over the previous
        # improve_candidates option.
        improve_candidates_list = [
            None, [('block_gauss_seidel', {'iterations': 4, 'sweep': 'symmetric'})]]
        # make tests repeatable
        np.random.seed(3296288469)

        cases = []
        A_elas, B_elas = linear_elasticity((60, 60), format='bsr')
        # Matrix, Candidates, rho_scale
        cases.append((poisson((61, 61), format='csr'),
                      np.ones((61 * 61, 1)), 0.9))
        cases.append((A_elas, B_elas, 0.9))
        for (A, B, rho_scale) in cases:
            last_rho = -1.0
            x0 = np.random.rand(A.shape[0], 1)
            b = np.random.rand(A.shape[0], 1)
            for ic in improve_candidates_list:
                ml = smoothed_aggregation_solver(A, B, max_coarse=10,
                                                 improve_candidates=ic)
                residuals = []
                x_sol = ml.solve(b, x0=x0, maxiter=20, tol=1e-10,
                                 residuals=residuals)
                del x_sol
                rho = (residuals[-1] / residuals[0]) ** (1.0 / len(residuals))
                if last_rho == -1.0:
                    last_rho = rho
                else:
                    # each successive improve_candidates option should be an
                    # improvement on the previous print "\nimprove_candidates
                    # Test: %1.3e, %1.3e,
                    # %d\n"%(rho,rho_scale*last_rho,A.shape[0])
                    assert rho < rho_scale * last_rho
                    last_rho = rho

    def test_symmetry(self):
        # Test that a basic V-cycle yields a symmetric linear operator.  Common
        # reasons for failure are problems with using the same rho for the
        # pres/post-smoothers and using the same block_D_inv for
        # pre/post-smoothers.

        n = 500
        A = poisson((n,), format='csr')
        smoothers = [('gauss_seidel', {'sweep': 'symmetric'}),
                     ('schwarz', {'sweep': 'symmetric'}),
                     ('block_gauss_seidel', {'sweep': 'symmetric'}),
                     'jacobi', 'block_jacobi']
        rng = np.arange(1, n + 1, dtype='float').reshape(-1, 1)
        Bs = [np.ones((n, 1)), np.hstack((np.ones((n, 1)), rng))]

        # TODO:
        # why does python 3 require significant=6 while python 2 passes
        # why does python 3 yield a different dot() below than python 2
        # only for: ('gauss_seidel', {'sweep': 'symmetric'})
        for smoother in smoothers:
            for B in Bs:
                ml = smoothed_aggregation_solver(A, B, max_coarse=10,
                                                 presmoother=smoother,
                                                 postsmoother=smoother)
                P = ml.aspreconditioner()
                np.random.seed(3849986793)
                x = np.random.rand(n,)
                y = np.random.rand(n,)
                out = (np.dot(P @ x, y), np.dot(x, P @ y))
                # print("smoother = %s %g %g" % (smoother, out[0], out[1]))
                assert_approx_equal(out[0], out[1])

    def test_nonsymmetric(self):
        # problem data
        data = load_example('recirc_flow')
        A = data['A'].tocsr()
        B = data['B']
        np.random.seed(355704255)
        x0 = np.random.rand(A.shape[0])
        b = A @ np.random.rand(A.shape[0])
        # solver parameters
        smooth = ('energy', {'krylov': 'gmres'})
        SA_build_args = {'max_coarse': 25, 'coarse_solver': 'pinv',
                         'symmetry': 'nonsymmetric'}
        SA_solve_args = {'cycle': 'V', 'maxiter': 20, 'tol': 1e-8}
        strength = [('evolution', {'k': 2, 'epsilon': 8.0})]
        smoother = ('gauss_seidel_nr', {'sweep': 'symmetric', 'iterations': 1})
        improve_candidates = [('gauss_seidel_nr',
                               {'sweep': 'symmetric', 'iterations': 4}), None]
        # Construct solver with nonsymmetric parameters
        sa = smoothed_aggregation_solver(A, B=B, smooth=smooth,
                                         improve_candidates=improve_candidates,
                                         strength=strength,
                                         presmoother=smoother,
                                         postsmoother=smoother,
                                         **SA_build_args)
        residuals = []
        # stand-alone solve
        x = sa.solve(b, x0=x0, residuals=residuals, **SA_solve_args)
        residuals = np.array(residuals)
        avg_convergence_ratio =\
            (residuals[-1] / residuals[0]) ** (1.0 / len(residuals))
        assert avg_convergence_ratio < 0.65
        # accelerated solve
        residuals = []
        x = sa.solve(b, x0=x0, residuals=residuals, accel='gmres',
                     **SA_solve_args)
        del x
        residuals = np.array(residuals)
        avg_convergence_ratio =\
            (residuals[-1] / residuals[0]) ** (1.0 / len(residuals))
        assert avg_convergence_ratio < 0.45

        # test that nonsymmetric parameters give the same result as symmetric
        # parameters for Poisson problem
        A = poisson((15, 15), format='csr')
        strength = 'symmetric'
        SA_build_args['symmetry'] = 'nonsymmetric'
        sa_nonsymm = smoothed_aggregation_solver(A, B=np.ones((A.shape[0], 1)),
                                                 smooth=smooth,
                                                 strength=strength,
                                                 presmoother=smoother,
                                                 postsmoother=smoother,
                                                 improve_candidates=None,
                                                 **SA_build_args)
        SA_build_args['symmetry'] = 'symmetric'
        sa_symm = smoothed_aggregation_solver(A, B=np.ones((A.shape[0], 1)),
                                              smooth=smooth,
                                              strength=strength,
                                              presmoother=smoother,
                                              postsmoother=smoother,
                                              improve_candidates=None,
                                              **SA_build_args)
        for (symm_lvl, nonsymm_lvl) in zip(sa_nonsymm.levels, sa_symm.levels, strict=False):
            assert_array_almost_equal(symm_lvl.A.toarray(),
                                      nonsymm_lvl.A.toarray())

    def test_coarse_solver_opts(self):
        # these tests are meant to test whether coarse solvers are correctly
        # passed parameters

        A = poisson((30, 30), format='csr')
        b = np.random.rand(A.shape[0], 1)

        # for each pair, the first entry should yield an SA solver that
        # converges in fewer iterations for a basic Poisson problem
        coarse_solver_pairs = [(('jacobi', {'iterations': 30}), 'jacobi')]
        coarse_solver_pairs.append((('gauss_seidel', {'iterations': 30}),
                                    'gauss_seidel'))
        coarse_solver_pairs.append(('gauss_seidel', 'jacobi'))
        coarse_solver_pairs.append(('cg', ('cg', {'tol': 10.0})))
        coarse_solver_pairs.append(('pinv', ('pinv', {'rtol': 1.0})))

        for coarse1, coarse2 in coarse_solver_pairs:
            r1 = []
            r2 = []
            sa1 = smoothed_aggregation_solver(A, coarse_solver=coarse1,
                                              max_coarse=500)
            sa2 = smoothed_aggregation_solver(A, coarse_solver=coarse2,
                                              max_coarse=500)
            x1 = sa1.solve(b, residuals=r1)
            x2 = sa2.solve(b, residuals=r2)
            del x1, x2
            assert (len(r1) + 5) < len(r2)

    def test_matrix_formats(self):
        warnings.simplefilter('ignore', SparseEfficiencyWarning)

        # Do dense, csr, bsr and csc versions of A all yield the same solver
        A = poisson((7, 7), format='csr')
        cases = [A.tobsr(blocksize=(1, 1))]
        cases.append(A.tocsc())
        cases.append(A.toarray())

        sa_old = smoothed_aggregation_solver(A, max_coarse=10)
        for AA in cases:
            sa_new = smoothed_aggregation_solver(AA, max_coarse=10)
            Ac_old = sa_old.levels[-1].A.toarray()
            Ac_new = sa_new.levels[-1].A.toarray()
            assert np.abs(np.ravel(Ac_old - Ac_new)).max() < 0.01
            sa_old = sa_new


class TestComplexSolverPerformance(TestCase):
    """Test imaginary examples.

    Notes
    -----
    Examples from
        "Algebraic Multigrid Solvers for Complex-Valued Matrices",
            Maclachlan, Oosterlee,
         Vol. 30, SIAM J. Sci. Comp, 2008

    """

    def setUp(self):
        self.cases = []

        # Test 1
        A = poisson((5000,), format='csr')
        Ai = A + 1.0j * sparse.eye_array(A.shape[0], A.shape[1])
        self.cases.append((Ai, None, 0.12, 'symmetric',
                           ('jacobi', {'omega': 4.0 / 3.0})))
        self.cases.append((Ai, None, 0.12, 'symmetric',
                           ('energy', {'krylov': 'gmres'})))

        # Test 2
        A = poisson((71, 71), format='csr')
        Ai = A + (0.625 / 0.01) * 1j * sparse.eye_array(A.shape[0], A.shape[1])
        self.cases.append((Ai, None, 1e-3, 'symmetric',
                           ('jacobi', {'omega': 4.0 / 3.0})))
        self.cases.append((Ai, None, 1e-3, 'symmetric',
                           ('energy', {'krylov': 'cgnr', 'weighting': 'diagonal'})))

        # Test 3
        A = poisson((60, 60), format='csr')
        Ai = 1.0j * A
        self.cases.append((Ai, None, 0.3, 'symmetric',
                           ('jacobi', {'omega': 4.0 / 3.0})))
        self.cases.append((Ai, None, 0.6, 'symmetric',
                           ('energy', {'krylov': 'cgnr', 'maxiter': 8,
                                       'weighting': 'diagonal'})))
        self.cases.append((Ai, None, 0.6, 'symmetric',
                           ('energy', {'krylov': 'gmres', 'maxiter': 8,
                                       'weighting': 'diagonal'})))

        # Test 4
        # Use an "inherently" imaginary problem, the Gauge Laplacian in 2D from
        # Quantum Chromodynamics,
        A = gauge_laplacian(70, spacing=1.0, beta=0.41)
        self.cases.append((A, None, 0.4, 'hermitian',
                           ('jacobi', {'omega': 4.0 / 3.0})))
        self.cases.append((A, None, 0.4, 'hermitian',
                           ('energy', {'krylov': 'cg'})))

    def test_basic(self):
        """Check that method converges at a reasonable rate."""
        for A, B, c_factor, symmetry, smooth in self.cases:
            A = sparse.csr_array(A)

            ml = smoothed_aggregation_solver(A, B, symmetry=symmetry,
                                             smooth=smooth, max_coarse=10)

            np.random.seed(2113979713)  # make tests repeatable

            x = np.random.rand(A.shape[0]) + 1.0j * np.random.rand(A.shape[0])
            b = A @ np.random.rand(A.shape[0])
            residuals = []

            x_sol = ml.solve(b, x0=x, maxiter=20, tol=1e-10,
                             residuals=residuals)
            del x_sol

            avg_convergence_ratio =\
                (residuals[-1] / residuals[0]) ** (1.0 / len(residuals))

            # print "Complex Test:   %1.3e,  %1.3e,  %d,  %1.3e" % \
            #    (avg_convergence_ratio, c_factor,
            #     len(ml.levels), ml.operator_complexity())
            assert avg_convergence_ratio < c_factor

    def test_nonhermitian(self):
        # problem data
        data = load_example('helmholtz_2D')
        A = data['A'].tocsr()
        B = data['B']
        np.random.seed(28082572)
        x0 = np.random.rand(A.shape[0]) + 1.0j * np.random.rand(A.shape[0])
        b = A @ np.random.rand(A.shape[0]) + 1.0j * (A @ np.random.rand(A.shape[0]))
        # solver parameters
        smooth = ('energy', {'krylov': 'gmres'})
        SA_build_args = {'max_coarse': 25, 'coarse_solver': 'pinv',
                         'symmetry': 'symmetric'}
        SA_solve_args = {'cycle': 'V', 'maxiter': 20, 'tol': 1e-8}
        strength = [('evolution', {'k': 2, 'epsilon': 2.0})]
        smoother = ('gauss_seidel_nr', {'sweep': 'symmetric', 'iterations': 1})
        # Construct solver with nonsymmetric parameters
        sa = smoothed_aggregation_solver(A, B=B, smooth=smooth,
                                         strength=strength,
                                         presmoother=smoother,
                                         postsmoother=smoother,
                                         **SA_build_args)
        residuals = []
        # stand-alone solve
        x = sa.solve(b, x0=x0, residuals=residuals, **SA_solve_args)
        residuals = np.array(residuals)
        avg_convergence_ratio =\
            (residuals[-1] / residuals[0]) ** (1.0 / len(residuals))
        assert avg_convergence_ratio < 0.85
        # accelerated solve
        residuals = []
        x = sa.solve(b, x0=x0, residuals=residuals, accel='gmres',
                     **SA_solve_args)
        del x
        residuals = np.array(residuals)
        avg_convergence_ratio =\
            (residuals[-1] / residuals[0]) ** (1.0 / len(residuals))
        assert avg_convergence_ratio < 0.7

        # test that nonsymmetric parameters give the same result as symmetric
        # parameters for the complex-symmetric matrix A
        strength = 'symmetric'
        SA_build_args['symmetry'] = 'nonsymmetric'
        sa_nonsymm = smoothed_aggregation_solver(A, B=np.ones((A.shape[0], 1)),
                                                 smooth=smooth,
                                                 strength=strength,
                                                 presmoother=smoother,
                                                 postsmoother=smoother,
                                                 improve_candidates=None,
                                                 **SA_build_args)
        SA_build_args['symmetry'] = 'symmetric'
        sa_symm = smoothed_aggregation_solver(A, B=np.ones((A.shape[0], 1)),
                                              smooth=smooth,
                                              strength=strength,
                                              presmoother=smoother,
                                              postsmoother=smoother,
                                              improve_candidates=None,
                                              **SA_build_args)
        for (symm_lvl, nonsymm_lvl) in zip(sa_nonsymm.levels, sa_symm.levels, strict=False):
            assert_array_almost_equal(symm_lvl.A.toarray(),
                                      nonsymm_lvl.A.toarray())

    def test_precision(self):
        """Check single precision.

        Test that x_32 == x_64 up to single precision tolerance
        """
        np.random.seed(3158637515)  # make tests repeatable
        A = poisson((10, 10), dtype=np.float64, format='csr')
        b = np.random.rand(A.shape[0]).astype(A.dtype)
        ml = smoothed_aggregation_solver(A)
        x = np.random.rand(A.shape[0]).astype(A.dtype)
        x32 = ml.solve(b, x0=x, maxiter=1)

        np.random.seed(3158637515)  # make tests repeatable
        A = poisson((10, 10), dtype=np.float32, format='csr')
        b = np.random.rand(A.shape[0]).astype(A.dtype)
        ml = smoothed_aggregation_solver(A)
        x = np.random.rand(A.shape[0]).astype(A.dtype)
        x64 = ml.solve(b, x0=x, maxiter=1)

        assert_array_almost_equal(x32, x64, decimal=5)


class TestTransferBudget(TestCase):
    def test_default_does_not_enable_budget(self):
        A = poisson((12, 12), format='csr')
        ml = smoothed_aggregation_solver(A, max_coarse=10)

        assert not hasattr(ml, 'transfer_budget')
        assert not hasattr(ml, 'transfer_budget_nnz')
        assert len(ml.transfer_level_nnz()) == len(ml.levels) - 1

    def test_budget_and_candidate_representation(self):
        A = jump_diffusion_matrix(24)
        B = np.ones((A.shape[0], 1))
        baseline = smoothed_aggregation_solver(A, B, max_coarse=10, keep=True)
        budget = int(np.floor((2.0 / 3.0) * baseline.transfer_nnz()))
        ml = smoothed_aggregation_solver(
            A, B, max_coarse=10, transfer_budget=budget, keep=True)

        assert len(ml.levels) == len(baseline.levels)
        assert ml.transfer_nnz() <= budget
        assert ml.transfer_nnz() < (2.0 / 3.0) * baseline.transfer_nnz()
        assert ml.transfer_nnz() == ml.transfer_budget_nnz
        assert not ml.transfer_budget_exceeded
        assert sum(ml.transfer_budget_level_nnz) == ml.transfer_nnz()

        for level, coarse_level in zip(ml.levels[:-1], ml.levels[1:], strict=False):
            candidate_error = np.max(np.abs(
                level.P @ coarse_level.B - level.B))
            tentative_error = np.max(np.abs(
                level.T @ coarse_level.B - level.B))
            assert candidate_error <= max(1e-12, 10 * tentative_error)
            assert level.P.nnz >= level.T.nnz

    def test_interface_solution_and_cycle_count(self):
        A = jump_diffusion_matrix(24, jump=10.0)
        B = np.ones((A.shape[0], 1))
        baseline = smoothed_aggregation_solver(A, B, max_coarse=10)
        budget = int(np.floor((2.0 / 3.0) * baseline.transfer_nnz()))
        ml = smoothed_aggregation_solver(
            A, B, max_coarse=10, transfer_budget=budget)

        rng = np.random.default_rng(2)
        exact = rng.normal(size=A.shape[0])
        b = A @ exact

        baseline_residuals = []
        budget_residuals = []
        x_baseline = baseline.solve(
            b, accel='cg', tol=1e-10, maxiter=120,
            residuals=baseline_residuals)
        x_budget = ml.solve(
            b, accel='cg', tol=1e-10, maxiter=150,
            residuals=budget_residuals)

        interface_nodes = np.array([
            24 * y + x for y in (5, 6, 8, 9, 14, 15)
            for x in range(4, 21)])
        assert np.max(np.abs(x_budget[interface_nodes] - exact[interface_nodes])) < 1e-7
        assert np.max(np.abs(x_budget[interface_nodes]
                             - x_baseline[interface_nodes])) < 1e-6
        assert len(budget_residuals) <= int(
            1.25 * len(baseline_residuals)) + 2

    def test_island_numbering_swap(self):
        A = jump_diffusion_matrix(24)
        B = np.ones((A.shape[0], 1))
        baseline = smoothed_aggregation_solver(A, B, max_coarse=10)
        budget = int(np.floor((2.0 / 3.0) * baseline.transfer_nnz()))

        island_one = np.array([
            24 * y + x for y in range(15, 17) for x in range(5, 8)])
        island_two = np.array([
            24 * y + x for y in range(9, 11) for x in range(17, 20)])
        permutation = np.arange(A.shape[0])
        permutation[island_one] = island_two
        permutation[island_two] = island_one
        inverse = np.argsort(permutation)

        ml = smoothed_aggregation_solver(
            A, B, max_coarse=10, transfer_budget=budget)
        permuted_ml = smoothed_aggregation_solver(
            A[permutation, :][:, permutation], B, max_coarse=10,
            transfer_budget=budget)

        rng = np.random.default_rng(4)
        b = A @ rng.normal(size=A.shape[0])
        x = ml.solve(b, tol=1e-10, maxiter=150)
        permuted_x = permuted_ml.solve(
            b[permutation], tol=1e-10, maxiter=150)
        restored_x = permuted_x[inverse]

        assert permuted_ml.transfer_budget_nnz == ml.transfer_budget_nnz
        assert permuted_ml.transfer_budget_exceeded == ml.transfer_budget_exceeded
        assert np.max(np.abs(restored_x - x)) < 1e-9

    def test_infeasible_budget_is_distinguishable(self):
        A = jump_diffusion_matrix(24)
        B = np.ones((A.shape[0], 1))

        with self.assertRaises(TransferBudgetError):
            smoothed_aggregation_solver(
                A, B, max_coarse=10, transfer_budget=1)

        ml = smoothed_aggregation_solver(
            A, B, max_coarse=10,
            transfer_budget={'max_nnz': 100000,
                             'include_restriction': False})
        assert not ml.transfer_budget_exceeded
        assert ml.transfer_budget_nnz == sum(
            level.P.nnz for level in ml.levels[:-1])

        with self.assertRaises(ValueError):
            smoothed_aggregation_solver(
                A, B, max_coarse=10,
                transfer_budget={'max_nnz': 10, 'unknown_option': True})

    def test_nonsymmetric_budget(self):
        data = load_example('recirc_flow')
        A = data['A'].tocsr()
        B = data['B']
        options = {
            'symmetry': 'nonsymmetric',
            'strength': [('evolution', {'k': 2, 'epsilon': 8.0})],
            'smooth': ('energy', {'krylov': 'gmres'}),
            'max_coarse': 25,
        }
        baseline = smoothed_aggregation_solver(A, B, **options)
        budget = int(np.floor(0.9 * baseline.transfer_nnz()))
        ml = smoothed_aggregation_solver(
            A, B, transfer_budget=budget, keep=True, **options)

        rng = np.random.default_rng(0)
        b = A @ rng.normal(size=A.shape[0])
        x_baseline, info_baseline = gmres(
            A, b, M=baseline.aspreconditioner(),
            rtol=1e-8, atol=0, maxiter=60)
        x_budget, info_budget = gmres(
            A, b, M=ml.aspreconditioner(),
            rtol=1e-8, atol=0, maxiter=60)

        assert info_baseline == 0
        assert info_budget == 0
        assert ml.transfer_nnz() <= budget
        assert np.max(np.abs(x_budget - x_baseline)) < 1e-6
        for level, coarse_level in zip(
                ml.levels[:-1], ml.levels[1:], strict=False):
            assert np.max(np.abs(level.P @ coarse_level.B - level.B)) < 1e-13
            left_error = level.R.T.conjugate() @ coarse_level.BH - level.BH
            assert np.max(np.abs(left_error)) < 1e-13

    def test_budget_controls_finer_grid(self):
        coarse_A = jump_diffusion_matrix(24)
        fine_A = jump_diffusion_matrix(30)
        coarse_B = np.ones((coarse_A.shape[0], 1))
        fine_B = np.ones((fine_A.shape[0], 1))

        coarse_base = smoothed_aggregation_solver(
            coarse_A, coarse_B, max_coarse=10)
        fine_base = smoothed_aggregation_solver(
            fine_A, fine_B, max_coarse=10)
        coarse_budget = int(np.floor(
            (2.0 / 3.0) * coarse_base.transfer_nnz()))
        fine_budget = int(np.floor(
            (2.0 / 3.0) * fine_base.transfer_nnz()))

        coarse_ml = smoothed_aggregation_solver(
            coarse_A, coarse_B, max_coarse=10,
            transfer_budget=coarse_budget)
        fine_ml = smoothed_aggregation_solver(
            fine_A, fine_B, max_coarse=10,
            transfer_budget=fine_budget)

        assert fine_ml.transfer_nnz() < fine_budget
        assert fine_ml.transfer_nnz() < (2.0 / 3.0) * fine_base.transfer_nnz()
        assert len(fine_ml.transfer_level_nnz()) == len(fine_ml.levels) - 1
        assert all(nnz > 0 for nnz in fine_ml.transfer_level_nnz())
        assert fine_base.transfer_nnz() > coarse_base.transfer_nnz()

    def test_single_precision_budget(self):
        A = poisson((12, 12), dtype=np.float32, format='csr')
        B = np.ones((A.shape[0], 1), dtype=np.float32)
        baseline = smoothed_aggregation_solver(A, B, max_coarse=10)
        budget = int(np.floor(0.7 * baseline.transfer_nnz()))
        ml = smoothed_aggregation_solver(
            A, B, max_coarse=10, transfer_budget=budget, keep=True)

        assert ml.transfer_nnz() <= budget
        for level, coarse_level in zip(
                ml.levels[:-1], ml.levels[1:], strict=False):
            candidate_error = np.max(np.abs(
                level.P @ coarse_level.B - level.B))
            assert candidate_error < 1e-5

    def test_bsr_budget_preserves_block_candidates(self):
        A, B = linear_elasticity((12, 12), format='bsr')
        baseline = smoothed_aggregation_solver(A, B, max_coarse=10)
        budget = int(np.floor(0.7 * baseline.transfer_nnz()))
        ml = smoothed_aggregation_solver(
            A, B, max_coarse=10, transfer_budget=budget, keep=True)

        assert ml.transfer_nnz() <= budget
        for level, coarse_level in zip(
                ml.levels[:-1], ml.levels[1:], strict=False):
            assert level.P.blocksize == level.T.blocksize
            candidate_error = np.max(np.abs(
                level.P @ coarse_level.B - level.B))
            assert candidate_error < 1e-12
