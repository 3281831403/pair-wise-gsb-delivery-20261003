// Hand written binding following the generated *_bind.cpp conventions.

#include <pybind11/pybind11.h>
#include <pybind11/numpy.h>
#include <pybind11/complex.h>

#include "multivector.h"

namespace py = pybind11;

template<class I, class T>
void _block_gauss_seidel(
        const I n_row,
        py::array_t<I> & Ap,
        py::array_t<I> & Aj,
        py::array_t<T> & Ax,
        py::array_t<T> & x,
        py::array_t<T> & b,
        py::array_t<I> & active,
        const I n_col,
        const int sweep)
{
    auto py_Ap = Ap.unchecked();
    auto py_Aj = Aj.unchecked();
    auto py_Ax = Ax.unchecked();
    auto py_x = x.mutable_unchecked();
    auto py_b = b.unchecked();
    auto py_active = active.unchecked();
    const I *_Ap = py_Ap.data();
    const I *_Aj = py_Aj.data();
    const T *_Ax = py_Ax.data();
    T *_x = py_x.mutable_data();
    const T *_b = py_b.data();
    const I *_active = py_active.data();

    return block_gauss_seidel<I, T>(
        n_row,
        _Ap, Ap.size(),
        _Aj, Aj.size(),
        _Ax, Ax.size(),
        _x, x.size(),
        _b, b.size(),
        _active, active.size(),
        n_col,
        sweep);
}

template<class I, class T>
void _block_residual_norms(
        const I n_row,
        py::array_t<I> & Ap,
        py::array_t<I> & Aj,
        py::array_t<T> & Ax,
        py::array_t<T> & x,
        py::array_t<T> & b,
        py::array_t<I> & active,
        const I n_col,
        py::array_t<T> & norms)
{
    auto py_Ap = Ap.unchecked();
    auto py_Aj = Aj.unchecked();
    auto py_Ax = Ax.unchecked();
    auto py_x = x.unchecked();
    auto py_b = b.unchecked();
    auto py_active = active.unchecked();
    auto py_norms = norms.mutable_unchecked();
    const I *_Ap = py_Ap.data();
    const I *_Aj = py_Aj.data();
    const T *_Ax = py_Ax.data();
    const T *_x = py_x.data();
    const T *_b = py_b.data();
    const I *_active = py_active.data();
    T *_norms = py_norms.mutable_data();

    return block_residual_norms<I, T>(
        n_row,
        _Ap, Ap.size(),
        _Aj, Aj.size(),
        _Ax, Ax.size(),
        _x, x.size(),
        _b, b.size(),
        _active, active.size(),
        n_col,
        _norms, norms.size());
}

template<class I, class T>
void _column_norms_2d(
        py::array_t<T> & data,
        const I n_row,
        const I n_col,
        py::array_t<T> & norms)
{
    auto py_data = data.unchecked();
    auto py_norms = norms.mutable_unchecked();
    const T *_data = py_data.data();
    T *_norms = py_norms.mutable_data();

    return column_norms_2d<I, T>(
        _data, data.size(),
        n_row,
        n_col,
        _norms, norms.size());
}

