#ifndef RELAXATION_H
#define RELAXATION_H

#include "linalg.h"

/*
 * Gauss-Seidel iteration.
 *
 * Perform one iteration of Gauss-Seidel relaxation on the linear
 * system Ax = b, where A is stored in CSR format and x and b
 * are column vectors.
 *
 * Parameters
 * ----------
 * Ap : array
 *     CSR row pointer.
 * Aj : array
 *     CSR index array.
 * Ax : array
 *     CSR data array.
 * x : array
 *     Approximate solution.
 * b : array
 *     Right hand side.
 * row_start : int
 *     Beginning of the sweep.
 * row_stop : int
 *     End of the sweep (i.e. one past the last unknown).
 * row_step : int
 *     Stride used during the sweep (may be negative).
 *
 * Returns
 * -------
 * None
 *     Array x will be modified inplace.
 *
 * Notes
 * -----
 * The unknowns are swept through according to the slice defined
 * by row_start, row_end, and row_step.  These options are used
 * to implement standard forward and backward sweeps, or sweeping
 * only a subset of the unknowns.  A forward sweep is implemented
 * with ``gauss_seidel(Ap, Aj, Ax, x, b, 0, N, 1)`` where N is the
 * number of rows in matrix A.  Similarly, a backward sweep is
 * implemented with ``gauss_seidel(Ap, Aj, Ax, x, b, N, -1, -1)``.
 *
 */
template<class I, class T, class F>
void gauss_seidel(const I Ap[], const int Ap_size,
                  const I Aj[], const int Aj_size,
                  const T Ax[], const int Ax_size,
                        T  x[], const int  x_size,
                  const T  b[], const int  b_size,
                  const I row_start,
                  const I row_stop,
                  const I row_step)
{
    for(I i = row_start; i != row_stop; i += row_step) {
        I start = Ap[i];
        I end   = Ap[i+1];
        T rsum = 0;
        T diag = 0;

        for(I jj = start; jj < end; jj++){
            I j = Aj[jj];
            if (i == j)
                diag  = Ax[jj];
            else
                rsum += Ax[jj]*x[j];
        }

        if (diag != (F) 0.0){
            x[i] = (b[i] - rsum)/diag;
        }
    }
}

/*
 * SOR iteration.
 *
 * Perform one iteration of SOR relaxation on the linear
 * system Ax = b, where A is stored in CSR format and x and b
 * are column vectors.
 *
 * Parameters
 * ----------
 * Ap : array
 *     CSR row pointer.
 * Aj : array
 *     CSR index array.
 * Ax : array
 *     CSR data array.
 * x : array
 *     Approximate solution.
 * b : array
 *     Right hand side.
 * row_start : int
 *     Beginning of the sweep.
 * row_stop : int
 *     End of the sweep (i.e. one past the last unknown).
 * row_step : int
 *     Stride used during the sweep (may be negative).
 * omega : float
 *     Relaxation parameter for SOR.
 *
 * Returns
 * -------
 * None
 *     Array x will be modified inplace.
 *
 * Notes
 * -----
 * Nearly identical to ``gauss_seidel`` with a relaxation parameter ``omega``.
 *
 */
template<class I, class T, class F>
void sor_gauss_seidel(const I Ap[], const int Ap_size,
                  const I Aj[], const int Aj_size,
                  const T Ax[], const int Ax_size,
                        T  x[], const int  x_size,
                  const T  b[], const int  b_size,
                  const I row_start,
                  const I row_stop,
                  const I row_step,
                  const F omega)
{
    for(I i = row_start; i != row_stop; i += row_step) {
        I start = Ap[i];
        I end   = Ap[i+1];
        T rsum = 0;
        T diag = 0;

        for(I jj = start; jj < end; jj++){
            I j = Aj[jj];
            if (i == j)
                diag  = Ax[jj];
            else
                rsum += Ax[jj]*x[j];
        }

        if (diag != (F) 0.0){
            x[i] = omega*((b[i] - rsum)/diag) + (1-omega)*x[i];
        }
    }
}

/*
 * Gauss-Seidel iteration with BSR arrays.
 *
 * Perform one iteration of Gauss-Seidel relaxation on the linear
 * system Ax = b, where A is stored in Block CSR format and x and b
 * are column vectors.  This method applies point-wise relaxation
 * to the BSR as opposed to \"block relaxation\".
 *
 * Refer to gauss_seidel for additional information regarding
 * row_start, row_stop, and row_step.
 *
 * Parameters
 * ----------
 * Ap : array
 *     BSR row pointer.
 * Aj : array
 *     BSR index array.
 * Ax : array
 *     BSR data array.
 * x : array
 *     Approximate solution.
 * b : array
 *     Right hand side.
 * row_start : int
 *     Beginning of the sweep (block row index).
 * row_stop : int
 *     End of the sweep (i.e. one past the last unknown).
 * row_step : int
 *     Stride used during the sweep (may be negative).
 * blocksize : int
 *     BSR blocksize (blocks must be square).
 *
 * Returns
 * -------
 * None
 *     Array x will be modified inplace.
 *
 */
template<class I, class T, class F>
void bsr_gauss_seidel(const I Ap[], const int Ap_size,
                      const I Aj[], const int Aj_size,
                      const T Ax[], const int Ax_size,
                            T  x[], const int  x_size,
                      const T  b[], const int  b_size,
                      const I row_start,
                      const I row_stop,
                      const I row_step,
                      const I blocksize)
{
    I B2 = blocksize*blocksize;
    T *rsum = new T[blocksize];
    T *Axloc = new T[blocksize];
    //T zero = 0.0;

    // Determine if this is a forward, or backward sweep
    I step, step_start, step_end;
    if (row_step < 0){
        step = -1;
        step_start = blocksize-1;
        step_end = -1;
    }
    else{
        step = 1;
        step_start = 0;
        step_end = blocksize;
    }

    for(I i = row_start; i != row_stop; i += row_step) {
        I start = Ap[i];
        I end   = Ap[i+1];
        I diag_ptr = -1;


        // initialize rsum to b, then later subtract A*x
        for(I k = 0; k < blocksize; k++) {
            rsum[k] = b[i*blocksize+k]; }

        // loop over row i
        for(I jj = start; jj < end; jj++){
            // extract column entry
            I j = Aj[jj];
            // absolute column entry for the start of this block
            I col = j*blocksize;

            if (i == j){    //point to where in Ax the diagonal block starts
                diag_ptr = jj*B2; }
            else {
                // do a dense multiply of this block times x and accumulate in rsum
                gemm<I, T>(&(Ax[jj*B2]),  blocksize, blocksize, 'F',
                     &(x[col]),     blocksize,   1,       'F',
                     &(Axloc[0]),   blocksize,   1,       'F',
                     'T');
                for(I m = 0; m < blocksize; m++) {
                    rsum[m] -= Axloc[m]; }
            }
        }

        // Carry out point-wise GS over the diagonal block,
        // all the other blocks have been factored into rsum.
        if (diag_ptr != -1) {
            for(I k = step_start; k != step_end; k+=step){
                T diag = 1.0;
                for(I kk = step_start; kk != step_end; kk+=step){
                    if(k == kk){
                        // diagonal entry
                        diag = Ax[k*blocksize + kk + diag_ptr]; }
                    else{
                        // off-diag entry
                        rsum[k] -= Ax[k*blocksize + kk + diag_ptr]*x[i*blocksize+kk]; }
                }
                if (diag != (F) 0.0){
                    x[i*blocksize+k] = rsum[k]/diag; }
            }
        }

    } // end outer-most for loop

    delete[] rsum;
    delete[] Axloc;
}// end function


