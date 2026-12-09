"""Tests for the conservative bimaterial plate discretization."""
import numpy as np
from numpy.testing import (TestCase, assert_allclose, assert_array_equal,
                           assert_equal)
from scipy.sparse.linalg import spsolve

from pyamg.nonlinear import (
    AT_LIMIT,
    CONVERGED,
    NOT_CONVERGED,
    BimaterialPlate1D,
    ConstrainedNonlinearSolver,
    solve_bimaterial,
)


def reference_solve(problem):
    """Independent same-grid Newton solve using a direct sparse factor."""
    u = np.linspace(*problem.dirichlet, problem.n + 1)
    for _ in range(50):
        du = spsolve(problem.jacobian(u), -problem.residual(u))
        u += du
        if np.linalg.norm(problem.residual(u), np.inf) < 1e-13:
            break
    return u


class TestDiscretization(TestCase):
    def test_interface_snapped_to_node(self):
        problem = BimaterialPlate1D(n=64, x_interface=0.4)
        # 0.4 * 64 = 25.6, so the node is snapped to index 26
        assert_equal(problem.interface, 26)
        assert_allclose(problem.x_interface, 26 / 64)

    def test_jacobian_matches_residual_fd(self):
        problem = BimaterialPlate1D(n=48, reaction_alpha=(1.5, 9.0))
        u = problem.initial_state()
        jac = problem.jacobian(u).toarray()
        delta = 1e-7
        for j in range(1, problem.n):
            perturbed = u.copy()
            perturbed[j] += delta
            column = (problem.residual(perturbed) - problem.residual(u)) \
                / delta
            assert_allclose(jac[:, j], column, atol=1e-6)

    def test_local_balance_on_converged_state(self):
        problem = BimaterialPlate1D(n=64, reaction_alpha=(2.0, 40.0),
                                    upper_bound=(4.0, 4.0))
        result = solve_bimaterial(problem, tol=1e-12)
        assert_equal(result['status'], CONVERGED)
        assert_allclose(np.nanmax(np.abs(result['cell_balance'])), 0.0,
                        atol=1e-12)
        assert_allclose(result['interface_balance'], 0.0, atol=1e-12)
        assert_allclose(result['global_balance'], 0.0, atol=1e-10)

    def test_interface_flux_identity(self):
        problem = BimaterialPlate1D(n=64, reaction_alpha=(2.0, 40.0),
                                    upper_bound=(4.0, 4.0))
        u = reference_solve(problem)
        q_left, q_right = problem.interface_flux(u)
        # the flux jump is exactly the interface-node source term
        i = problem.interface
        source = problem.cell_weight[i] * problem.h * problem.net_source(u)[i]
        assert_allclose(q_right - q_left, -source, atol=1e-12)

    def test_zone_heat_partitions_all_nodes(self):
        problem = BimaterialPlate1D(n=64)
        u = problem.initial_state()
        z0, z1 = problem.zone_heat(u)
        total = np.sum(problem.net_source(u) * problem.cell_weight
                       * problem.h)
        assert_allclose(z0 + z1, total, atol=1e-14)
        assert_array_equal(np.unique(problem.material), np.array([0, 1]))

    def test_bounds_validation(self):
        self.assertRaises(ValueError, BimaterialPlate1D, n=2)
        self.assertRaises(ValueError, BimaterialPlate1D, n=32,
                          conductivity=(1.0, -2.0))
        self.assertRaises(ValueError, BimaterialPlate1D, n=32,
                          lower_bound=(2.0, 2.0), upper_bound=(1.0, 1.0))


