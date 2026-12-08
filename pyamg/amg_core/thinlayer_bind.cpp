// Pybind11 bindings for the native thin-layer diffusion kernels.
#include <pybind11/pybind11.h>
#include <pybind11/numpy.h>

#include "thinlayer.h"

#include <map>
#include <utility>

namespace py = pybind11;
using namespace pyamg_thinlayer;

namespace {

Tensor22 to_tensor(py::array_t<double> arr) {
  auto a = arr.unchecked<2>();
  if (a.shape(0) != 2 || a.shape(1) != 2) {
    throw std::runtime_error("conductivity tensor must be 2x2");
  }
  return Tensor22{a(0, 0), a(0, 1), a(1, 1)};
}

}  // namespace

// Assemble the global CSR diffusion matrix from pre-clipped sub-triangles.
// Geometry handling lives in Python; this routine only sees numeric arrays
// and never allocates a dense operator.
py::object assemble_subtriangles(py::array_t<int> nodes,
                                 py::array_t<double> coords,
                                 py::array_t<int> region,
                                 py::array_t<double> k_host,
                                 py::array_t<double> k_band, int ndof) {
  auto node_view = nodes.unchecked<2>();
  auto coord_view = coords.unchecked<3>();
  auto region_view = region.unchecked<1>();
  const Tensor22 host = to_tensor(k_host);
  const Tensor22 band = to_tensor(k_band);
  if (node_view.shape(1) != 3 || coord_view.shape(1) != 3 ||
      coord_view.shape(2) != 2) {
    throw std::runtime_error("bad sub-triangle array shape");
  }
  const py::ssize_t nsub = node_view.shape(0);
  std::vector<Entry> entries;
  entries.reserve(static_cast<std::size_t>(nsub) * 9);
  for (py::ssize_t e = 0; e < nsub; ++e) {
    int tri[3];
    double points[3][2];
    for (int a = 0; a < 3; ++a) {
      tri[a] = node_view(e, a);
      points[a][0] = coord_view(e, a, 0);
      points[a][1] = coord_view(e, a, 1);
    }
    const Tensor22 &k = region_view(e) == 1 ? band : host;
    triangle_stiffness(points, k, tri, entries);
  }
  CSRMatrix mat = build_csr(ndof, std::move(entries));

  // Sum duplicate (row, col) entries from shared nodes before handing the
  // matrix back to SciPy.
  std::vector<py::ssize_t> rows;
  std::vector<py::ssize_t> cols;
  std::vector<double> vals;
  rows.reserve(mat.indices.size());
  cols.reserve(mat.indices.size());
  vals.reserve(mat.data.size());
  for (int i = 0; i < mat.n; ++i) {
    std::map<int, double> merged;
    for (int q = mat.indptr[i]; q < mat.indptr[i + 1]; ++q) {
      merged[mat.indices[static_cast<std::size_t>(q)]] +=
          mat.data[static_cast<std::size_t>(q)];
    }
    for (const auto &kv : merged) {
      rows.push_back(i);
      cols.push_back(kv.first);
      vals.push_back(kv.second);
    }
  }
  py::array_t<py::ssize_t> row_arr(
      static_cast<py::ssize_t>(rows.size()));
  py::array_t<py::ssize_t> col_arr(
      static_cast<py::ssize_t>(cols.size()));
  py::array_t<double> val_arr(static_cast<py::ssize_t>(vals.size()));
  std::copy(rows.begin(), rows.end(), row_arr.mutable_data());
  std::copy(cols.begin(), cols.end(), col_arr.mutable_data());
  std::copy(vals.begin(), vals.end(), val_arr.mutable_data());

  py::module_ scipy = py::module_::import("scipy.sparse");
  py::object coo = scipy.attr("coo_matrix")(
      py::make_tuple(val_arr, py::make_tuple(row_arr, col_arr)),
      py::make_tuple(ndof, ndof));
  return coo.attr("tocsr")();
}

