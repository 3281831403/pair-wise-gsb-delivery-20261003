// Independent C++ reference for the adaptive diffusion sampling case.
//
// This is deliberately self-contained (no MFEM dependency): it implements the
// same discrete problem as the Python driver in mfem/common/amr_diffusion.py
// so the two implementations can be compared on identical meshes.
//
//   * 2-D bilinear H1 quadrilateral elements on a uniform N x N grid;
//   * piecewise constant concentrated source on a circular support, sampled
//     with the same 2x2 Gauss rule (order 2) as order-1 MFEM assembly;
//   * homogeneous Dirichlet boundary conditions;
//   * one integration point per element is printed as the "load integral",
//     i.e. sum_i b_i (partition-of-unity mass lumping of the source), which
//     equals the Python value sum(LinearForm.GetDataArray()).
//
// Refinement is uniform red-green quad splitting (one element -> four), so
// round k lives on an 8*2^k grid that the Python side reproduces by running
// the same rounds without selective marking (uniform refinement mode).
//
// Build:  g++ -std=c++17 -O2 amr_diffusion_reference.cpp -o amr_ref
// Run:    ./amr_ref [rounds]

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <iomanip>
#include <iostream>
#include <numeric>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

constexpr double PI = 3.14159265358979323846;

struct Options {
    int rounds = 3;
    int base_grid = 8;
    double radius = 0.05;
    double amplitude = 1000.0;
    double center_x = 0.5;
    double center_y = 0.5;
};

struct Mesh2D {
    int n = 0;
    double h = 0.0;
    std::vector<std::array<double, 2>> vertices;

    void build(int divisions) {
        n = divisions;
        h = 1.0 / n;
        vertices.clear();
        vertices.reserve((n + 1) * (n + 1));
        for (int j = 0; j <= n; ++j) {
            for (int i = 0; i <= n; ++i) {
                vertices.push_back({i * h, j * h});
            }
        }
    }

    int node(int i, int j) const { return j * (n + 1) + i; }

    // Corner vertex ids of element (i, j), CCW starting at the lower-left.
    std::array<int, 4> element(int i, int j) const {
        return {node(i, j), node(i + 1, j), node(i + 1, j + 1), node(i, j + 1)};
    }

    bool is_boundary(int id) const {
        const auto &v = vertices[id];
        return v[0] == 0.0 || v[0] == 1.0 || v[1] == 0.0 || v[1] == 1.0;
    }
};

// 2x2 Gauss-Legendre rule on the reference square [-1, 1]^2.
// MFEM's DomainLFIntegrator for an order-1 H1 space selects the integration
// rule of order 2*space_order = 2, i.e. this 2x2 rule (four points at
// xi = +/-1/sqrt(3), each with unit reference weight).  Using the same rule
// is essential for the concentrated source, whose circular support only
// covers some quadrature points.
const std::array<double, 2> GAUSS_XI = {-1.0 / std::sqrt(3.0),
                                        1.0 / std::sqrt(3.0)};
const std::array<double, 2> GAUSS_W_REF = {1.0, 1.0};

inline double source_value(double x, double y, const Options &opt) {
    const double dx = x - opt.center_x;
    const double dy = y - opt.center_y;
    return (dx * dx + dy * dy <= opt.radius * opt.radius) ? opt.amplitude : 0.0;
}

// Bilinear shape functions and derivatives on [-1, 1]^2.
inline double shape(int k, double xi, double eta) {
    const double sx[4] = {-1.0, 1.0, 1.0, -1.0};
    const double sy[4] = {-1.0, -1.0, 1.0, 1.0};
    return 0.25 * (1.0 + sx[k] * xi) * (1.0 + sy[k] * eta);
}

inline double dshape_dx(int k,
                        const std::array<std::array<double, 2>, 4> &corners,
                        double xi, double eta) {
    // dN/dxi for node k of an axis-aligned rectangle; the cross Jacobian
    // entries vanish so dx/dxi = hx/2.
    const double sx[4] = {-1.0, 1.0, 1.0, -1.0};
    const double sy[4] = {-1.0, -1.0, 1.0, 1.0};
    const double dndxi = 0.25 * sx[k] * (1.0 + sy[k] * eta);
    const double hx = corners[1][0] - corners[0][0];
    (void)xi;
    return dndxi * (2.0 / hx);
}

inline double dshape_dy(int k,
                        const std::array<std::array<double, 2>, 4> &corners,
                        double xi, double eta) {
    const double sx[4] = {-1.0, 1.0, 1.0, -1.0};
    const double sy[4] = {-1.0, -1.0, 1.0, 1.0};
    const double dndeta = 0.25 * sy[k] * (1.0 + sx[k] * xi);
    const double hy = corners[2][1] - corners[1][1];
    (void)eta;
    return dndeta * (2.0 / hy);
}

struct DenseMatrix {
    int n = 0;
    std::vector<double> a;
    explicit DenseMatrix(int size) : n(size), a(size * size, 0.0) {}
    double &at(int i, int j) { return a[i * n + j]; }
    double at(int i, int j) const { return a[i * n + j]; }
};