/*
 * Weighted Jacobi iteration.
 *
 * Perform one iteration of Jacobi relaxation on the linear
 * system Ax = b, where A is stored in CSR format and x and b
 * are column vectors.  Damping is controlled by the omega
 * parameter.
 *
 * Refer to gauss_seidel for additional information regarding
 * row_start, row_stop, and row_step.
 *
 * Parameters
 * ----------
 * Ap : array
 *     CSR row pointer.
 * Aj : array
 *     CSR index array.
 * Ax : array
 *     CSR data array.
 * x : array
 *     Approximate solution.
 * b : array
 *     Right hand side.
 * temp : array
 *     Temporary vector the same size as x.
 * row_start : int
 *     Beginning of the sweep.
 * row_stop : int
 *     End of the sweep (i.e. one past the last unknown).
 * row_step : int
 *     Stride used during the sweep (may be negative).
 * omega : float
 *     Damping parameter.
 *
 * Returns
 * -------
 * None
 *     Array x will be modified inplace.
 *
 */
template<class I, class T, class F>
void jacobi(const I Ap[], const int Ap_size,
            const I Aj[], const int Aj_size,
            const T Ax[], const int Ax_size,
                  T  x[], const int  x_size,
            const T  b[], const int  b_size,
                  T temp[], const int temp_size,
            const I row_start,
            const I row_stop,
            const I row_step,
            const T omega[], const int omega_size)
{
    T one = 1.0;
    T omega2 = omega[0];

    for(I i = row_start; i != row_stop; i += row_step) {
        temp[i] = x[i];
    }

    for(I i = row_start; i != row_stop; i += row_step) {
        I start = Ap[i];
        I end   = Ap[i+1];
        T rsum = 0;
        T diag = 0;

        for(I jj = start; jj < end; jj++){
            I j = Aj[jj];
            if (i == j)
                diag  = Ax[jj];
            else
                rsum += Ax[jj]*temp[j];
        }

        if (diag != (F) 0.0){
            x[i] = (one - omega2) * temp[i] + omega2 * ((b[i] - rsum)/diag);
        }
    }
}


/*
 * Indexed weighted Jacobi iteration.
 *
 * Perform one iteration of Jacobi relaxation on the linear
 * system Ax = b for a given set of row indices, where A is
 * stored in CSR format and x and b are column vectors.
 * Damping is controlled by the omega parameter.
 *
 * Parameters
 * ----------
 * Ap : array
 *     CSR row pointer.
 * Aj : array
 *     CSR index array.
 * Ax : array
 *     CSR data array.
 * x : array
 *     Approximate solution.
 * b : array
 *     Right hand side.
 * temp : array
 *     Temporary vector the same size as x.
 * indices : array
 *     List of row indices to perform Jacobi on, e.g. F-points.
 * omega : array
 *     Damping parameter.
 *
 * Returns
 * -------
 * None
 *     Array x will be modified in place.
 *
 */
template<class I, class T, class F>
void jacobi_indexed(const I Ap[], const int Ap_size,
                    const I Aj[], const int Aj_size,
                    const T Ax[], const int Ax_size,
                          T  x[], const int  x_size,
                    const T  b[], const int  b_size,
                    const I indices[], const int indices_size,
                    const T omega[], const int omega_size)
{
    T one = 1.0;
    T omega2 = omega[0];
    std::vector<T> temp(x_size);

    // Set temp = x
    for(I i=0; i<x_size; i++) {
        temp[i] = x[i];
    }

    // Perform Jacobi on each row in indices[]
    for(I i=0; i<indices_size; i++) {
        I row = indices[i];
        I start = Ap[row];
        I end   = Ap[row+1];
        T rsum = 0;
        T diag = 0;

        // Compute A*x for this row, get diagonal element of A
        for(I jj = start; jj < end; jj++){
            I col = Aj[jj];
            if (row == col) {
                diag  = Ax[jj];
            }
            else {
                rsum += Ax[jj]*temp[col];
            }
        }

        // Check for nonzero diagonal and update ith index
        if (diag != (F) 0.0){
            x[row] = (one - omega2) * temp[row] + omega2 * ((b[row] - rsum)/diag);
        }
        else {
            std::cout << "Warning : zero diagonal encountered in Jacobi; ignored.\n";
        }
    }
}


/*
 * Weighted Jacobi iteration on BSR arrays.
 *
 * Perform one iteration of Jacobi relaxation on the linear
 * system Ax = b, where A is stored in Block CSR format and x and b
 * are column vectors.  This method applies point-wise relaxation
 * to the BSR as opposed to \"block relaxation\".
 *
 * Refer to jacobi for additional information regarding
 * row_start, row_stop, and row_step.
 *
 * Parameters
 * ----------
 * Ap : array
 *     BSR row pointer.
 * Aj : array
 *     BSR index array.
 * Ax : array
 *     BSR data array.
 * x : array
 *     Approximate solution.
 * b : array
 *     Right hand side.
 * temp : array
 *     Temporary vector the same size as x.
 * row_start : int
 *     Beginning of the sweep (block row index).
 * row_stop : int
 *     End of the sweep (i.e. one past the last unknown).
 * row_step : int
 *     Stride used during the sweep (may be negative).
 * blocksize : int
 *     BSR blocksize (blocks must be square).
 * omega : float
 *     Damping parameter.
 *
 * Returns
 * -------
 * None
 *     Array x will be modified inplace.
 *
 */