// Scipy-free variant: return the summed operator as native COO arrays so an
// AddressSanitizer driver never has to load SciPy's allocator into the
// instrumented process.
py::tuple assemble_subtriangles_coo(py::array_t<int> nodes,
                                    py::array_t<double> coords,
                                    py::array_t<int> region,
                                    py::array_t<double> k_host,
                                    py::array_t<double> k_band, int ndof) {
  auto node_view = nodes.unchecked<2>();
  auto coord_view = coords.unchecked<3>();
  auto region_view = region.unchecked<1>();
  const Tensor22 host = to_tensor(k_host);
  const Tensor22 band = to_tensor(k_band);
  const py::ssize_t nsub = node_view.shape(0);
  std::vector<Entry> entries;
  entries.reserve(static_cast<std::size_t>(nsub) * 9);
  for (py::ssize_t e = 0; e < nsub; ++e) {
    int tri[3];
    double points[3][2];
    for (int a = 0; a < 3; ++a) {
      tri[a] = node_view(e, a);
      points[a][0] = coord_view(e, a, 0);
      points[a][1] = coord_view(e, a, 1);
    }
    const Tensor22 &k = region_view(e) == 1 ? band : host;
    triangle_stiffness(points, k, tri, entries);
  }

  // Sum duplicates with a per-row ordered map, then emit flat COO arrays.
  std::vector<py::ssize_t> rows, cols;
  std::vector<double> vals;
  std::vector<int> count(static_cast<std::size_t>(ndof) + 1, 0);
  for (const Entry &e : entries) {
    ++count[static_cast<std::size_t>(e.row) + 1];
  }
  std::vector<std::map<int, double>> merged(static_cast<std::size_t>(ndof));
  for (const Entry &e : entries) {
    merged[static_cast<std::size_t>(e.row)][e.col] += e.value;
  }
  for (int i = 0; i < ndof; ++i) {
    count[static_cast<std::size_t>(i + 1)] +=
        count[static_cast<std::size_t>(i)];
  }
  for (int i = 0; i < ndof; ++i) {
    for (const auto &kv : merged[static_cast<std::size_t>(i)]) {
      rows.push_back(i);
      cols.push_back(kv.first);
      vals.push_back(kv.second);
    }
  }
  py::array_t<py::ssize_t> row_arr(
      static_cast<py::ssize_t>(rows.size()));
  py::array_t<py::ssize_t> col_arr(
      static_cast<py::ssize_t>(cols.size()));
  py::array_t<double> val_arr(static_cast<py::ssize_t>(vals.size()));
  std::copy(rows.begin(), rows.end(), row_arr.mutable_data());
  std::copy(cols.begin(), cols.end(), col_arr.mutable_data());
  std::copy(vals.begin(), vals.end(), val_arr.mutable_data());
  return py::make_tuple(row_arr, col_arr, val_arr);
}

// Solve directly from raw CSR arrays without touching a SciPy object.
py::tuple pcg_solve_raw(py::array_t<int> indptr, py::array_t<int> indices,
                        py::array_t<double> data, py::array_t<double> rhs,
                        double tol, py::ssize_t maxiter) {
  auto ptr_v = indptr.unchecked<1>();
  auto idx_v = indices.unchecked<1>();
  auto data_v = data.unchecked<1>();
  auto b_v = rhs.unchecked<1>();
  CSRMatrix mat;
  mat.n = static_cast<int>(ptr_v.shape(0) - 1);
  mat.indptr.resize(static_cast<std::size_t>(ptr_v.shape(0)));
  for (py::ssize_t i = 0; i < ptr_v.shape(0); ++i) {
    mat.indptr[static_cast<std::size_t>(i)] = ptr_v(i);
  }
  mat.indices.resize(static_cast<std::size_t>(idx_v.shape(0)));
  mat.data.resize(static_cast<std::size_t>(data_v.shape(0)));
  for (py::ssize_t i = 0; i < idx_v.shape(0); ++i) {
    mat.indices[static_cast<std::size_t>(i)] = idx_v(i);
    mat.data[static_cast<std::size_t>(i)] = data_v(i);
  }
  std::vector<double> b(static_cast<std::size_t>(b_v.shape(0)));
  for (py::ssize_t i = 0; i < b_v.shape(0); ++i) {
    b[static_cast<std::size_t>(i)] = b_v(i);
  }
  PCGResult result =
      pyamg_thinlayer::pcg_solve(mat, b, tol, static_cast<int>(maxiter));
  py::array_t<double> x(static_cast<py::ssize_t>(result.x.size()));
  std::copy(result.x.begin(), result.x.end(), x.mutable_data());
  py::dict info;
  info["iterations"] = result.iterations;
  info["residual"] = result.residual;
  return py::make_tuple(x, info);
}

// Jacobi-preconditioned CG against a SciPy CSR matrix, using native CSR
// arrays copied into contiguous, RAII-managed buffers.
py::tuple pcg_solve_bind(py::object scipy_csr, py::array_t<double> rhs,
                         double tol, py::ssize_t maxiter) {
  py::array_t<double> data =
      scipy_csr.attr("data").cast<py::array_t<double>>();
  py::array_t<int> indices =
      scipy_csr.attr("indices").cast<py::array_t<int>>();
  py::array_t<int> indptr =
      scipy_csr.attr("indptr").cast<py::array_t<int>>();
  auto data_v = data.unchecked<1>();
  auto idx_v = indices.unchecked<1>();
  auto ptr_v = indptr.unchecked<1>();
  auto b_v = rhs.unchecked<1>();

  CSRMatrix mat;
  mat.n = static_cast<int>(ptr_v.shape(0) - 1);
  mat.indptr.resize(static_cast<std::size_t>(ptr_v.shape(0)));
  for (py::ssize_t i = 0; i < ptr_v.shape(0); ++i) {
    mat.indptr[static_cast<std::size_t>(i)] = ptr_v(i);
  }
  mat.indices.resize(static_cast<std::size_t>(idx_v.shape(0)));
  mat.data.resize(static_cast<std::size_t>(data_v.shape(0)));
  for (py::ssize_t i = 0; i < idx_v.shape(0); ++i) {
    mat.indices[static_cast<std::size_t>(i)] = idx_v(i);
    mat.data[static_cast<std::size_t>(i)] = data_v(i);
  }
  std::vector<double> b(static_cast<std::size_t>(b_v.shape(0)));
  for (py::ssize_t i = 0; i < b_v.shape(0); ++i) {
    b[static_cast<std::size_t>(i)] = b_v(i);
  }
  PCGResult result =
      pyamg_thinlayer::pcg_solve(mat, b, tol, static_cast<int>(maxiter));
  py::array_t<double> x(static_cast<py::ssize_t>(result.x.size()));
  std::copy(result.x.begin(), result.x.end(), x.mutable_data());
  py::dict info;
  info["iterations"] = result.iterations;
  info["residual"] = result.residual;
  return py::make_tuple(x, info);
}