class TestSolverStatus(TestCase):
    def test_cold_start_double_precision_within_twelve(self):
        problem = BimaterialPlate1D(n=64, reaction_alpha=(2.0, 40.0),
                                    upper_bound=(4.0, 4.0))
        solver = ConstrainedNonlinearSolver(problem, tol=1e-12,
                                            use_multilevel=False)
        result = solver.solve(u0=problem.initial_state('cold'))
        assert_equal(result['status'], CONVERGED)
        self.assertLessEqual(result['accepted'], 12)
        assert_allclose(result['u'], reference_solve(problem), atol=1e-11)
        self.assertTrue(result['within_bounds'])

    def test_upper_bound_binds_returns_at_limit(self):
        problem = BimaterialPlate1D(n=64, reaction_alpha=(5.0, 60.0),
                                    forcing=(8.0, 8.0),
                                    upper_bound=(0.15, 0.15),
                                    dirichlet=(0.0, 0.0))
        result = solve_bimaterial(problem, u0=np.full(65, 0.1),
                                  use_multilevel=False)
        assert_equal(result['status'], AT_LIMIT)
        self.assertGreater(result['active_upper'].sum(), 0)
        self.assertTrue(problem.within_bounds(result['u']))

    def test_lower_bound_binds_returns_at_limit(self):
        problem = BimaterialPlate1D(n=64, reaction_alpha=(5.0, 60.0),
                                    forcing=(-8.0, -8.0),
                                    lower_bound=(0.0, 0.0),
                                    upper_bound=(5.0, 5.0),
                                    dirichlet=(0.2, 0.2))
        result = solve_bimaterial(problem, u0=np.full(65, 0.1),
                                  use_multilevel=False)
        assert_equal(result['status'], AT_LIMIT)
        self.assertGreater(result['active_lower'].sum(), 0)

    def test_iteration_budget_returns_not_converged(self):
        problem = BimaterialPlate1D(n=64, reaction_alpha=(2.0, 40.0),
                                    upper_bound=(4.0, 4.0))
        result = solve_bimaterial(problem,
                                  u0=problem.initial_state('cold'),
                                  tol=1e-13, max_iter=1,
                                  use_multilevel=False)
        assert_equal(result['status'], NOT_CONVERGED)
        self.assertTrue(problem.within_bounds(result['u']))

    def test_linear_plate_uses_single_level(self):
        problem = BimaterialPlate1D(n=64, reaction_alpha=(0.0, 0.0),
                                    upper_bound=(100.0, 100.0))
        result = solve_bimaterial(problem, tol=1e-12)
        assert_equal(result['n_levels'], 1)
        assert_equal(result['status'], CONVERGED)
        assert_allclose(result['u'], reference_solve(problem), atol=1e-11)

    def test_refinement_keeps_local_balance(self):
        for n in (32, 64, 128):
            problem = BimaterialPlate1D(n=n, reaction_alpha=(2.0, 40.0),
                                        upper_bound=(4.0, 4.0))
            result = solve_bimaterial(problem, tol=1e-12,
                                      use_multilevel=False)
            assert_equal(result['status'], CONVERGED)
            assert_allclose(np.nanmax(np.abs(result['cell_balance'])),
                            0.0, atol=1e-12)
            assert_allclose(result['u'], reference_solve(problem),
                            atol=1e-11)

    def test_failed_run_does_not_pollute_next_problem(self):
        first = BimaterialPlate1D(n=64, reaction_alpha=(2.0, 40.0),
                                  upper_bound=(4.0, 4.0))
        good = solve_bimaterial(first, tol=1e-12, use_multilevel=False)
        good_field = good['u'].copy()
        failed = solve_bimaterial(first,
                                  u0=first.initial_state('cold'),
                                  tol=1e-13, max_iter=1,
                                  use_multilevel=False)
        assert_equal(failed['status'], NOT_CONVERGED)
        assert_array_equal(good['u'], good_field)

        second = BimaterialPlate1D(n=64, reaction_alpha=(1.0, 5.0),
                                   upper_bound=(5.0, 5.0))
        other = solve_bimaterial(second, tol=1e-12, use_multilevel=False)
        assert_equal(other['status'], CONVERGED)
        assert_allclose(other['u'], reference_solve(second), atol=1e-11)

    def test_multilevel_hierarchy_keeps_interface(self):
        problem = BimaterialPlate1D(n=128, x_interface=0.5)
        solver = ConstrainedNonlinearSolver(problem)
        # interface at node 64 divides cleanly through several doublings
        self.assertGreaterEqual(len(solver.levels), 2)
        for level in solver.levels:
            self.assertEqual(level.interface * level.problem.h,
                             level.problem.x_interface)
        result = solver.solve()
        assert_equal(result['status'], CONVERGED)
        assert_allclose(result['u'], reference_solve(problem), atol=1e-10)

    def test_misaligned_interface_collapses_to_one_level(self):
        problem = BimaterialPlate1D(n=128, x_interface=0.4)
        # interface index 51 is odd, so no aligned coarse level exists
        solver = ConstrainedNonlinearSolver(problem)
        assert_equal(len(solver.levels), 1)
        result = solver.solve()
        assert_equal(result['status'], CONVERGED)