// Gaussian elimination with partial pivoting; the Poisson system is SPD but
// elimination keeps the reference dependency-free.
std::vector<double> solve_spd(DenseMatrix matrix, std::vector<double> rhs) {
    const int n = matrix.n;
    for (int col = 0; col < n; ++col) {
        int pivot = col;
        for (int row = col + 1; row < n; ++row) {
            if (std::abs(matrix.at(row, col)) > std::abs(matrix.at(pivot, col))) {
                pivot = row;
            }
        }
        if (std::abs(matrix.at(pivot, col)) < 1e-14) {
            throw std::runtime_error("singular Poisson system");
        }
        if (pivot != col) {
            for (int k = 0; k < n; ++k) {
                std::swap(matrix.at(col, k), matrix.at(pivot, k));
            }
            std::swap(rhs[col], rhs[pivot]);
        }
        for (int row = col + 1; row < n; ++row) {
            const double factor = matrix.at(row, col) / matrix.at(col, col);
            for (int k = col; k < n; ++k) {
                matrix.at(row, k) -= factor * matrix.at(col, k);
            }
            rhs[row] -= factor * rhs[col];
        }
    }
    std::vector<double> x(n, 0.0);
    for (int row = n - 1; row >= 0; --row) {
        double sum = rhs[row];
        for (int k = row + 1; k < n; ++k) {
            sum -= matrix.at(row, k) * x[k];
        }
        x[row] = sum / matrix.at(row, row);
    }
    return x;
}

struct RoundResult {
    int divisions = 0;
    int num_elements = 0;
    int num_nodes = 0;
    int num_free_dofs = 0;
    double load_integral = 0.0;
    double max_solution = 0.0;
};

RoundResult solve_round(const Options &opt, int divisions) {
    Mesh2D mesh;
    mesh.build(divisions);
    const int num_nodes = static_cast<int>(mesh.vertices.size());

    DenseMatrix stiffness(num_nodes);
    std::vector<double> rhs(num_nodes, 0.0);

    for (int j = 0; j < divisions; ++j) {
        for (int i = 0; i < divisions; ++i) {
            const auto ids = mesh.element(i, j);
            std::array<std::array<double, 2>, 4> corners{};
            for (int k = 0; k < 4; ++k) {
                corners[k] = mesh.vertices[ids[k]];
            }
            const double hx = corners[1][0] - corners[0][0];
            const double hy = corners[3][1] - corners[1][1];
            // Physical quadrature weight: reference weight * detJ, where the
            // rectangle Jacobian is hx*hy/4.
            const double det_j = 0.25 * hx * hy;

            for (int qj = 0; qj < 2; ++qj) {
                for (int qi = 0; qi < 2; ++qi) {
                    const double xi = GAUSS_XI[qi];
                    const double eta = GAUSS_XI[qj];
                    const double weight =
                        GAUSS_W_REF[qi] * GAUSS_W_REF[qj] * det_j;
                    double px = 0.0;
                    double py = 0.0;
                    for (int k = 0; k < 4; ++k) {
                        px += shape(k, xi, eta) * corners[k][0];
                        py += shape(k, xi, eta) * corners[k][1];
                    }
                    const double f = source_value(px, py, opt);
                    for (int a = 0; a < 4; ++a) {
                        rhs[ids[a]] +=
                            weight * f * shape(a, xi, eta);
                        for (int b = 0; b < 4; ++b) {
                            const double gx =
                                dshape_dx(a, corners, xi, eta) *
                                dshape_dx(b, corners, xi, eta);
                            const double gy =
                                dshape_dy(a, corners, xi, eta) *
                                dshape_dy(b, corners, xi, eta);
                            stiffness.at(ids[a], ids[b]) +=
                                weight * (gx + gy);
                        }
                    }
                }
            }
        }
    }

    const double load_integral =
        std::accumulate(rhs.begin(), rhs.end(), 0.0);

    // Apply homogeneous Dirichlet BCs by condensing boundary rows/columns.
    std::vector<char> free_dof(num_nodes, 1);
    for (int id = 0; id < num_nodes; ++id) {
        if (mesh.is_boundary(id)) {
            free_dof[id] = 0;
        }
    }
    std::vector<int> free_ids;
    for (int id = 0; id < num_nodes; ++id) {
        if (free_dof[id]) {
            free_ids.push_back(id);
        }
    }
    const int n_free = static_cast<int>(free_ids.size());
    DenseMatrix reduced(n_free);
    std::vector<double> reduced_rhs(n_free, 0.0);
    for (int a = 0; a < n_free; ++a) {
        reduced_rhs[a] = rhs[free_ids[a]];
        for (int b = 0; b < n_free; ++b) {
            reduced.at(a, b) = stiffness.at(free_ids[a], free_ids[b]);
        }
    }
    const std::vector<double> reduced_solution =
        solve_spd(reduced, reduced_rhs);

    std::vector<double> solution(num_nodes, 0.0);
    double max_solution = 0.0;
    for (int a = 0; a < n_free; ++a) {
        solution[free_ids[a]] = reduced_solution[a];
        max_solution = std::max(max_solution, reduced_solution[a]);
    }

    RoundResult result;
    result.divisions = divisions;
    result.num_elements = divisions * divisions;
    result.num_nodes = num_nodes;
    result.num_free_dofs = n_free;
    result.load_integral = load_integral;
    result.max_solution = max_solution;
    return result;
}

}  // namespace

int main(int argc, char **argv) {
    Options opt;
    if (argc > 1) {
        opt.rounds = std::stoi(argv[1]);
        if (opt.rounds < 1) {
            std::cerr << "rounds must be positive\n";
            return 2;
        }
    }
    std::cout << std::setprecision(15);
    std::cout << "# C++ independent reference (uniform quad refinement)\n";
    std::cout << "round divisions elements nodes free_dofs load_integral "
                 "max_solution\n";
    int divisions = opt.base_grid;
    for (int round = 0; round < opt.rounds; ++round) {
        const RoundResult result = solve_round(opt, divisions);
        std::cout << round << " " << divisions << " " << result.num_elements
                  << " " << result.num_nodes << " " << result.num_free_dofs
                  << " " << result.load_integral << " "
                  << result.max_solution << "\n";
        divisions *= 2;
    }
    return 0;
}
