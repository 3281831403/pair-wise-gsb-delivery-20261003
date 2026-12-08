// Standalone AddressSanitizer harness for the multivector kernels.
//
// This deliberately avoids Python so the sanitizer owns every allocation.
// It drives short columns and ragged (non-contiguous, tail-truncated) active
// sets to exercise every index path and buffer bound.

#include <cmath>
#include <cstdio>
#include <vector>

#include "../multivector.h"

namespace {

template<class T>
void make_spd(std::int64_t n, std::vector<T>& values, unsigned seed) {
    // diagonally dominant symmetric matrix so Gauss-Seidel is well posed
    values.assign(static_cast<std::size_t>(n) * n, T(0));
    for (std::int64_t i = 0; i < n; ++i) {
        for (std::int64_t j = 0; j < n; ++j) {
            const T pseudo = std::sin(T(seed + 1) * T(i + 3) * T(j + 5));
            values[static_cast<std::size_t>(i) * n + j] = pseudo;
        }
        values[i * n + i] += T(4) * T(n);
    }
}

template<class T>
void dense_to_csr(std::int64_t n, const std::vector<T>& dense,
                  std::vector<std::int32_t>& Ap,
                  std::vector<std::int32_t>& Aj,
                  std::vector<T>& Ax) {
    Ap.clear();
    Aj.clear();
    Ax.clear();
    Ap.push_back(0);
    for (std::int64_t i = 0; i < n; ++i) {
        for (std::int64_t j = 0; j < n; ++j) {
            const T value = dense[static_cast<std::size_t>(i) * n + j];
            if (value != T(0)) {
                Aj.push_back(static_cast<std::int32_t>(j));
                Ax.push_back(value);
            }
        }
        Ap.push_back(static_cast<std::int32_t>(Aj.size()));
    }
}

int failures = 0;

void check(bool condition, const char* message) {
    if (!condition) {
        std::printf("FAIL: %s\n", message);
        ++failures;
    }
}

void run_ragged_case(std::int64_t n, std::int64_t k) {
    std::vector<double> dense;
    make_spd(n, dense, 42);
    std::vector<std::int32_t> Ap, Aj;
    std::vector<double> Ax;
    dense_to_csr(n, dense, Ap, Aj, Ax);

    // column-major (n, k) buffers
    std::vector<double> x(static_cast<std::size_t>(n) * k, 0.0);
    std::vector<double> b(static_cast<std::size_t>(n) * k, 1.0);

    // ragged active set: even columns plus the final column when it fits,
    // intentionally leaving inactive gaps and a short batch tail
    std::vector<std::int32_t> active;
    for (std::int64_t col = 0; col < k; col += 2) {
        active.push_back(static_cast<std::int32_t>(col));
    }
    if (k > 0 && (k - 1) % 2 == 1) {
        active.push_back(static_cast<std::int32_t>(k - 1));
    }

    for (int sweep = 0; sweep < 12; ++sweep) {
        block_gauss_seidel<std::int32_t, double>(
            static_cast<std::int32_t>(n),
            Ap.data(), static_cast<int>(Ap.size()),
            Aj.data(), static_cast<int>(Aj.size()),
            Ax.data(), static_cast<int>(Ax.size()),
            x.data(), static_cast<int>(x.size()),
            b.data(), static_cast<int>(b.size()),
            active.data(), static_cast<int>(active.size()),
            static_cast<std::int32_t>(k), 0);
        block_gauss_seidel<std::int32_t, double>(
            static_cast<std::int32_t>(n),
            Ap.data(), static_cast<int>(Ap.size()),
            Aj.data(), static_cast<int>(Aj.size()),
            Ax.data(), static_cast<int>(Ax.size()),
            x.data(), static_cast<int>(x.size()),
            b.data(), static_cast<int>(b.size()),
            active.data(), static_cast<int>(active.size()),
            static_cast<std::int32_t>(k), 1);
    }

    // inactive columns must stay exactly zero
    for (std::int64_t col = 0; col < k; ++col) {
        bool is_active = false;
        for (std::int32_t a : active) {
            if (a == col) is_active = true;
        }
        if (!is_active) {
            for (std::int64_t row = 0; row < n; ++row) {
                check(x[mv_index(row, col, n)] == 0.0,
                      "inactive column was modified");
            }
        }
    }

    // residual norms only for the active columns
    std::vector<double> norms(static_cast<std::size_t>(k), 0.0);
    block_residual_norms<std::int32_t, double>(
        static_cast<std::int32_t>(n),
        Ap.data(), static_cast<int>(Ap.size()),
        Aj.data(), static_cast<int>(Aj.size()),
        Ax.data(), static_cast<int>(Ax.size()),
        x.data(), static_cast<int>(x.size()),
        b.data(), static_cast<int>(b.size()),
        active.data(), static_cast<int>(active.size()),
        static_cast<std::int32_t>(k),
        norms.data(), static_cast<int>(norms.size()));

    for (std::int32_t col : active) {
        check(std::isfinite(norms[col]), "active norm is finite");
        check(norms[col] >= 0.0, "active norm is non-negative");
    }

    // dense column norms over the full buffer
    std::vector<double> col_norms(static_cast<std::size_t>(k), 0.0);
    column_norms_2d<std::int32_t, double>(
        b.data(), static_cast<int>(b.size()),
        static_cast<std::int32_t>(n),
        static_cast<std::int32_t>(k),
        col_norms.data(), static_cast<int>(col_norms.size()));
    for (std::int64_t col = 0; col < k; ++col) {
        const double expected = std::sqrt(static_cast<double>(n));
        check(std::abs(col_norms[col] - expected) < 1.0e-12,
              "column norm matches all-ones vector");
    }
}

}  // namespace

int main() {
    // deliberately tiny and odd dimensions: short columns, single active
    // slot, and a ragged tail
    run_ragged_case(1, 1);
    run_ragged_case(2, 1);
    run_ragged_case(3, 2);
    run_ragged_case(5, 3);
    run_ragged_case(7, 4);
    run_ragged_case(11, 7);

    if (failures == 0) {
        std::printf("ALL ASAN HARNESS CHECKS PASSED\n");
        return 0;
    }
    std::printf("%d CHECK(S) FAILED\n", failures);
    return 1;
}
