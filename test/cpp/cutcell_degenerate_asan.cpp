#include "mfem.hpp"

#include <cmath>
#include <iostream>
#include <stdexcept>

using namespace mfem;

namespace
{

struct AffineMap
{
   double a00 = 1.15;
   double a01 = 0.35;
   double a10 = -0.25;
   double a11 = 0.90;
   double cx = 1.0;
   double cy = 1.0;

   void Apply(double ux, double uy, double &x, double &y) const
   {
      x = cx + a00 * ux + a01 * uy;
      y = cy + a10 * ux + a11 * uy;
   }

   void Inverse(double x, double y, double &ux, double &uy) const
   {
      const double dx = x - cx;
      const double dy = y - cy;
      const double det = a00 * a11 - a01 * a10;
      ux = (a11 * dx - a01 * dy) / det;
      uy = (-a10 * dx + a00 * dy) / det;
   }

   double SecondColumnNorm() const
   {
      return std::sqrt(a01 * a01 + a11 * a11);
   }

   double Determinant() const
   {
      return std::abs(a00 * a11 - a01 * a10);
   }
};

Mesh MakeCornerCell()
{
   Mesh mesh(2, 4, 1, 0, 2);
   mesh.AddVertex(0.0, 0.0);
   mesh.AddVertex(1.0, 0.0);
   mesh.AddVertex(1.0, 1.0);
   mesh.AddVertex(0.0, 1.0);
   mesh.AddQuad(0, 1, 2, 3);
   mesh.FinalizeQuadMesh(1, 0, true);
   return mesh;
}

Mesh MakeAffineGrid(int nx, int ny, const AffineMap &map)
{
   const int vx = nx + 1;
   const int vy = ny + 1;
   Mesh mesh(2, vx * vy, nx * ny, 0, 2);

   for (int j = 0; j < vy; ++j)
   {
      const double uy = -1.0 + 2.0 * j / ny;
      for (int i = 0; i < vx; ++i)
      {
         const double ux = -1.0 + 2.0 * i / nx;
         double x, y;
         map.Apply(ux, uy, x, y);
         mesh.AddVertex(x, y);
      }
   }

   for (int j = 0; j < ny; ++j)
   {
      for (int i = 0; i < nx; ++i)
      {
         const int lower_left = j * vx + i;
         const int lower_right = lower_left + 1;
         const int upper_right = lower_right + vx;
         const int upper_left = lower_left + vx;
         mesh.AddQuad(lower_left, lower_right, upper_right, upper_left);
      }
   }

   mesh.FinalizeQuadMesh(1, 0, true);
   return mesh;
}

double SurfaceArea(Mesh &mesh, MomentFittingIntRules &rules)
{
   double area = 0.0;
   for (int element = 0; element < mesh.GetNE(); ++element)
   {
      ElementTransformation *transform = mesh.GetElementTransformation(element);
      IntegrationRule surface_rule;
      rules.GetSurfaceIntegrationRule(*transform, surface_rule);
      Vector surface_weights;
      rules.GetSurfaceWeights(*transform, surface_rule, surface_weights);

      for (int point = 0; point < surface_rule.GetNPoints(); ++point)
      {
         const IntegrationPoint &ip = surface_rule.IntPoint(point);
         transform->SetIntPoint(&ip);
         const double weight = ip.weight * surface_weights(point) *
                               transform->Weight();
         area += weight;
      }
   }
   return area;
}

double Volume(Mesh &mesh, MomentFittingIntRules &rules)
{
   double volume = 0.0;
   for (int element = 0; element < mesh.GetNE(); ++element)
   {
      ElementTransformation *transform = mesh.GetElementTransformation(element);
      IntegrationRule volume_rule;
      rules.GetVolumeIntegrationRule(*transform, volume_rule);
      for (int point = 0; point < volume_rule.GetNPoints(); ++point)
      {
         const IntegrationPoint &ip = volume_rule.IntPoint(point);
         transform->SetIntPoint(&ip);
         volume += ip.weight * transform->Weight();
      }
   }
   return volume;
}

void Check(bool condition, const std::string &message)
{
   if (!condition)
   {
      throw std::runtime_error(message);
   }
}

} // namespace

int main()
{
   try
   {
      Mesh touch_mesh = MakeCornerCell();
      FunctionCoefficient touch_level(
          [](const Vector &x) { return x(0) + x(1); });
      MomentFittingIntRules touch_surface_rules(2, touch_level, 2);
      MomentFittingIntRules touch_volume_rules(2, touch_level, 2);
      const double touch_area = SurfaceArea(touch_mesh, touch_surface_rules);
      const double touch_volume = Volume(touch_mesh, touch_volume_rules);
      std::cout << "VERTEX_TOUCH area=" << touch_area
                << " volume=" << touch_volume << '\n';
      Check(std::isfinite(touch_area) && std::abs(touch_area) < 1.0e-10,
            "vertex-only touch must produce an empty surface contribution");
      Check(std::isfinite(touch_volume) && std::abs(touch_volume - 1.0) < 1.0e-10,
            "vertex-only touch must preserve the full positive cell volume");

      const AffineMap map;
      const double half_width = 1.0e-5;
      Mesh strip_mesh = MakeAffineGrid(8, 8, map);
      FunctionCoefficient strip_level([&](const Vector &x) {
         double ux, uy;
         map.Inverse(x(0), x(1), ux, uy);
         return half_width * half_width - ux * ux;
      });
      MomentFittingIntRules strip_surface_rules(3, strip_level, 3);
      MomentFittingIntRules strip_volume_rules(3, strip_level, 3);
      const double strip_area = SurfaceArea(strip_mesh, strip_surface_rules);
      const double strip_volume = Volume(strip_mesh, strip_volume_rules);
      const double expected_area = 4.0 * map.SecondColumnNorm();
      const double expected_volume =
          4.0 * half_width * map.Determinant();
      std::cout << "AFFINE_THIN_STRIP area=" << strip_area
                << " expected_area=" << expected_area
                << " volume=" << strip_volume
                << " expected_volume=" << expected_volume << '\n';
      Check(std::isfinite(strip_area) && std::isfinite(strip_volume),
            "thin affine cut produced non-finite integrals");
      Check(std::abs(strip_area - expected_area) <= 5.0e-2 * expected_area,
            "thin affine strip area exceeds tolerance");
      Check(std::abs(strip_volume - expected_volume) <= 5.0e-2 * expected_volume,
            "thin affine strip volume exceeds tolerance");

      std::cout << "CUTCELL_ASAN_OK\n";
      return 0;
   }
   catch (const std::exception &error)
   {
      std::cerr << "CUTCELL_ASAN_FAIL: " << error.what() << '\n';
      return 1;
   }
}