template<class I, class T, class F>
void bsr_jacobi(const I Ap[], const int Ap_size,
                const I Aj[], const int Aj_size,
                const T Ax[], const int Ax_size,
                      T  x[], const int  x_size,
                const T  b[], const int  b_size,
                      T temp[], const int temp_size,
                const I row_start,
                const I row_stop,
                const I row_step,
                const I blocksize,
                const T omega[], const int omega_size)
{
    I B2 = blocksize*blocksize;
    T *rsum = new T[blocksize];
    T *Axloc = new T[blocksize];
    //T zero = 0.0;
    T one = 1.0;
    T omega2 = omega[0];

    // Determine if this is a forward, or backward sweep
    I step, step_start, step_end;
    if (row_step < 0){
        step = -1;
        step_start = blocksize-1;
        step_end = -1;
    }
    else{
        step = 1;
        step_start = 0;
        step_end = blocksize;
    }

    // copy x to temp
    for(I i = 0; i < abs(row_stop-row_start)*blocksize; i += step) {
        temp[i] = x[i];
    }

    for(I i = row_start; i != row_stop; i += row_step) {
        I start = Ap[i];
        I end   = Ap[i+1];
        I diag_ptr = -1;


        // initialize rsum to b, then later subtract A*x
        for(I k = 0; k < blocksize; k++) {
            rsum[k] = b[i*blocksize+k]; }

        // loop over row i
        for(I jj = start; jj < end; jj++){
            // extract column entry
            I j = Aj[jj];
            // absolute column entry for the start of this block
            I col = j*blocksize;

            if (i == j){    //point to where in Ax the diagonal block starts
                diag_ptr = jj*B2; }
            else {
                // do a dense multiply of this block times x and accumulate in rsum
                gemm<I, T>(&(Ax[jj*B2]),  blocksize, blocksize, 'F',
                     &(temp[col]),  blocksize,   1,       'F',
                     &(Axloc[0]),   blocksize,   1,       'F',
                     'T');
                for(I m = 0; m < blocksize; m++) {
                    rsum[m] -= Axloc[m]; }
            }
        }

        // Carry out point-wise jacobi over the diagonal block,
        // all the other blocks have been factored into rsum.
        if (diag_ptr != -1) {
            for(I k = step_start; k != step_end; k+=step){
                T diag = 1.0;
                for(I kk = step_start; kk != step_end; kk+=step){
                    if(k == kk){
                        // diagonal entry
                        diag = Ax[k*blocksize + kk + diag_ptr]; }
                    else{
                        // off-diag entry
                        rsum[k] -= Ax[k*blocksize + kk + diag_ptr]*temp[i*blocksize+kk]; }
                }
                if (diag != (F) 0.0){
                    x[i*blocksize+k] = (one - omega2) * temp[i*blocksize+k] + omega2 * rsum[k]/diag; }
            }
        }

    } // end outer-most for loop

    delete[] rsum;
    delete[] Axloc;
}// end function



/*
 * Indexed weighted Jacobi on BSR arrays.
 *
 * Perform one iteration of Jacobi relaxation on the linear
 * system Ax = b for a given set of row indices, where A is
 * stored in Block CSR format and x and b are column vectors.
 * This method applies point-wise relaxation to the BSR matrix
 * for a given set of row block indices, as opposed to "block
 * relaxation".
 *
 * Parameters
 * ----------
 * Ap : array
 *    BSR row pointer.
 * Aj : array
 *    BSR index array.
 * Ax : array
 *    BSR data array.
 * x : array
 *    Approximate solution.
 * b : array
 *    Right hand side.
 * indices : array
 *    List of row indices to perform Jacobi on, e.g., F-points.
 *    Note, it is assumed that indices correspond to blocks in A.
 * blocksize : int
 *     BSR blocksize (blocks must be square).
 * omega : float
 *     Damping parameter.
 *
 * Returns
 * -------
 * None
 *     Array x will be modified in place.
 *
 */
template<class I, class T, class F>
void bsr_jacobi_indexed(const I Ap[], const int Ap_size,
                        const I Aj[], const int Aj_size,
                        const T Ax[], const int Ax_size,
                              T  x[], const int  x_size,
                        const T  b[], const int  b_size,
                        const I indices[], const int indices_size,
                        const I blocksize,
                        const T omega[], const int omega_size)
{
    I B2 = blocksize*blocksize;
    T *rsum = new T[blocksize];
    T *Axloc = new T[blocksize];
    T omega2 = omega[0];
    T one = 1.0;

    // copy x to temp
    std::vector<T> temp(x_size);
    for(I i=0; i<x_size; i++) {
        temp[i] = x[i];
    }

    for(I i=0; i<indices_size; i++) {

        I row = indices[i];
        I start = Ap[row];
        I end   = Ap[row+1];
        I diag_ptr = -1;

        // initialize rsum to b, then later subtract A*x
        for(I k = 0; k < blocksize; k++) {
            rsum[k] = b[row*blocksize+k];
        }

        // loop over this row
        for(I jj=start; jj<end; jj++) {
            // extract column entry
            I j = Aj[jj];
            // absolute column entry for the start of this block
            I col = j*blocksize;

            if (row == j){    //point to where in Ax the diagonal block starts
                diag_ptr = jj*B2;
            }
            else {
                // do a dense multiply of this block times x and accumulate in rsum
                gemm<I, T>(&(Ax[jj*B2]),  blocksize, blocksize, 'F',
                     &(temp[col]),  blocksize,   1,       'F',
                     &(Axloc[0]),   blocksize,   1,       'F',
                     'T');
                for(I m = 0; m < blocksize; m++) {
                    rsum[m] -= Axloc[m];
                }
            }
        }

        // Carry out point-wise jacobi over the diagonal block,
        // all the other blocks have been factored into rsum.
        if (diag_ptr != -1) {
            for(I k=0; k<blocksize; k++) {
                T diag = 1.0;
                for(I kk=0; kk<blocksize; kk++) {
                    if(k == kk){
                        // diagonal entry
                        diag = Ax[k*blocksize + kk + diag_ptr];
                    }
                    else{
                        // off-diag entry
                        rsum[k] -= Ax[k*blocksize + kk + diag_ptr] * temp[row*blocksize + kk];
                    }
                }

                // Check for nonzero diagonal and update ith index
                if (diag != (F) 0.0){
                    x[row*blocksize + k] = (one - omega2) * temp[row*blocksize + k] + omega2 * rsum[k]/diag;
                }
                else {
                    std::cout << "Warning : zero diagonal encountered in relaxation; ignored.\n";
                }
            }
        }
    }

    delete[] rsum;
    delete[] Axloc;
}


