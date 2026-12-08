// Bindings for the budgeted directional restriction truncation in
// channel_air.h.  Written to match the style of the generated *_bind.cpp
// files while exposing only the integer/floating index/value combinations
// used by PyAMG's sparse arrays.

#include <pybind11/pybind11.h>
#include <pybind11/numpy.h>

#include "channel_air.h"

namespace py = pybind11;

template<class I>
I _budgeted_restriction_pass1(
        py::array_t<I> &Tp,
        const py::array_t<I> &Rp,
        const py::array_t<I> &Rj,
        const py::array_t<I> &Cpts,
        const I row_budget)
{
    auto py_Tp = Tp.mutable_unchecked();
    auto py_Rp = Rp.unchecked();
    auto py_Rj = Rj.unchecked();
    auto py_Cpts = Cpts.unchecked();
    I *_Tp = py_Tp.mutable_data();
    const I *_Rp = py_Rp.data();
    const I *_Rj = py_Rj.data();
    const I *_Cpts = py_Cpts.data();

    return budgeted_restriction_pass1<I>(
        _Tp, static_cast<int>(Tp.shape(0)),
        _Rp, static_cast<int>(Rp.shape(0)),
        _Rj, static_cast<int>(Rj.shape(0)),
        _Cpts, static_cast<int>(Cpts.shape(0)),
        row_budget);
}

template<class I, class T>
I _budgeted_restriction_pass2(
        const py::array_t<I> &Tp,
        py::array_t<I> &Tj,
        py::array_t<T> &Tx,
        const py::array_t<I> &Rp,
        const py::array_t<I> &Rj,
        const py::array_t<T> &Rx,
        const py::array_t<I> &Cpts,
        const I row_budget)
{
    auto py_Tp = Tp.unchecked();
    auto py_Tj = Tj.mutable_unchecked();
    auto py_Tx = Tx.mutable_unchecked();
    auto py_Rp = Rp.unchecked();
    auto py_Rj = Rj.unchecked();
    auto py_Rx = Rx.unchecked();
    auto py_Cpts = Cpts.unchecked();

    const I *_Tp = py_Tp.data();
    I *_Tj = py_Tj.mutable_data();
    T *_Tx = py_Tx.mutable_data();
    const I *_Rp = py_Rp.data();
    const I *_Rj = py_Rj.data();
    const T *_Rx = py_Rx.data();
    const I *_Cpts = py_Cpts.data();

    I truncated = 0;
    I status = budgeted_restriction_pass2<I, T>(
        const_cast<I *>(_Tp), static_cast<int>(Tp.shape(0)),
        _Tj, static_cast<int>(Tj.shape(0)),
        _Tx, static_cast<int>(Tx.shape(0)),
        _Rp, static_cast<int>(Rp.shape(0)),
        _Rj, static_cast<int>(Rj.shape(0)),
        _Rx, static_cast<int>(Rx.shape(0)),
        _Cpts, static_cast<int>(Cpts.shape(0)),
        row_budget, &truncated);
    if (status != CHANNEL_AIR_OK) {
        throw std::runtime_error(
            "budgeted restriction truncation received invalid CSR arrays");
    }
    return truncated;
}

PYBIND11_MODULE(channel_air, m) {
    m.doc() = "Native kernels for budgeted directional AIR";

    m.def("budgeted_restriction_pass1",
          &_budgeted_restriction_pass1<int>,
          py::arg("Tp").noconvert(), py::arg("Rp").noconvert(),
          py::arg("Rj").noconvert(), py::arg("Cpts").noconvert(),
          py::arg("row_budget"),
          R"pbdoc(
        Count the truncated CSR row pointer for a budgeted restriction.

        Returns 0 on success and a nonzero status on invalid input.
        )pbdoc");
    m.def("budgeted_restriction_pass1",
          &_budgeted_restriction_pass1<int64_t>,
          py::arg("Tp").noconvert(), py::arg("Rp").noconvert(),
          py::arg("Rj").noconvert(), py::arg("Cpts").noconvert(),
          py::arg("row_budget"));

    m.def("budgeted_restriction_pass2",
          &_budgeted_restriction_pass2<int, float>,
          py::arg("Tp").noconvert(), py::arg("Tj").noconvert(),
          py::arg("Tx").noconvert(), py::arg("Rp").noconvert(),
          py::arg("Rj").noconvert(), py::arg("Rx").noconvert(),
          py::arg("Cpts").noconvert(),
          py::arg("row_budget"),
          R"pbdoc(
        Fill the truncated CSR indices and data for a budgeted restriction.

        Returns the number of rows that were shortened.
        )pbdoc");
    m.def("budgeted_restriction_pass2",
          &_budgeted_restriction_pass2<int, double>,
          py::arg("Tp").noconvert(), py::arg("Tj").noconvert(),
          py::arg("Tx").noconvert(), py::arg("Rp").noconvert(),
          py::arg("Rj").noconvert(), py::arg("Rx").noconvert(),
          py::arg("Cpts").noconvert(),
          py::arg("row_budget"));
    m.def("budgeted_restriction_pass2",
          &_budgeted_restriction_pass2<int64_t, float>,
          py::arg("Tp").noconvert(), py::arg("Tj").noconvert(),
          py::arg("Tx").noconvert(), py::arg("Rp").noconvert(),
          py::arg("Rj").noconvert(), py::arg("Rx").noconvert(),
          py::arg("Cpts").noconvert(),
          py::arg("row_budget"));
    m.def("budgeted_restriction_pass2",
          &_budgeted_restriction_pass2<int64_t, double>,
          py::arg("Tp").noconvert(), py::arg("Tj").noconvert(),
          py::arg("Tx").noconvert(), py::arg("Rp").noconvert(),
          py::arg("Rj").noconvert(), py::arg("Rx").noconvert(),
          py::arg("Cpts").noconvert(),
          py::arg("row_budget"));
}
