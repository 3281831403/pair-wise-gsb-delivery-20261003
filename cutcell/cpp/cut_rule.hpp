#ifndef CUTCELL_CUT_RULE_HPP
#define CUTCELL_CUT_RULE_HPP

#include <algorithm>
#include <cmath>
#include <functional>
#include <stdexcept>
#include <string>
#include <vector>

namespace cutcell {

enum class CellKind { kInside, kOutside, kCut, kVertexTouch };

struct Point {
  double x = 0.0;
  double y = 0.0;
};

struct Segment {
  Point start;
  Point end;
};

struct CellResult {
  CellKind kind = CellKind::kOutside;
  std::vector<Point> polygon;
  std::vector<Segment> interface;
  double area = 0.0;
  std::string reason;
};

using LevelSetRule = std::function<double(const Point &)>;

inline bool SamePoint(const Point &a, const Point &b, double tol = 1e-14) {
  double scale = std::max({1.0, std::hypot(a.x, a.y), std::hypot(b.x, b.y)});
  return std::hypot(a.x - b.x, a.y - b.y) <= tol * scale;
}

inline double PolygonArea(const std::vector<Point> &polygon) {
  if (polygon.size() < 3) return 0.0;
  double twice_area = 0.0;
  for (size_t i = 0; i < polygon.size(); ++i) {
    const Point &a = polygon[i];
    const Point &b = polygon[(i + 1) % polygon.size()];
    twice_area += a.x * b.y - a.y * b.x;
  }
  return 0.5 * std::fabs(twice_area);
}

inline std::vector<Point> UniqueVertices(std::vector<Point> points,
                                         double tol = 1e-14) {
  if (points.empty()) return points;
  std::vector<Point> kept;
  kept.push_back(points.front());
  for (size_t i = 1; i < points.size(); ++i) {
    if (!SamePoint(points[i], kept.back(), tol)) kept.push_back(points[i]);
  }
  if (kept.size() > 1 && SamePoint(kept.front(), kept.back(), tol)) {
    kept.pop_back();
  }
  return kept;
}

// Mirrors cutcell/geometry.py: a strict edge sign change is required for a
// genuine cut.  Zero-only corner contact is reported as an empty vertex touch.
inline CellResult CutCell(int cell_id, const std::vector<Point> &vertices,
                          const LevelSetRule &rule) {
  CellResult result;
  std::vector<double> values;
  values.reserve(vertices.size());
  int positive = 0;
  int negative = 0;
  for (const Point &vertex : vertices) {
    double value = rule(vertex);
    values.push_back(value);
    if (value > 0.0) ++positive;
    if (value < 0.0) ++negative;
  }

  if (positive == 0 && negative == static_cast<int>(vertices.size())) {
    result.kind = CellKind::kOutside;
    result.reason = "all corner values are negative";
    return result;
  }
  if (negative == 0 && positive == static_cast<int>(vertices.size())) {
    result.kind = CellKind::kInside;
    result.polygon = vertices;
    result.area = PolygonArea(vertices);
    return result;
  }

  std::vector<Point> inside;
  std::vector<Point> crossings;
  bool strict_cross = false;
  size_t count = vertices.size();

  for (size_t i = 0; i < count; ++i) {
    size_t j = (i + 1) % count;
    Point a = vertices[i];
    Point b = vertices[j];
    double va = values[i];
    double vb = values[j];
    bool a_inside = va >= 0.0;
    bool b_inside = vb >= 0.0;

    if (a_inside) inside.push_back(a);
    if (va == 0.0) crossings.push_back(a);

    if (va * vb < 0.0) {
      strict_cross = true;
      double weight = va / (va - vb);
      Point hit{a.x + weight * (b.x - a.x),
                a.y + weight * (b.y - a.y)};
      crossings.push_back(hit);
      inside.push_back(hit);
    }
  }

  if (!strict_cross) {
    result.kind = CellKind::kVertexTouch;
    result.reason =
        "level set touches a vertex or edge only; no edge strictly crosses "
        "zero, so the contribution is empty by construction";
    return result;
  }

  result.polygon = UniqueVertices(inside);
  if (result.polygon.size() < 3) {
    result.polygon.clear();
    result.kind = CellKind::kVertexTouch;
    result.reason = "clipped polygon collapsed to a point or segment";
    return result;
  }

  std::vector<Point> unique_crossings = UniqueVertices(crossings);
  for (size_t i = 1; i < unique_crossings.size(); ++i) {
    result.interface.push_back(
        Segment{unique_crossings[i - 1], unique_crossings[i]});
  }
  result.kind = CellKind::kCut;
  result.area = PolygonArea(result.polygon);
  return result;
}

}  // namespace cutcell

#endif