/*
 * Indexed Gauss-Seidel iteration.
 *
 * Perform one iteration of Gauss-Seidel relaxation on the linear
 * system Ax = b, where A is stored in CSR format and x and b
 * are column vectors.
 *
 * Parameters
 * ----------
 * Ap : array
 *     CSR row pointer.
 * Aj : array
 *     CSR index array.
 * Ax : array
 *     CSR data array.
 * x : array
 *     Approximate solution.
 * b : array
 *     Right hand side.
 * Id : array
 *     Index array representing the.
 * row_start : int
 *     Beginning of the sweep (in array Id).
 * row_stop : int
 *     End of the sweep (in array Id).
 * row_step : int
 *     Stride used during the sweep (may be negative).
 *
 * Returns
 * -------
 * None
 *     Array x will be modified inplace.
 *
 * Notes
 * -----
 * Unlike gauss_seidel, which is restricted to updating a slice
 * of the unknowns (defined by row_start, row_start, and row_step),
 * this method updates unknowns according to the rows listed in
 * an index array.  This allows and arbitrary set of the unknowns
 * to be updated in an arbitrary order, as is necessary for the
 * relaxation steps in the Compatible Relaxation method.
 *
 * In this method the slice arguments are used to define the subset
 * of the index array Id which is to be considered.
 *
 */
template<class I, class T, class F>
void gauss_seidel_indexed(const I Ap[], const int Ap_size,
                          const I Aj[], const int Aj_size,
                          const T Ax[], const int Ax_size,
                                T  x[], const int  x_size,
                          const T  b[], const int  b_size,
                          const I Id[], const int Id_size,
                          const I row_start,
                          const I row_stop,
                          const I row_step)
{
  for(I i = row_start; i != row_stop; i += row_step) {
    I inew = Id[i];
    I start = Ap[inew];
    I end   = Ap[inew+1];
    T rsum  = 0;
    T diag  = 0;

    for(I jj = start; jj < end; ++jj){
      I j = Aj[jj];
      if (inew == j){
        diag = Ax[jj];
      }
      else{
        rsum += Ax[jj]*x[j];
      }
    }

    if (diag != (F) 0.0){
      x[inew] = (b[inew] - rsum)/diag;
    }
  }
}

/*
 * Jacobi NE iteration.
 *
 * Perform NE Jacobi on the linear system A x = b
 * This effectively carries out weighted-Jacobi on A^TA x = A^T b
 * (also known as Cimmino's relaxation)
 *
 * Parameters
 * ----------
 * Ap : array
 *     Index pointer for CSR matrix A.
 * Aj : array
 *     Column indices for CSR matrix A.
 * Ax : array
 *     Value array for CSR matrix A.
 * x : array
 *     Current guess to the linear system.
 * b : array
 *     Right hand side.
 * Tx : array
 *     Scaled residual D_A^{-1} (b - Ax).
 * temp : array
 *     Work space.
 * row_start : int
 *     Controls which rows to start on.
 * row_stop : int
 *     Controls which rows to stop on.
 * row_step : int
 *     Controls which rows to iterate over.
 * omega : array
 *     Size one array that contains the weighted-jacobi
 *     parameter.  An array must be used to pass in omega to
 *     account for the case where omega may be complex.
 *
 * Returns
 * -------
 * None
 *     x is modified inplace in an additive, not overwriting fashion.
 *
 */
template<class I, class T, class F>
void jacobi_ne(const I Ap[], const int Ap_size,
               const I Aj[], const int Aj_size,
               const T Ax[], const int Ax_size,
                     T  x[], const int  x_size,
               const T  b[], const int  b_size,
               const T Tx[], const int Tx_size,
                     T temp[], const int temp_size,
               const I row_start,
               const I row_stop,
               const I row_step,
               const T omega[], const int omega_size)
{
    //rename
    const T * delta = Tx;
    const T omega2 = omega[0];

    for(I i = row_start; i < row_stop; i+=row_step)
    {   temp[i] = 0.0; }

    for(I i = row_start; i < row_stop; i+=row_step)
    {
        I start = Ap[i];
        I end   = Ap[i+1];
        for(I j = start; j < end; j++)
        {   temp[Aj[j]] += omega2*conjugate(Ax[j])*delta[i]; }
    }

    for(I i = row_start; i < row_stop; i+=row_step)
    {   x[i] += temp[i]; }
}

/*
 * Gauss-Seidel NE iteration.
 *
 * Perform NE Gauss-Seidel on the linear system A x = b
 * This effectively carries out Gauss-Seidel on A A.H y = b,
 * where x = A.h y.
 *
 * Parameters
 * ----------
 * Ap : array
 *     Index pointer for CSR matrix A.
 * Aj : array
 *     Column indices for CSR matrix A.
 * Ax : array
 *     Value array for CSR matrix A.
 * x : array
 *     Current guess to the linear system.
 * b : array
 *     Right hand side.
 * Tx : array
 *     Inverse(diag(A A.H)).
 * omega : float
 *     Relaxation parameter (if not 1.0, then algorithm becomes SOR).
 * row_start,stop,step : int
 *     Controls which rows to iterate over.
 *
 * Returns
 * -------
 * None
 *     Array x is modified inplace in an additive, not overwriting fashion.
 *
 */
template<class I, class T, class F>
void gauss_seidel_ne(const I Ap[], const int Ap_size,
                     const I Aj[], const int Aj_size,
                     const T Ax[], const int Ax_size,
                           T  x[], const int  x_size,
                     const T  b[], const int  b_size,
                     const I row_start,
                     const I row_stop,
                     const I row_step,
                     const T Tx[], const int Tx_size,
                     const F omega)
{
    //rename
    const T * D_inv = Tx;

    for(I i = row_start; i != row_stop; i+=row_step)
    {
        I start = Ap[i];
        I end   = Ap[i+1];

        //First calculate "delta", the scaled residual term
        T delta = 0.0;
        for(I j = start; j < end; j++)
        {   delta += Ax[j]*x[Aj[j]]; }
        delta = (b[i] - delta)*D_inv[i]*omega;

        for(I j = start; j < end; j++)
        {   x[Aj[j]] += conjugate(Ax[j])*delta; }
    }

}