PYBIND11_MODULE(multivector, m) {
    m.doc() = R"pbdoc(
    Pybind11 bindings for multivector.h

    Methods
    -------
    block_gauss_seidel
    block_residual_norms
    column_norms_2d
    )pbdoc";

    py::options options;
    options.disable_function_signatures();

    m.def("block_gauss_seidel", &_block_gauss_seidel<int32_t, float>,
          py::arg("n_row"), py::arg("Ap").noconvert(),
          py::arg("Aj").noconvert(), py::arg("Ax").noconvert(),
          py::arg("x").noconvert(), py::arg("b").noconvert(),
          py::arg("active").noconvert(), py::arg("n_col"),
          py::arg("sweep"));
    m.def("block_gauss_seidel", &_block_gauss_seidel<int32_t, double>,
          py::arg("n_row"), py::arg("Ap").noconvert(),
          py::arg("Aj").noconvert(), py::arg("Ax").noconvert(),
          py::arg("x").noconvert(), py::arg("b").noconvert(),
          py::arg("active").noconvert(), py::arg("n_col"),
          py::arg("sweep"));
    m.def("block_gauss_seidel", &_block_gauss_seidel<int64_t, float>,
          py::arg("n_row"), py::arg("Ap").noconvert(),
          py::arg("Aj").noconvert(), py::arg("Ax").noconvert(),
          py::arg("x").noconvert(), py::arg("b").noconvert(),
          py::arg("active").noconvert(), py::arg("n_col"),
          py::arg("sweep"));
    m.def("block_gauss_seidel", &_block_gauss_seidel<int64_t, double>,
          py::arg("n_row"), py::arg("Ap").noconvert(),
          py::arg("Aj").noconvert(), py::arg("Ax").noconvert(),
          py::arg("x").noconvert(), py::arg("b").noconvert(),
          py::arg("active").noconvert(), py::arg("n_col"),
          py::arg("sweep"),
R"pbdoc(
Run one Gauss-Seidel sweep simultaneously on several right-hand sides.

The CSR matrix is shared by every column of the column ordered arrays x and
b.  Only the columns listed in active are updated; the sweep is sequential
over matrix rows (forward when sweep is 0, backward when it is 1).
)pbdoc");

    m.def("block_residual_norms", &_block_residual_norms<int32_t, float>,
          py::arg("n_row"), py::arg("Ap").noconvert(),
          py::arg("Aj").noconvert(), py::arg("Ax").noconvert(),
          py::arg("x").noconvert(), py::arg("b").noconvert(),
          py::arg("active").noconvert(), py::arg("n_col"),
          py::arg("norms").noconvert());
    m.def("block_residual_norms", &_block_residual_norms<int32_t, double>,
          py::arg("n_row"), py::arg("Ap").noconvert(),
          py::arg("Aj").noconvert(), py::arg("Ax").noconvert(),
          py::arg("x").noconvert(), py::arg("b").noconvert(),
          py::arg("active").noconvert(), py::arg("n_col"),
          py::arg("norms").noconvert());
    m.def("block_residual_norms", &_block_residual_norms<int64_t, float>,
          py::arg("n_row"), py::arg("Ap").noconvert(),
          py::arg("Aj").noconvert(), py::arg("Ax").noconvert(),
          py::arg("x").noconvert(), py::arg("b").noconvert(),
          py::arg("active").noconvert(), py::arg("n_col"),
          py::arg("norms").noconvert());
    m.def("block_residual_norms", &_block_residual_norms<int64_t, double>,
          py::arg("n_row"), py::arg("Ap").noconvert(),
          py::arg("Aj").noconvert(), py::arg("Ax").noconvert(),
          py::arg("x").noconvert(), py::arg("b").noconvert(),
          py::arg("active").noconvert(), py::arg("n_col"),
          py::arg("norms").noconvert(),
R"pbdoc(
Compute ||b[:, j] - A x[:, j]||_2 for each active column j.

The residual is accumulated row by row without forming it explicitly.
)pbdoc");

    m.def("column_norms_2d", &_column_norms_2d<int32_t, float>,
          py::arg("data").noconvert(), py::arg("n_row"),
          py::arg("n_col"), py::arg("norms").noconvert());
    m.def("column_norms_2d", &_column_norms_2d<int32_t, double>,
          py::arg("data").noconvert(), py::arg("n_row"),
          py::arg("n_col"), py::arg("norms").noconvert());
    m.def("column_norms_2d", &_column_norms_2d<int64_t, float>,
          py::arg("data").noconvert(), py::arg("n_row"),
          py::arg("n_col"), py::arg("norms").noconvert());
    m.def("column_norms_2d", &_column_norms_2d<int64_t, double>,
          py::arg("data").noconvert(), py::arg("n_row"),
          py::arg("n_col"), py::arg("norms").noconvert(),
R"pbdoc(
Return the 2-norm of every column of a column ordered 2-D array.
)pbdoc");
}
