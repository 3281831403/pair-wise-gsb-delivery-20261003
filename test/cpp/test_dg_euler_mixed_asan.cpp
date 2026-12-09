// Native ASan/UBSan smoke test for the serial mixed-cell DG Euler path used
// by examples/dg_mixed.py and examples/dg_euler_mixed.py.
//
// It builds the same periodic 1-D mixed-resolution mesh as the Python
// verification (twelve cells, sizes jumping from 0.01 to 0.20; the LAST
// element has size 0.15 and differs from the previous 0.10 cell, and the
// periodic seam face connects it to element 0), projects the constant
// equilibrium and the steep density pulse, assembles the domain and
// interior-face DG Euler terms with the Rusanov flux, applies the operator
// several times (visiting the last mixed cell and its periodic face),
// checks finiteness, and then unwinds the whole MFEM object graph so ASan
// covers destruction/exit cleanup.
//
// Build/run through run_dg_euler_mixed_asan.sh, which links against the
// same MFEM headers/shared library as the prepared PyMFEM guest wheel.

#include "mfem.hpp"

#include <cmath>
#include <iostream>
#include <vector>

using namespace mfem;

namespace
{

constexpr int kNumCells = 12;
const double kWidths[kNumCells] = {
    0.20, 0.10, 0.05, 0.02, 0.01, 0.02,
    0.05, 0.10, 0.15, 0.05, 0.10, 0.15};
constexpr double kGamma = 1.4;

double PulseValue(double x)
{
    const double center = 0.385;
    const double width = 0.05;
    double d = std::fabs(x - center);
    d = std::min(d, 1.0 - d);  // periodic distance on [0, 1]
    return std::exp(-0.5 * (d / width) * (d / width));
}

}  // namespace