/*
 * Gauss-Seidel NR iteration.
 *
 * Perform NR Gauss-Seidel on the linear system A x = b
 * This effectively carries out Gauss-Seidel on A.H A x = A.H b
 *
 * Parameters
 * ----------
 * Ap : array
 *     Index pointer for CSC matrix A.
 * Aj : array
 *     Row indices for CSC matrix A.
 * Ax : array
 *     Value array for CSC matrix A.
 * x : array
 *     Current guess to the linear system.
 * z : array
 *     Initial residual.
 * Tx : array
 *     Inverse(diag(A.H A)).
 * omega : float
 *     Relaxation parameter (if not 1.0, then algorithm becomes SOR).
 * col_start,stop,step : int
 *     Controls which rows to iterate over.
 *
 * Returns
 * -------
 * None
 *     Array x is modified inplace in an additive, not overwriting fashion.
 *
 */
template<class I, class T, class F>
void gauss_seidel_nr(const I Ap[], const int Ap_size,
                     const I Aj[], const int Aj_size,
                     const T Ax[], const int Ax_size,
                           T  x[], const int  x_size,
                           T  z[], const int  z_size,
                     const I col_start,
                     const I col_stop,
                     const I col_step,
                     const T Tx[], const int Tx_size,
                     const F omega)
{
    //rename
    const T * D_inv = Tx;
    T * r = z;

    for(I i = col_start; i != col_stop; i+=col_step)
    {
        I start = Ap[i];
        I end   = Ap[i+1];

        // delta = < A e_i, r >
        T delta = 0.0;
        for(I j = start; j < end; j++)
        {   delta += conjugate(Ax[j])*r[Aj[j]]; }

        // delta /=  omega*(A.H A)_{ii}
        delta *= (D_inv[i]*omega);

        // update entry in x forcing < A.H b - A.H A x, e_i > = 0
        x[i] += delta;

        // r -= delta A e_i
        for(I j = start; j < end; j++)
        {   r[Aj[j]] -= delta*Ax[j]; }
    }

}

/*
 * Block Jacobi iteration.
 *
 * Perform one iteration of block Jacobi relaxation on the linear
 * system Ax = b, where A is stored in BSR format and x and b
 * are column vectors.  Damping is controlled by the omega
 * parameter.
 *
 * Refer to gauss_seidel for additional information regarding
 * row_start, row_stop, and row_step.
 *
 * Parameters
 * ----------
 * Ap : array
 *     BSR row pointer.
 * Aj : array
 *     BSR index array.
 * Ax : array
 *     BSR data array, blocks assumed square.
 * x : array
 *     Approximate solution.
 * b : array
 *     Right hand side.
 * Tx : array
 *     Inverse of each diagonal block of A stored
 *     as a (n/blocksize, blocksize, blocksize) array.
 * temp : array
 *     Temporary vector the same size as x.
 * row_start : int
 *     Beginning of the sweep.
 * row_stop : int
 *     End of the sweep (i.e. one past the last unknown).
 * row_step : int
 *     Stride used during the sweep (may be negative).
 * omega : float
 *     Damping parameter.
 * blocksize : int
 *     Dimension of square blocks in BSR matrix A.
 *
 * Returns
 * -------
 * None
 *     Result in place.
 */
template<class I, class T, class F>
void block_jacobi(const I Ap[], const int Ap_size,
                  const I Aj[], const int Aj_size,
                  const T Ax[], const int Ax_size,
                        T  x[], const int  x_size,
                  const T  b[], const int  b_size,
                  const T Tx[], const int Tx_size,
                        T temp[], const int temp_size,
                  const I row_start,
                  const I row_stop,
                  const I row_step,
                  const T omega[], const int omega_size,
                  const I blocksize)
{
    // Rename
    const T * Dinv = Tx;

    T one = 1.0;
    T zero = 0.0;
    T omega2 = omega[0];
    T *rsum = new T[blocksize];
    T *v = new T[blocksize];
    I blocksize_sq = blocksize*blocksize;

    // Copy x to temp vector
    for(I i = row_start*blocksize; i != row_stop*blocksize; i += row_step*blocksize) {
        std::copy(&(x[i]), &(x[i+blocksize]), &(temp[i]));
    }

    // Begin block Jacobi sweep
    for(I i = row_start; i != row_stop; i += row_step) {
        I start = Ap[i];
        I end   = Ap[i+1];
        std::fill(&(rsum[0]), &(rsum[blocksize]), zero);

        // Carry out a block dot product between block row i and x
        for(I jj = start; jj < end; jj++){
            I j = Aj[jj];
            if (i == j) {
                //diagonal, do nothing
                continue;
            }
            else {
                gemm<I, T>(&(Ax[jj*blocksize_sq]), blocksize, blocksize, 'F',
                     &(temp[j*blocksize]),   blocksize, 1,         'F',
                     &(v[0]),                blocksize, 1,         'F',
                     'T');
                for(I k = 0; k < blocksize; k++) {
                    rsum[k] += v[k]; }
            }
        }

        // x[i*blocksize:(i+1)*blocksize] = (one - omega2) * temp[i*blocksize:(i+1)*blocksize] + omega2 *
        //          (Dinv[i*blocksize_sq : (i+1)*blocksize_sq]*(b[i*blocksize:(i+1)*blocksize] - rsum[0:blocksize]));
        I iblocksize = i*blocksize;
        for(I k = 0; k < blocksize; k++) {
            rsum[k] = b[iblocksize + k] - rsum[k]; }

        gemm<I, T>(&(Dinv[i*blocksize_sq]), blocksize, blocksize, 'F',
             &(rsum[0]),              blocksize, 1,         'F',
             &(v[0]),                 blocksize, 1,         'F',
             'T');

        for(I k = 0; k < blocksize; k++) {
            x[iblocksize + k] = (one - omega2)*temp[iblocksize + k] + omega2*v[k]; }
    }

    delete[] v;
    delete[] rsum;
}


/*
 * Indexed Block Jacobi iteration.
 *
 * Perform one iteration of block Jacobi relaxation on the linear
 * system Ax = b for a given set of (block) row indices. A is
 * stored in BSR format and x and b are column vectors. Damping
 * is controlled by the parameter omega.
 *
 * Parameters
 * ----------
 * Ap : array
 *     BSR row pointer.
 * Aj : array
 *     BSR index array.
 * Ax : array
 *     BSR data array, blocks assumed square.
 * x : array
 *     Approximate solution.
 * b : array
 *     Right hand side.
 * Tx : array
 *     Inverse of each diagonal block of A stored
 *     as a (n/blocksize, blocksize, blocksize) array.
 * indices : array
 *     Indices.
 * omega : float
 *     Damping parameter.
 * blocksize : int
 *     Dimension of square blocks in BSR matrix A.
 *
 * Returns
 * -------
 * None
 *     Array x will be modified in place.
 *
 */
