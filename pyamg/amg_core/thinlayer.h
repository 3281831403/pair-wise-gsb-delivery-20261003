#ifndef PYAMG_THINLAYER_H
#define PYAMG_THINLAYER_H

#include <cmath>
#include <cstddef>
#include <stdexcept>
#include <algorithm>
#include <vector>

namespace pyamg_thinlayer {

// Symmetric 2x2 tensor in row-major storage.
struct Tensor22 {
  double a00, a01, a11;
};

// One accumulated entry of the global sparse operator (COO before CSR).
struct Entry {
  int row;
  int col;
  double value;
};

// Exact P1 diffusion matrix for a single physical triangle.  The nine
// contributions are appended directly so no dense element copy is ever made.
inline void triangle_stiffness(const double coords[3][2],
                                const Tensor22 &k,
                                const int nodes[3],
                                std::vector<Entry> &entries) {
  const double area2 =
      (coords[1][0] - coords[0][0]) * (coords[2][1] - coords[0][1]) -
      (coords[1][1] - coords[0][1]) * (coords[2][0] - coords[0][0]);
  if (area2 == 0.0) {
    return;  // degenerate sub-triangle: contributes nothing
  }
  double grad[3][2];
  grad[0][0] = (coords[1][1] - coords[2][1]) / area2;
  grad[0][1] = (coords[2][0] - coords[1][0]) / area2;
  grad[1][0] = (coords[2][1] - coords[0][1]) / area2;
  grad[1][1] = (coords[0][0] - coords[2][0]) / area2;
  grad[2][0] = (coords[0][1] - coords[1][1]) / area2;
  grad[2][1] = (coords[1][0] - coords[0][0]) / area2;
  const double area = 0.5 * std::fabs(area2);

  double kg[3][2];
  for (int i = 0; i < 3; ++i) {
    kg[i][0] = k.a00 * grad[i][0] + k.a01 * grad[i][1];
    kg[i][1] = k.a01 * grad[i][0] + k.a11 * grad[i][1];
  }
  for (int i = 0; i < 3; ++i) {
    for (int j = 0; j < 3; ++j) {
      const double value =
          area * (grad[i][0] * kg[j][0] + grad[i][1] * kg[j][1]);
      entries.push_back(Entry{nodes[i], nodes[j], value});
    }
  }
}

// CSR matrix built from COO entries with a counting-sort structure so peak
// memory stays linear in the number of sub-triangles.
struct CSRMatrix {
  int n = 0;
  std::vector<int> indptr;
  std::vector<int> indices;
  std::vector<double> data;
};

inline CSRMatrix build_csr(int n, std::vector<Entry> entries) {
  CSRMatrix mat;
  mat.n = n;
  mat.indptr.assign(static_cast<std::size_t>(n) + 1, 0);
  for (const Entry &e : entries) {
    if (e.row < 0 || e.row >= n || e.col < 0 || e.col >= n) {
      throw std::runtime_error("sparse entry index out of range");
    }
    ++mat.indptr[static_cast<std::size_t>(e.row) + 1];
  }
  for (int i = 0; i < n; ++i) {
    mat.indptr[static_cast<std::size_t>(i) + 1] +=
        mat.indptr[static_cast<std::size_t>(i)];
  }
  const std::size_t nnz = entries.size();
  mat.indices.resize(nnz);
  mat.data.resize(nnz);
  std::vector<int> cursor(mat.indptr.begin(), mat.indptr.end() - 1);
  for (const Entry &e : entries) {
    const std::size_t pos =
        static_cast<std::size_t>(cursor[static_cast<std::size_t>(e.row)]++);
    mat.indices[pos] = e.col;
    mat.data[pos] = e.value;
  }
  // Sort each row by column so sparse preconditioners can assume ordering.
  for (int i = 0; i < n; ++i) {
    const int lo = mat.indptr[static_cast<std::size_t>(i)];
    const int hi = mat.indptr[static_cast<std::size_t>(i) + 1];
    for (int q1 = lo; q1 < hi; ++q1) {
      for (int q2 = q1 + 1; q2 < hi; ++q2) {
        if (mat.indices[static_cast<std::size_t>(q2)]
            < mat.indices[static_cast<std::size_t>(q1)]) {
          std::swap(mat.indices[static_cast<std::size_t>(q1)],
                    mat.indices[static_cast<std::size_t>(q2)]);
          std::swap(mat.data[static_cast<std::size_t>(q1)],
                    mat.data[static_cast<std::size_t>(q2)]);
        }
      }
    }
  }
  return mat;
}

// Sparse matrix-vector product y = A x.
inline void csr_matvec(const CSRMatrix &a, const double *x, double *y) {
  for (int i = 0; i < a.n; ++i) {
    double sum = 0.0;
    for (int p = a.indptr[i]; p < a.indptr[i + 1]; ++p) {
      sum += a.data[static_cast<std::size_t>(p)] *
             x[a.indices[static_cast<std::size_t>(p)]];
    }
    y[i] = sum;
  }
}

struct PCGResult {
  std::vector<double> x;
  int iterations;
  double residual;
};

// Zero-fill incomplete Cholesky factor L (lower triangular) of a sparse SPD
// matrix, stored in the same CSR sparsity.  Used as an SPD preconditioner that
// remains effective when the conductivity contrast is very large.
struct ICFactor {
  std::vector<int> indptr;
  std::vector<int> indices;
  std::vector<double> l;       // lower-triangular non-zero values
  // CSC representation of the same lower factor L, which is the CSR form of
  // L^T and lets the back-substitution run in linear time.
  std::vector<int> lt_indptr;
  std::vector<int> lt_indices;
  std::vector<double> lt_data;
};

inline ICFactor ic0(const CSRMatrix &a) {
  ICFactor factor;
  factor.indptr = a.indptr;
  factor.indices = a.indices;
  factor.l.assign(a.data.size(), 0.0);
  const int n = a.n;

  // P1 diffusion rows have bounded degree, so a linear column lookup keeps
  // the zero-fill IC0 implementation simple and still linear in the nnz.
  auto value_ref = [&](int row, int col) -> double * {
    for (int p = a.indptr[row]; p < a.indptr[row + 1]; ++p) {
      if (a.indices[static_cast<std::size_t>(p)] == col) {
        return &factor.l[static_cast<std::size_t>(p)];
      }
    }
    return nullptr;
  };

  for (int i = 0; i < n; ++i) {
    double *aii_out = value_ref(i, i);
    if (aii_out == nullptr) {
      continue;  // row without a diagonal cannot be factored
    }
    // Read the source diagonal from A (the factor storage starts at zero).
    double a_diag = 0.0;
    for (int p = a.indptr[i]; p < a.indptr[i + 1]; ++p) {
      if (a.indices[static_cast<std::size_t>(p)] == i) {
        a_diag = a.data[static_cast<std::size_t>(p)];
        break;
      }
    }
    double diag_sq = a_diag;
    // Accumulate the diagonal contribution from already-computed L entries.
    for (int p = a.indptr[i]; p < a.indptr[i + 1]; ++p) {
      const int j = a.indices[static_cast<std::size_t>(p)];
      if (j >= i) {
        break;  // rows are column-sorted
      }
      double *lij = value_ref(i, j);
      if (lij == nullptr) {
        continue;  // zero-fill: positions absent from the sparsity are skipped
      }
      double sum = a.data[static_cast<std::size_t>(p)];
      for (int q = a.indptr[i]; q < p; ++q) {
        const int k = a.indices[static_cast<std::size_t>(q)];
        const double *lik = value_ref(i, k);
        const double *ljk = value_ref(j, k);
        if (lik != nullptr && ljk != nullptr) {
          sum -= (*lik) * (*ljk);
        }
      }
      const double *ljj = value_ref(j, j);
      const double ljj_val = (ljj != nullptr) ? *ljj : 1.0;
      *lij = sum / ljj_val;
      diag_sq -= (*lij) * (*lij);
    }
    // Stabilized pivot: high-contrast cut matrices can drive the plain IC0
    // pivot close to zero.  Floor it relative to the source diagonal so the
    // factor stays SPD while remaining a strong preconditioner.
    const double floor_pivot = std::max(1e-12, 1e-10 * std::fabs(a_diag));
    *aii_out = std::sqrt(std::max(diag_sq, floor_pivot));
  }
  // Build L^T in CSR (equivalently L in CSC) by transposing the lower factor.
  factor.lt_indptr.assign(static_cast<std::size_t>(n) + 1, 0);
  for (std::size_t p = 0; p < factor.indices.size(); ++p) {
    ++factor.lt_indptr[static_cast<std::size_t>(factor.indices[p]) + 1];
  }
  for (int i = 0; i < n; ++i) {
    factor.lt_indptr[static_cast<std::size_t>(i + 1)] +=
        factor.lt_indptr[static_cast<std::size_t>(i)];
  }
  const std::size_t nnz = factor.indices.size();
  factor.lt_indices.resize(nnz);
  factor.lt_data.resize(nnz);
  std::vector<int> lt_cursor(factor.lt_indptr.begin(),
                             factor.lt_indptr.end() - 1);
  int owning_row = 0;
  for (std::size_t p = 0; p < factor.indices.size(); ++p) {
    while (factor.indptr[static_cast<std::size_t>(owning_row) + 1]
           <= static_cast<int>(p)) {
      ++owning_row;
    }
    const int row = factor.indices[p];
    const std::size_t pos =
        static_cast<std::size_t>(lt_cursor[static_cast<std::size_t>(row)]++);
    factor.lt_indices[pos] = owning_row;
    factor.lt_data[pos] = factor.l[p];
  }
  return factor;
}

// Solve L L^T z = r for the IC0 preconditioner (forward + back substitution).
inline std::vector<double> ic_solve(const ICFactor &ic,
                                    const std::vector<double> &rhs) {
  const int n = static_cast<int>(ic.indptr.size()) - 1;
  std::vector<double> y(static_cast<std::size_t>(n), 0.0);
  // Forward: L y = rhs
  for (int i = 0; i < n; ++i) {
    double sum = rhs[static_cast<std::size_t>(i)];
    double diag = 1.0;
    for (int p = ic.indptr[i]; p < ic.indptr[i + 1]; ++p) {
      const int j = ic.indices[static_cast<std::size_t>(p)];
      const double lv = ic.l[static_cast<std::size_t>(p)];
      if (j < i) {
        sum -= lv * y[static_cast<std::size_t>(j)];
      } else if (j == i) {
        diag = lv;
      }
    }
    y[static_cast<std::size_t>(i)] = sum / diag;
  }
  // Backward: L^T z = y
  std::vector<double> z(static_cast<std::size_t>(n), 0.0);
  for (int ii = n - 1; ii >= 0; --ii) {
    double sum = y[static_cast<std::size_t>(ii)];
    double diag = 1.0;
    for (int p = ic.lt_indptr[ii]; p < ic.lt_indptr[ii + 1]; ++p) {
      const int col = ic.lt_indices[static_cast<std::size_t>(p)];
      const double lv = ic.lt_data[static_cast<std::size_t>(p)];
      if (col > ii) {
        sum -= lv * z[static_cast<std::size_t>(col)];
      } else if (col == ii) {
        diag = lv;
      }
    }
    z[static_cast<std::size_t>(ii)] = sum / diag;
  }
  return z;
}

// Jacobi (diagonal) preconditioned conjugate gradient.  Every workspace
// vector is an RAII std::vector released when the result goes out of scope.
inline PCGResult pcg_solve(const CSRMatrix &a, const std::vector<double> &b,
                           double tol, int maxiter) {
  const int n = a.n;
  if (static_cast<int>(b.size()) != n) {
    throw std::runtime_error("right-hand side size mismatch");
  }
  PCGResult result;
  result.x.assign(static_cast<std::size_t>(n), 0.0);
  std::vector<double> r(n), z(n), p(n), ap(n);
  const ICFactor precond = ic0(a);

  csr_matvec(a, result.x.data(), r.data());
  double bnorm2 = 0.0;
  for (int i = 0; i < n; ++i) {
    r[i] = b[i] - r[i];
    bnorm2 += b[i] * b[i];
  }
  if (bnorm2 == 0.0) {
    bnorm2 = 1.0;
  }
  z = ic_solve(precond, r);
  p = z;
  double rz = 0.0;
  for (int i = 0; i < n; ++i) {
    rz += r[i] * z[i];
  }
  const double target = tol * tol * bnorm2;
  int it = 0;
  for (; it < maxiter; ++it) {
    csr_matvec(a, p.data(), ap.data());
    double pap = 0.0;
    for (int i = 0; i < n; ++i) {
      pap += p[i] * ap[i];
    }
    if (pap == 0.0) {
      break;
    }
    const double alpha = rz / pap;
    double rnorm2 = 0.0;
    for (int i = 0; i < n; ++i) {
      result.x[i] += alpha * p[i];
      r[i] -= alpha * ap[i];
      rnorm2 += r[i] * r[i];
    }
    if (rnorm2 <= target) {
      ++it;
      break;
    }
    z = ic_solve(precond, r);
    double rz_new = 0.0;
    for (int i = 0; i < n; ++i) {
      rz_new += r[i] * z[i];
    }
    const double beta = rz_new / rz;
    for (int i = 0; i < n; ++i) {
      p[i] = z[i] + beta * p[i];
    }
    rz = rz_new;
  }

  csr_matvec(a, result.x.data(), ap.data());
  double rnorm2 = 0.0;
  for (int i = 0; i < n; ++i) {
    const double ri = b[i] - ap[i];
    rnorm2 += ri * ri;
  }
  result.iterations = it;
  result.residual = std::sqrt(rnorm2 / bnorm2);
  return result;
}

}  // namespace pyamg_thinlayer

#endif  // PYAMG_THINLAYER_H