int main()
{
    int failures = 0;

    // Build the non-periodic line with explicit physical vertices.
    const int num_vertices = kNumCells + 1;
    Mesh orig(1, num_vertices, kNumCells, 0, 1);
    double x = 0.0;
    Vector first_coord(1);
    first_coord[0] = 0.0;
    orig.AddVertex(first_coord);
    std::vector<double> edges(num_vertices, 0.0);
    edges[0] = 0.0;
    for (int i = 0; i < kNumCells; ++i)
    {
        x += kWidths[i];
        edges[i + 1] = x;
        Vector coord(1);
        coord[0] = x;
        orig.AddVertex(coord);
        orig.AddSegment(i, i + 1, 1);
    }
    orig.FinalizeMesh();

    // Identify the two end vertices through one full period translation.
    std::vector<int> v2v(num_vertices);
    for (int i = 0; i < num_vertices - 1; ++i)
    {
        v2v[i] = i;
    }
    v2v[num_vertices - 1] = 0;
    Mesh mesh = Mesh::MakePeriodic(orig, v2v);

    const int last = mesh.GetNE() - 1;
    const double last_size = mesh.GetElementSize(last, 1);
    const double prev_size = mesh.GetElementSize(last - 1, 1);
    const bool last_distinct = std::fabs(last_size - prev_size) > 1.0e-12;
    std::cout << "DG_EULER_ASAN_MESH ne=" << mesh.GetNE()
              << " nfaces=" << mesh.GetNumFaces()
              << " last_element=" << last
              << " last_size=" << last_size
              << " prev_size=" << prev_size
              << " distinct=" << (last_distinct ? 1 : 0) << '\n';
    if (mesh.GetNE() != kNumCells || !last_distinct)
    {
        std::cerr << "DG_EULER_ASAN_FAIL: unexpected mixed mesh\n";
        return 2;
    }

    // Find the periodic seam face: it must be an interior face whose two
    // elements are the last cell and element 0.
    bool seam_covers_last = false;
    int seam_face = -1;
    for (int face = 0; face < mesh.GetNumFaces(); ++face)
    {
        int e1 = -1, e2 = -1;
        mesh.GetFaceElements(face, &e1, &e2);
        if ((e1 == last && e2 == 0) || (e1 == 0 && e2 == last))
        {
            seam_covers_last = true;
            seam_face = face;
        }
    }
    std::cout << "DG_EULER_ASAN_SEAM face=" << seam_face
              << " covers_last_cell=" << (seam_covers_last ? 1 : 0) << '\n';
    if (!seam_covers_last)
    {
        std::cerr << "DG_EULER_ASAN_FAIL: periodic seam does not touch last cell\n";
        return 3;
    }

    {
        DG_FECollection fec(2, 1);
        FiniteElementSpace vfes(&mesh, &fec, 3, Ordering::byNODES);

        // Steep pulse initial state with constant pressure/velocity.
        VectorFunctionCoefficient pulse_coeff(
            3, [](const Vector &coord, Vector &state) {
                const double rho_bg = 1.0;
                const double velocity = 0.5;
                const double pressure = 1.0;
                const double pulse = PulseValue(coord[0]);
                const double rho = rho_bg + 1.0 * pulse;
                state[0] = rho;
                state[1] = rho * velocity;
                state[2] = pressure / (kGamma - 1.0)
                           + 0.5 * rho * velocity * velocity;
            });

        GridFunction sol(&vfes);
        sol.ProjectCoefficient(pulse_coeff);

        EulerFlux euler_flux(1, kGamma);
        RusanovFlux numerical_flux(euler_flux);
        HyperbolicFormIntegrator integrator(numerical_flux, 1);

        NonlinearForm form(&vfes);
        form.AddDomainIntegrator(&integrator);
        form.AddInteriorFaceIntegrator(&integrator);
        form.UseExternalIntegrators();

        Vector rhs(vfes.GetTrueVSize());
        bool all_finite = true;
        for (int trial = 0; trial < 3; ++trial)
        {
            form.Mult(sol, rhs);
            for (int i = 0; i < rhs.Size(); ++i)
            {
                if (!std::isfinite(rhs(i)))
                {
                    all_finite = false;
                }
            }
        }

        // Inspect the last element's local DOFs explicitly.
        Array<int> last_vdofs;
        vfes.GetElementVDofs(last, last_vdofs);
        int last_dof_count = vfes.GetFE(last)->GetDof();
        bool last_block_finite = true;
        for (int i = 0; i < last_vdofs.Size(); ++i)
        {
            const int dof = last_vdofs[i];
            if (dof >= 0 && dof < rhs.Size() && !std::isfinite(rhs(dof)))
            {
                last_block_finite = false;
            }
        }
        double last_min_rho = 1.0e300;
        const double *sol_data = sol.GetData();
        for (int j = 0; j < last_dof_count; ++j)
        {
            const int rho_dof = last_vdofs[j];  // component 0 block first
            last_min_rho = std::min(last_min_rho, sol_data[rho_dof]);
        }

        std::cout << "DG_EULER_ASAN_OPERATOR rhs_size=" << rhs.Size()
                  << " last_vdofs=" << last_vdofs.Size()
                  << " last_dof=" << last_dof_count
                  << " rhs_finite=" << (all_finite ? 1 : 0)
                  << " last_block_finite=" << (last_block_finite ? 1 : 0)
                  << " last_min_rho=" << last_min_rho << '\n';
        if (!all_finite || !last_block_finite || last_vdofs.Size() != 3 * last_dof_count
            || last_min_rho <= 0.0)
        {
            std::cerr << "DG_EULER_ASAN_FAIL: operator/last-cell check failed\n";
            ++failures;
        }

        // Explicit face transformation walk over every face, including the
        // seam and the two faces incident to the last cell.
        for (int face = 0; face < mesh.GetNumFaces(); ++face)
        {
            FaceElementTransformations *ftr =
                mesh.GetFaceElementTransformations(face);
            if (ftr == nullptr)
            {
                std::cerr << "DG_EULER_ASAN_FAIL: null face transform " << face << '\n';
                ++failures;
            }
        }

        std::cout << "DG_EULER_ASAN_OBJECTS_DESTRUCTED\n";
    }

    if (failures != 0)
    {
        std::cerr << "DG_EULER_ASAN_RESULT fail=" << failures << '\n';
        return 4;
    }
    std::cout << "DG_EULER_ASAN_CLEANUP_OK\n";
    return 0;
}