template<class I, class T, class F>
void block_jacobi_indexed(const I Ap[], const int Ap_size,
                          const I Aj[], const int Aj_size,
                          const T Ax[], const int Ax_size,
                                T  x[], const int  x_size,
                          const T  b[], const int  b_size,
                          const T Tx[], const int Tx_size,
                          const I indices[], const int indices_size,
                          const T omega[], const int omega_size,
                          const I blocksize)
{
    // Rename
    const T * Dinv = Tx;
    T zero = 0.0;
    T one = 1.0;
    T omega2 = omega[0];
    T *rsum = new T[blocksize];
    T *v = new T[blocksize];
    I blocksize_sq = blocksize*blocksize;

    // Copy x to temp vector
    std::vector<T> temp(x_size);
    for(I i=0; i<x_size; i++) {
        temp[i] = x[i];
    }

    // Begin block Jacobi sweep
    for(I i=0; i<indices_size; i++) {
        I row = indices[i];
        I start = Ap[row];
        I end   = Ap[row+1];
        std::fill(&(rsum[0]), &(rsum[blocksize]), zero);

        // Carry out a block dot product between block row i and x
        for(I jj = start; jj < end; jj++) {
            I j = Aj[jj];
            if (row == j) {
                //diagonal, do nothing
                continue;
            }
            else {
                gemm<I, T>(&(Ax[jj*blocksize_sq]), blocksize, blocksize, 'F',
                     &(temp[j*blocksize]),   blocksize, 1,         'F',
                     &(v[0]),                blocksize, 1,         'F',
                     'T');
                for(I k=0; k<blocksize; k++) {
                    rsum[k] += v[k];
                }
            }
        }

        // Compute b - Ax within block
        for(I k = 0; k < blocksize; k++) {
            rsum[k] = b[row*blocksize + k] - rsum[k];
        }

        // Apply D^{-1} for this block row to b - Ax
        gemm<I, T>(&(Dinv[row*blocksize_sq]), blocksize, blocksize, 'F',
             &(rsum[0]),              blocksize, 1,         'F',
             &(v[0]),                 blocksize, 1,         'F',
             'T');

        // Update each element in ith block
        for(I k = 0; k < blocksize; k++) {
            x[row*blocksize + k] = (one - omega2)*temp[row*blocksize + k] + omega2*v[k];
        }
    }

    delete[] v;
    delete[] rsum;
}


/*
 * Block Gauss-Seidel iteration.
 *
 * Perform one iteration of block Gauss-Seidel relaxation on
 * the linear system Ax = b, where A is stored in BSR format
 * and x and b are column vectors.
 *
 * Refer to gauss_seidel for additional information regarding
 * row_start, row_stop, and row_step.
 *
 * Parameters
 * ----------
 * Ap : array
 *     BSR row pointer.
 * Aj : array
 *     BSR index array.
 * Ax : array
 *     BSR data array, blocks assumed square.
 * x : array
 *     Approximate solution.
 * b : array
 *     Right hand side.
 * Tx : array
 *     Inverse of each diagonal block of A stored
 *     as a (n/blocksize, blocksize, blocksize) array.
 * row_start : int
 *     Beginning of the sweep.
 * row_stop : int
 *     End of the sweep (i.e. one past the last unknown).
 * row_step : int
 *     Stride used during the sweep (may be negative).
 * blocksize : int
 *     Dimension of square blocks in BSR matrix A.
 *
 * Returns
 * -------
 * None
 *     Result in place.
 *
 */
template<class I, class T, class F>
void block_gauss_seidel(const I Ap[], const int Ap_size,
                        const I Aj[], const int Aj_size,
                        const T Ax[], const int Ax_size,
                              T  x[], const int  x_size,
                        const T  b[], const int  b_size,
                        const T Tx[], const int Tx_size,
                        const I row_start,
                        const I row_stop,
                        const I row_step,
                        const I blocksize)
{
    // Rename
    const T * Dinv = Tx;

    T zero = 0.0;
    T *rsum = new T[blocksize];
    T *v = new T[blocksize];
    I blocksize_sq = blocksize*blocksize;

    // Begin block Gauss-Seidel sweep
    for(I i = row_start; i != row_stop; i += row_step) {
        I start = Ap[i];
        I end   = Ap[i+1];
        std::fill(&(rsum[0]), &(rsum[blocksize]), zero);

        // Carry out a block dot product between block row i and x
        for(I jj = start; jj < end; jj++){
            I j = Aj[jj];
            if (i == j) {
                //diagonal, do nothing
                continue;
            }
            else {
                gemm<I, T>(&(Ax[jj*blocksize_sq]), blocksize, blocksize, 'F',
                     &(x[j*blocksize]),      blocksize, 1,         'F',
                     &(v[0]),                blocksize, 1,         'F',
                     'T');
                for(I k = 0; k < blocksize; k++) {
                    rsum[k] += v[k]; }
            }
        }

        // x[i*blocksize:(i+1)*blocksize] = (Dinv[i*blocksize_sq : (i+1)*blocksize_sq]*(b[i*blocksize:(i+1)*blocksize] - rsum[0:blocksize]));
        I iblocksize = i*blocksize;
        for(I k = 0; k < blocksize; k++) {
            rsum[k] = b[iblocksize + k] - rsum[k]; }

        gemm<I, T>(&(Dinv[i*blocksize_sq]), blocksize, blocksize, 'F',
             &(rsum[0]),              blocksize, 1,         'F',
             &(x[iblocksize]),        blocksize, 1,         'F',
             'T');
    }

    delete[] v;
    delete[] rsum;
}

/*
 * In-place Gaussian elimination with partial pivoting on a small dense
 * n x n system stored in row-major order.
 *
 * Only the free rows and columns gathered in p[] participate, so the same
 * scratch storage handles a partially constrained block.  The matrix A is
 * overwritten with its LU factors and the right hand side with the solution.
 *
 * Returns 0 on success and 1 if a singular pivot is encountered.
 */
