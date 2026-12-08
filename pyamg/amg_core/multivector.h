#ifndef MULTIVECTOR_H
#define MULTIVECTOR_H

#include <cmath>
#include <cstdint>

/* Dense layout helper.
 *
 * Every multi-column array in this module is Fortran (column) ordered with
 * shape (n, k), so element (row i, column j) lives at index j*n + i.
 */
template<class I>
inline I mv_index(const I row, const I col, const I n_rows)
{
    return col * n_rows + row;
}

/* One block Gauss-Seidel sweep over several right-hand sides at once.
 *
 * Solves A x = b in place with the classic lexicographic Gauss-Seidel
 * update, but applied simultaneously to every column indexed by ``active``.
 * The sweep is sequential over matrix rows (as required by Gauss-Seidel)
 * and vectorized across right-hand sides, which keeps the batched work in
 * tight native loops instead of re-entering Python for each column.
 *
 * Parameters
 * ----------
 * n_row : int
 *     Number of rows (and columns) of the square CSR matrix A.
 * Ap : array of int
 *     CSR row pointer of length n_row + 1.
 * Aj : array of int
 *     CSR column index array.
 * Ax : array of T
 *     CSR data array.
 * x : array of T, length n_row * n_col
 *     Column ordered (n_row, n_col) block of current iterates.
 * x_size : int
 *     Allocated length of x.
 * b : array of T, length n_row * n_col
 *     Column ordered (n_row, n_col) block of right-hand sides.
 * b_size : int
 *     Allocated length of b.
 * active : array of int
 *     Indices of the columns that participate in the sweep.  Columns not
 *     listed are left untouched, which lets converged columns stop early.
 * active_size : int
 *     Number of active columns.
 * n_col : int
 *     Leading number of columns stored in x and b.
 * sweep : int
 *     0 for a forward sweep, 1 for a backward sweep.
 */
template<class I, class T>
void block_gauss_seidel(
        const I n_row,
        const I Ap[], const int Ap_size,
        const I Aj[], const int Aj_size,
        const T  Ax[], const int Ax_size,
        T        x[], const int x_size,
        const T  b[], const int b_size,
        const I  active[], const int active_size,
        const I n_col,
        const int sweep)
{
    (void)Ap_size; (void)Aj_size; (void)Ax_size;
    (void)x_size; (void)b_size;

    for (I a = 0; a < active_size; ++a) {
        if (active[a] < 0 || active[a] >= n_col) {
            return;
        }
    }

    I row_begin = 0;
    I row_end = n_row;
    I row_step = 1;
    if (sweep == 1) {
        row_begin = n_row - 1;
        row_end = -1;
        row_step = -1;
    }

    for (I row = row_begin; row != row_end; row += row_step) {
        T diag = T(0);
        for (I idx = Ap[row]; idx < Ap[row + 1]; ++idx) {
            if (Aj[idx] == row) {
                diag = Ax[idx];
                break;
            }
        }
        if (diag == T(0)) {
            continue;
        }
        const T inv_diag = T(1) / diag;

        for (I a = 0; a < active_size; ++a) {
            const I col = active[a];
            T sigma = b[mv_index(row, col, n_row)];
            for (I idx = Ap[row]; idx < Ap[row + 1]; ++idx) {
                const I col_idx = Aj[idx];
                if (col_idx != row) {
                    sigma -= Ax[idx] * x[mv_index(col_idx, col, n_row)];
                }
            }
            x[mv_index(row, col, n_row)] = sigma * inv_diag;
        }
    }
}

/* Residual 2-norm of every requested column.
 *
 * Computes norms[j] = ||b[:,j] - A x[:,j]||_2 for each column j listed in
 * ``active`` without materializing the full residual matrix, so the only
 * large scratch space is the scalar accumulator per column.
 *
 * Parameters
 * ----------
 * n_row : int
 *     Number of rows of the square CSR matrix A.
 * Ap, Aj, Ax : CSR representation of A.
 * x : column ordered (n_row, n_col) iterates.
 * b : column ordered (n_row, n_col) right-hand sides.
 * active : columns whose norms are required.
 * active_size : number of active columns.
 * n_col : leading number of columns in x and b.
 * norms : array of length n_col, overwritten for the active columns.
 */
template<class I, class T>
void block_residual_norms(
        const I n_row,
        const I Ap[], const int Ap_size,
        const I Aj[], const int Aj_size,
        const T  Ax[], const int Ax_size,
        const T  x[], const int x_size,
        const T  b[], const int b_size,
        const I  active[], const int active_size,
        const I n_col,
        T norms[], const int norms_size)
{
    (void)Ap_size; (void)Aj_size; (void)Ax_size;
    (void)x_size; (void)b_size; (void)norms_size;

    for (I a = 0; a < active_size; ++a) {
        const I col = active[a];
        if (col < 0 || col >= n_col) {
            continue;
        }
        T accum = T(0);
        for (I row = 0; row < n_row; ++row) {
            T ax = T(0);
            for (I idx = Ap[row]; idx < Ap[row + 1]; ++idx) {
                ax += Ax[idx] * x[mv_index(Aj[idx], col, n_row)];
            }
            const T residual = b[mv_index(row, col, n_row)] - ax;
            accum += residual * residual;
        }
        norms[col] = std::sqrt(accum);
    }
}

/* Plain 2-norm of every column of a column ordered (n_row, n_col) array.
 *
 * This is the small, general-purpose helper used both for the right-hand
 * side scaling and for callers that already hold a dense residual.
 */
template<class I, class T>
void column_norms_2d(
        const T data[], const int data_size,
        const I n_row,
        const I n_col,
        T norms[], const int norms_size)
{
    (void)data_size; (void)norms_size;
    for (I col = 0; col < n_col; ++col) {
        T accum = T(0);
        const I offset = col * n_row;
        for (I row = 0; row < n_row; ++row) {
            const T value = data[offset + row];
            accum += value * value;
        }
        norms[col] = std::sqrt(accum);
    }
}

#endif
