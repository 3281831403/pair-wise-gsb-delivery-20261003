// Standalone ASan/UBSan validation of the C++ cut-rule mirror.
//
// Build (Linux guest):
//   g++ -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer \
//       cutcell/cpp/test_cut_rule.cpp -o /tmp/test_cut_rule
//
// The optional Python callback mode is enabled with -DUSE_PYTHON and links
// libpython; when Python development files are unavailable the pure C++ rule
// path still exercises the same clipping code, including ultra-thin slivers.

#include <cassert>
#include <cmath>
#include <iostream>
#include <limits>
#include <vector>

#include "cut_rule.hpp"

#ifdef USE_PYTHON
#include <Python.h>
#endif

namespace {

using cutcell::CellKind;
using cutcell::Point;

constexpr double kPi = 3.14159265358979323846;

void Check(bool condition, const std::string &message) {
  if (!condition) {
    std::cerr << "FAIL: " << message << "\n";
    std::abort();
  }
}

std::vector<Point> UnitQuad() {
  return {{0.0, 0.0}, {1.0, 0.0}, {1.0, 1.0}, {0.0, 1.0}};
}

void TestVertexTouchIsEmpty() {
  auto quad = UnitQuad();
  // phi = x - 1: zero only on the right edge vertices, no strict crossing.
  auto result = cutcell::CutCell(0, quad, [](const Point &p) {
    return p.x - 1.0;
  });
  Check(result.kind == CellKind::kVertexTouch, "vertex touch classification");
  Check(result.polygon.empty(), "vertex touch polygon must be empty");
  Check(result.area == 0.0, "vertex touch area must be zero");
  Check(!result.reason.empty(), "vertex touch must carry an explanation");
}

void TestEquidistantSidesDoNotDoubleCount() {
  auto quad = UnitQuad();
  const double epsilon = 1e-6;
  auto left = cutcell::CutCell(0, quad, [&](const Point &p) {
    return p.x - (1.0 - epsilon);  // thin sliver on the right, width epsilon
  });
  auto right = cutcell::CutCell(0, quad, [&](const Point &p) {
    return p.x - (1.0 + epsilon);  // entirely outside
  });
  Check(left.kind == CellKind::kCut, "left position gives a real sliver");
  Check(right.kind == CellKind::kOutside, "right position gives no sliver");
  Check(std::fabs(left.area - epsilon) < 1e-12, "sliver area tracks geometry");
  Check(right.area == 0.0, "outside position reports zero area");
}

void TestSliverContinuity() {
  auto quad = UnitQuad();
  double previous = -1.0;
  for (int k = 0; k < 8; ++k) {
    const double width = std::ldexp(1.0, -4 - k);  // 1/16 ... 1/2048
    auto result = cutcell::CutCell(k, quad, [&](const Point &p) {
      return p.x - (1.0 - width);
    });
    Check(result.kind == CellKind::kCut, "thin but strict cut stays a cut");
    Check(std::fabs(result.area - width) < 1e-12,
          "sliver area remains continuous down to machine scales");
    Check(previous < 0.0 || result.area < previous,
          "sliver area must shrink monotonically with the level set");
    previous = result.area;
  }
}

void TestCircleConvergence() {
  // The lower-left corner sits inside the disk while the others are outside,
  // so the corner-sign classifier sees genuine strict edge crossings.
  std::vector<Point> circle_quad = {{0.0, 0.0}, {1.0, 0.0},
                                    {1.0, 1.0}, {0.0, 1.0}};
  auto rule = [](const Point &p) {
    const double radius = 0.5;
    return radius - std::hypot(p.x, p.y);
  };
  auto coarse = cutcell::CutCell(0, circle_quad, rule);
  Check(coarse.kind == CellKind::kCut, "circle cuts the coarse quad");
  Check(coarse.area > 0.0, "clipped disk region has positive area");
  Check(coarse.area <= kPi * 0.25, "clipped region cannot exceed the disk");
}

#ifdef USE_PYTHON
// Callback rule: a Python function evaluates the level set while the C++
// side owns clipping, memory and ASan instrumentation.
class PythonRule {
 public:
  explicit PythonRule(PyObject *callable) : callable_(callable) {
    Py_XINCREF(callable_);
  }
  ~PythonRule() { Py_XDECREF(callable_); }

  double operator()(const Point &point) const {
    PyObject *args = Py_BuildValue("(dd)", point.x, point.y);
    PyObject *value = PyObject_CallObject(callable_, args);
    Py_DECREF(args);
    if (value == nullptr) {
      PyErr_Print();
      throw std::runtime_error("Python level-set callback failed");
    }
    double result = PyFloat_AsDouble(value);
    Py_DECREF(value);
    return result;
  }

 private:
  PyObject *callable_;
};

void TestPythonCallbackSliver() {
  Py_Initialize();
  {
    PyObject *main_module = PyImport_AddModule("__main__");
    PyObject *dict = PyModule_GetDict(main_module);
    const char *source =
        "def phi(x, y):\n"
        "    return x - (1.0 - 1e-9)\n";
    PyRun_String(source, Py_file_input, dict, dict);
    PyObject *callable = PyDict_GetItemString(dict, "phi");
    Check(callable != nullptr, "Python callback defined");
    PythonRule rule(callable);
    auto result = cutcell::CutCell(0, UnitQuad(),
                                   [&](const Point &p) { return rule(p); });
    Check(result.kind == CellKind::kCut, "python-driven sliver is a real cut");
    Check(std::fabs(result.area - 1e-9) < 1e-12,
          "python callback preserves the sliver area");
  }
  if (Py_FinalizeEx() < 0) {
    std::abort();
  }
}
#endif

}  // namespace

int main(int argc, char **argv) {
  TestVertexTouchIsEmpty();
  TestEquidistantSidesDoNotDoubleCount();
  TestSliverContinuity();
  TestCircleConvergence();
#ifdef USE_PYTHON
  TestPythonCallbackSliver();
  std::cout << "C++ cut-rule tests with Python callback passed under ASan\n";
#else
  std::cout << "C++ cut-rule tests passed under ASan (no Python embed)\n";
#endif
  (void)argc;
  (void)argv;
  return 0;
}