template<class I, class T, class F>
I dense_solve_pivoted(T A[], I p[], const I nfree, T rhs[])
{
    F scale = 0.0;
    for(I t = 0; t < nfree*nfree; t++) {
        F mag = mynorm(A[t]);
        if(mag > scale) {
            scale = mag;
        }
    }
    const F pivot_tol = (scale == 0.0)
                      ? std::numeric_limits<F>::epsilon()
                      : scale*std::numeric_limits<F>::epsilon();

    // LU factorization with partial pivoting
    for(I k = 0; k < nfree; k++) {
        F max_abs = mynorm(A[p[k]*nfree + p[k]]);
        I pivot = k;
        for(I r = k + 1; r < nfree; r++) {
            F val = mynorm(A[p[r]*nfree + p[k]]);
            if(val > max_abs) {
                max_abs = val;
                pivot = r;
            }
        }
        if(max_abs <= pivot_tol) {
            return 1;
        }
        if(pivot != k) {
            I tmp = p[k];
            p[k] = p[pivot];
            p[pivot] = tmp;
            T trhs = rhs[pivot];
            rhs[pivot] = rhs[k];
            rhs[k] = trhs;
        }

        const T pivot_val = A[p[k]*nfree + p[k]];
        for(I r = k + 1; r < nfree; r++) {
            T factor = A[p[r]*nfree + p[k]] / pivot_val;
            A[p[r]*nfree + p[k]] = factor;
            for(I c = k + 1; c < nfree; c++) {
                A[p[r]*nfree + p[c]] -=
                    factor*A[p[k]*nfree + p[c]];
            }
        }
    }

    // Forward substitution (Ly = Pb), overwriting rhs
    for(I r = 1; r < nfree; r++) {
        T sum = rhs[r];
        for(I c = 0; c < r; c++) {
            sum -= A[p[r]*nfree + p[c]]*rhs[c];
        }
        rhs[r] = sum;
    }

    // Back substitution (Ux = y), solution lands back in free ordering
    for(I r = nfree - 1; r >= 0; r--) {
        T sum = rhs[r];
        for(I c = r + 1; c < nfree; c++) {
            sum -= A[p[r]*nfree + p[c]]*rhs[c];
        }
        rhs[r] = sum / A[p[r]*nfree + p[r]];
    }

    return 0;
}

/*
 * Block Gauss-Seidel with per-component prescribed values.
 *
 * Identical sweep structure to ``block_gauss_seidel``, except that any
 * component flagged in the fixed mask is held at its prescribed value and
 * never updated.  The free components of a block are still solved as a
 * coupled reduced system, so mixed constraints (some components fixed, some
 * free) keep the displacement components of a node together.  No matrix or
 * adjacency storage is duplicated per block: each diagonal block is read in
 * place through the existing BSR arrays and only small fixed-size scratch
 * buffers are reused across the sweep.
 *
 * Refer to block_gauss_seidel for the sweep and BSR storage conventions.
 *
 * Parameters
 * ----------
 * Ap, Aj, Ax : arrays
 *     BSR pointer, index and data arrays of A, square blocks.
 * x : array
 *     Approximate solution, modified in place.
 * b : array
 *     Right hand side.
 * Tx : array
 *     Inverse diagonal blocks, accepted for signature compatibility with
 *     block_gauss_seidel; the constrained local solve uses A directly.
 * fixed_mask : int array
 *     Length of x, nonzero entries mark prescribed components.
 * fixed_vals : T array
 *     Length of x, prescribed value for each fixed component.
 * row_start, row_stop, row_step : int
 *     Block-row slice defining one sweep.
 * blocksize : int
 *     Dimension of the square BSR blocks.
 *
 * Returns
 * -------
 * None
 *     Result in place.
 */
template<class I, class T, class F>
void block_gauss_seidel_fixed(const I Ap[], const int Ap_size,
                              const I Aj[], const int Aj_size,
                              const T Ax[], const int Ax_size,
                                    T  x[], const int  x_size,
                              const T  b[], const int  b_size,
                              const T Tx[], const int Tx_size,
                              const I fixed_mask[], const int fixed_mask_size,
                              const T fixed_vals[], const int fixed_vals_size,
                              const I row_start,
                              const I row_stop,
                              const I row_step,
                              const I blocksize)
{
    const T zero = 0.0;
    const I blocksize_sq = blocksize*blocksize;

    T *rsum = new T[blocksize];
    T *v = new T[blocksize];
    T *diag = new T[blocksize_sq];
    T *local_rhs = new T[blocksize];
    I *free_idx = new I[blocksize];
    I *work_idx = new I[blocksize];

    for(I i = row_start; i != row_stop; i += row_step) {
        const I start = Ap[i];
        const I end   = Ap[i+1];
        const I iblocksize = i*blocksize;
        std::fill(&(rsum[0]), &(rsum[blocksize]), zero);

        I diag_pos = -1;
        for(I jj = start; jj < end; jj++) {
            if(Aj[jj] == i) {
                diag_pos = jj;
                continue;
            }
            gemm<I, T>(&(Ax[jj*blocksize_sq]), blocksize, blocksize, 'F',
                 &(x[Aj[jj]*blocksize]),  blocksize, 1,         'F',
                 &(v[0]),                 blocksize, 1,         'F',
                 'T');
            for(I k = 0; k < blocksize; k++) {
                rsum[k] += v[k];
            }
        }

        I nfree = 0;
        for(I k = 0; k < blocksize; k++) {
            if(fixed_mask[iblocksize + k] != 0) {
                x[iblocksize + k] = fixed_vals[iblocksize + k];
            }
            else {
                free_idx[nfree] = k;
                nfree++;
            }
        }

        if(nfree == 0 || diag_pos < 0) {
            continue;
        }

        const T *diag_block = &(Ax[diag_pos*blocksize_sq]);
        for(I r = 0; r < nfree; r++) {
            const I row = free_idx[r];
            T rhs_val = b[iblocksize + row] - rsum[row];
            for(I c = 0; c < blocksize; c++) {
                if(fixed_mask[iblocksize + c] != 0) {
                    rhs_val -= diag_block[row*blocksize + c]
                             * fixed_vals[iblocksize + c];
                }
            }
            local_rhs[r] = rhs_val;
        }

        if(nfree == blocksize) {
            for(I r = 0; r < blocksize; r++) {
                for(I c = 0; c < blocksize; c++) {
                    diag[r*blocksize + c] =
                        diag_block[r*blocksize + c];
                }
            }
            for(I k = 0; k < blocksize; k++) {
                work_idx[k] = k;
            }
            if(dense_solve_pivoted<I, T, F>(diag, work_idx, blocksize,
                                         local_rhs) == 0) {
                for(I k = 0; k < blocksize; k++) {
                    x[iblocksize + k] = local_rhs[k];
                }
            }
        }
        else {
            for(I r = 0; r < nfree; r++) {
                for(I c = 0; c < nfree; c++) {
                    diag[r*nfree + c] =
                        diag_block[free_idx[r]*blocksize + free_idx[c]];
                }
                work_idx[r] = r;
            }
            if(dense_solve_pivoted<I, T, F>(diag, work_idx, nfree,
                                         local_rhs) == 0) {
                for(I r = 0; r < nfree; r++) {
                    x[iblocksize + free_idx[r]] = local_rhs[r];
                }
            }
        }
    }

    delete[] work_idx;
    delete[] free_idx;
    delete[] local_rhs;
    delete[] diag;
    delete[] v;
    delete[] rsum;
}