// One-sided normal flux density -n . K grad T on a single triangle given its
// nodal temperatures, coordinates, tensor and unit normal.
double triangle_normal_flux(py::array_t<double> coords,
                            py::array_t<double> temps,
                            py::array_t<double> k,
                            py::array_t<double> normal) {
  auto c = coords.unchecked<2>();
  auto t = temps.unchecked<1>();
  auto kk = k.unchecked<2>();
  auto nrm = normal.unchecked<1>();
  const double area2 =
      (c(1, 0) - c(0, 0)) * (c(2, 1) - c(0, 1)) -
      (c(1, 1) - c(0, 1)) * (c(2, 0) - c(0, 0));
  double grad[2];
  grad[0] = ((c(1, 1) - c(2, 1)) * t(0) +
             (c(2, 1) - c(0, 1)) * t(1) +
             (c(0, 1) - c(1, 1)) * t(2)) / area2;
  grad[1] = ((c(2, 0) - c(1, 0)) * t(0) +
             (c(0, 0) - c(2, 0)) * t(1) +
             (c(1, 0) - c(0, 0)) * t(2)) / area2;
  const double kg0 = kk(0, 0) * grad[0] + kk(0, 1) * grad[1];
  const double kg1 = kk(1, 0) * grad[0] + kk(1, 1) * grad[1];
  return -(nrm(0) * kg0 + nrm(1) * kg1);
}

// Repeated native solves in one call so AddressSanitizer observes the full
// allocate -> solve -> release cycle several times within one process.
py::array_t<double> repeated_solve(py::object scipy_csr,
                                   py::array_t<double> rhs, double tol,
                                   py::ssize_t maxiter,
                                   py::ssize_t repeats) {
  if (repeats < 1) {
    throw std::runtime_error("repeats must be positive");
  }
  std::vector<double> last;
  for (py::ssize_t r = 0; r < repeats; ++r) {
    py::tuple out = pcg_solve_bind(scipy_csr, rhs, tol, maxiter);
    py::array_t<double> x = out[0].cast<py::array_t<double>>();
    auto xv = x.unchecked<1>();
    last.assign(static_cast<std::size_t>(xv.shape(0)), 0.0);
    for (py::ssize_t i = 0; i < xv.shape(0); ++i) {
      last[static_cast<std::size_t>(i)] = xv(i);
    }
  }
  py::array_t<double> result(static_cast<py::ssize_t>(last.size()));
  std::copy(last.begin(), last.end(), result.mutable_data());
  return result;
}

PYBIND11_MODULE(thinlayer, m) {
  m.doc() = "Native cut-element assembly and preconditioned CG kernels";
  m.def("assemble_subtriangles", &assemble_subtriangles,
        py::arg("nodes"), py::arg("coords"), py::arg("region"),
        py::arg("k_host"), py::arg("k_band"), py::arg("ndof"));
  m.def("assemble_subtriangles_coo", &assemble_subtriangles_coo,
        py::arg("nodes"), py::arg("coords"), py::arg("region"),
        py::arg("k_host"), py::arg("k_band"), py::arg("ndof"));
  m.def("pcg_solve", &pcg_solve_bind,
        py::arg("A"), py::arg("b"), py::arg("tol"), py::arg("maxiter"));
  m.def("pcg_solve_raw", &pcg_solve_raw,
        py::arg("indptr"), py::arg("indices"), py::arg("data"),
        py::arg("b"), py::arg("tol"), py::arg("maxiter"));
  m.def("triangle_normal_flux", &triangle_normal_flux,
        py::arg("coords"), py::arg("temps"), py::arg("K"),
        py::arg("normal"));
  m.def("repeated_solve", &repeated_solve,
        py::arg("A"), py::arg("b"), py::arg("tol"),
        py::arg("maxiter"), py::arg("repeats"));
}