/*
 * Extract diagonal blocks from A and insert into a linear array.
 *
 * This is a helper function for overlapping_schwarz_csr.
 *
 * Parameters
 * ----------
 * Ap : array
 *     CSR row pointer.
 * Aj : array
 *     CSR index array. Must be sorted for each row.
 * Ax : array
 *     CSR data array, blocks assumed square.
 * Tx : array
 *     Inverse of each diagonal block of A, stored in row major.
 * Tp : array
 *     Pointer array into Tx indicating where the diagonal blocks start and stop.
 * Sj : array
 *     Indices of each subdomain. Must be sorted over each subdomain.
 * Sp : array
 *     Pointer array indicating where each subdomain starts and stops.
 * nsdomains : int
 *     Number of subdomains.
 * nrows : int
 *     Number of rows.
 *
 * Returns
 * -------
 * None
 *     Array Tx will be modified inplace.
 *
 */
template<class I, class T, class F>
void extract_subblocks(const I Ap[], const int Ap_size,
                       const I Aj[], const int Aj_size,
                       const T Ax[], const int Ax_size,
                             T Tx[], const int Tx_size,
                       const I Tp[], const int Tp_size,
                       const I Sj[], const int Sj_size,
                       const I Sp[], const int Sp_size,
                       const I nsdomains,
                       const I nrows)
{
    // Initialize Tx to zero
    T zero = 0.0;
    std::fill(&(Tx[0]), &(Tx[Tp[nsdomains]]), zero);

    // Loop over each subdomain
    for(I i = 0; i < nsdomains; i++) {
        // Calculate the smallest and largest column index for this
        // diagonal block
        I lower = Sj[Sp[i]];
        I upper = Sj[Sp[i+1]-1];

        I Tx_offset = Tp[i];
        I row_length = Sp[i+1] - Sp[i];

        // Loop over subdomain i
        for(I j = Sp[i]; j < Sp[i+1]; j++) {
            // Peel off this row from A and insert into Tx
            I row = Sj[j];
            I start = Ap[row];
            I end = Ap[row+1];
            I local_col = 0;
            I placeholder = Sp[i];

            for(I k = start; k < end; k++) {
                I col = Aj[k];

                // Must decide if col is a member of this subdomain, and while
                // doing so, track the current local column number from 0 to
                // row_length
                if ((col >= lower) && (col <= upper) ) {
                    while(placeholder < Sp[i+1]){
                        if(Sj[placeholder] == col) {
                            //insert into Tx
                            Tx[Tx_offset + local_col] = Ax[k];
                            local_col++;
                            placeholder++;
                            break;
                        }
                        else if (Sj[placeholder] > col ){
                            break;
                        }
                        else{
                            local_col++;
                            placeholder++;
                        }
                    }
                }
            }

            Tx_offset += row_length;
        }
    }
}


/*
 * Overlapping Schwarz iteration.
 *
 * Perform one iteration of an overlapping Schwarz relaxation on
 * the linear system Ax = b, where A is stored in CSR format
 * and x and b are column vectors.
 *
 * Refer to gauss_seidel for additional information regarding
 * row_start, row_stop, and row_step.
 *
 * Parameters
 * ----------
 * Ap : array
 *     CSR row pointer.
 * Aj : array
 *     CSR index array.
 * Ax : array
 *     CSR data array, blocks assumed square.
 * x : array
 *     Approximate solution.
 * b : array
 *     Right hand side.
 * Tx : array
 *     Inverse of each diagonal block of A, stored in row major.
 * Tp : array
 *     Pointer array into Tx indicating where the diagonal blocks start and stop.
 * Sj : array
 *     Indices of each subdomain. Must be sorted over each subdomain.
 * Sp : array
 *     Pointer array indicating where each subdomain starts and stops.
 * nsdomains : int
 *     Number of subdomains.
 * nrows : int
 *     Number of rows.
 * row_start : int
 *     Subdomain processing start index.
 * row_stop : int
 *     Subdomain processing stop index.
 * row_step : int
 *     Subdomain processing step index.
 *
 * Returns
 * -------
 * None
 *     Array x will be modified inplace.
 *
 */
template<class I, class T, class F>
void overlapping_schwarz_csr(const I Ap[], const int Ap_size,
                             const I Aj[], const int Aj_size,
                             const T Ax[], const int Ax_size,
                                   T  x[], const int  x_size,
                             const T  b[], const int  b_size,
                             const T Tx[], const int Tx_size,
                             const I Tp[], const int Tp_size,
                             const I Sj[], const int Sj_size,
                             const I Sp[], const int Sp_size,
                                   I nsdomains,
                                   I nrows,
                                   I row_start,
                                   I row_stop,
                                   I row_step)
{

    //T zero = 0.0;
    T *rsum = new T[nrows];
    T *Dinv_rsum = new T[nrows];

    // Initialize rsum and Dinv_rsum
    for(I k = 0; k < nrows; k++) {
        rsum[k] = 0.0;
        Dinv_rsum[k] = 0.0;
    }

    // Begin loop over the subdomains
    for(I domptr = row_start; domptr != row_stop; domptr+=row_step) {

        I counter = 0;
        I size_domain = Sp[domptr+1] - Sp[domptr];

        // Begin block calculation of the residual
        for(I j = Sp[domptr]; j < Sp[domptr+1]; j++) {
            // For this row, calculate the residual
            I row = Sj[j];
            I start = Ap[row];
            I end   = Ap[row+1];
            for(I jj = start; jj < end; jj++){
                rsum[counter] -= Ax[jj]*x[Aj[jj]];
            }

            // Account for the RHS
            rsum[counter] += b[row];
            counter++;
        }

        // Multiply block residual with block inverse of A
        gemm<I, T>(&(Tx[Tp[domptr]]), size_domain, size_domain, 'F',
             &(rsum[0]),      size_domain,   1,         'F',
             &(Dinv_rsum[0]), size_domain,   1,         'F',
             'F');

        // Add to x
        counter = 0;
        for(I j = Sp[domptr]; j < Sp[domptr+1]; j++) {
            x[Sj[j]] += Dinv_rsum[counter];
            counter++;
            }

        // Set rsum and Dinv_rsum back to zero for the next iteration
        for(I k = 0; k < size_domain; k++) {
            rsum[k] = 0.0;
            Dinv_rsum[k] = 0.0;
        }


    }

    delete[] rsum;
    delete[] Dinv_rsum;
}


#endif
