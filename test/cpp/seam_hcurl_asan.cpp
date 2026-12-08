// ASan/UBSan lifecycle check for the coarse/fine tangential seam H(curl) case.
//
// This native harness exercises the same serial MFEM 4.10 solve path as
// examples/seam_hcurl.py on data/seam_hcurl.mesh.  All MFEM objects are
// owned by stack scopes and destroyed when run_case() returns, so Address
// Sanitizer checks both the solve and the release path.

#include <cmath>
#include <iostream>
#include <string>

#include "mfem.hpp"

using namespace mfem;

namespace {

constexpr double kLengthX = 2.0;
constexpr double kHeightY = 1.0;
constexpr double kCurlAmplitude = 0.35;
constexpr double kConstantX = 0.60;
constexpr double kConstantY = 0.25;
constexpr double kGradientAmplitude = 0.12;

double Kx() { return M_PI / kLengthX; }
double Ky() { return M_PI / kHeightY; }

void ExactE(const Vector& x, Vector& E) {
    const double x0 = x[0];
    const double x1 = x[1];
    E.SetSize(2);
    E[0] = kConstantX
           + kGradientAmplitude * Kx() * std::cos(Kx() * x0)
                 * std::cos(Ky() * x1);
    E[1] = kConstantY
           - kGradientAmplitude * Ky() * std::sin(Kx() * x0)
                 * std::sin(Ky() * x1)
           - (kCurlAmplitude / Kx()) * std::cos(Kx() * x0)
                 * (kHeightY - x1);
}

void ExactCurl(const Vector& x, Vector& curlE) {
    curlE.SetSize(1);
    curlE[0] = kCurlAmplitude * std::sin(Kx() * x[0]) * (kHeightY - x[1]);
}

void ExactRHS(const Vector& x, Vector& f) {
    Vector E(2);
    ExactE(x, E);
    const double x0 = x[0];
    const double x1 = x[1];
    const double omega = kCurlAmplitude * std::sin(Kx() * x0)
                         * (kHeightY - x1);
    const double curlCurlX = -kCurlAmplitude * std::sin(Kx() * x0);
    const double curlCurlY = -kCurlAmplitude * Kx()
                              * std::cos(Kx() * x0) * (kHeightY - x1);
    f.SetSize(2);
    f[0] = E[0] + curlCurlX;
    f[1] = E[1] + curlCurlY;
    (void)omega;
}

int RunCase(const std::string& mesh_path, int order, int refine) {
    Mesh mesh(mesh_path.c_str(), 1, 1);
    for (int level = 0; level < refine; ++level) {
        mesh.UniformRefinement();
    }

    const int dim = mesh.Dimension();
    ND_FECollection fec(order, dim);
    FiniteElementSpace fespace(&mesh, &fec);

    Array<int> ess_bdr(mesh.bdr_attributes.Max());
    ess_bdr = 0;
    ess_bdr[0] = 1;  // Boundary attribute 1 is the prescribed bottom segment.
    Array<int> ess_tdofs;
    fespace.GetEssentialTrueDofs(ess_bdr, ess_tdofs);

    VectorFunctionCoefficient exact_e(2, ExactE);
    VectorFunctionCoefficient exact_curl(1, ExactCurl);
    VectorFunctionCoefficient rhs(2, ExactRHS);
    ConstantCoefficient one(1.0);

    LinearForm b(&fespace);
    b.AddDomainIntegrator(new VectorFEDomainLFIntegrator(rhs));
    b.Assemble();

    GridFunction solution(&fespace);
    solution.ProjectCoefficient(exact_e);

    BilinearForm a(&fespace);
    a.AddDomainIntegrator(new CurlCurlIntegrator(one));
    a.AddDomainIntegrator(new VectorFEMassIntegrator(one));
    a.Assemble();

    OperatorHandle A;
    Vector X;
    Vector B;
    a.FormLinearSystem(ess_tdofs, solution, b, A, X, B);

    SparseMatrix* sparse_A = A.As<SparseMatrix>();
    GSSmoother smoother(*sparse_A);
    PCG(*A, smoother, B, X, 0, 1000, 1.0e-14, 0.0);

    Vector residual(X.Size());
    sparse_A->Mult(X, residual);
    residual.Add(-1.0, B);
    const double residual_norm = residual.Norml2();
    const double rhs_norm = B.Norml2();
    const double self_consistency = residual_norm / std::max(rhs_norm, 1.0e-300);

    a.RecoverFEMSolution(X, b, solution);
    const double hcurl_error =
        solution.ComputeHCurlError(&exact_e, &exact_curl);

    std::cout << "CPP_ASAN_CASE order=" << order
              << " refine=" << refine
              << " elements=" << mesh.GetNE()
              << " edges=" << mesh.GetNEdges()
              << " dofs=" << fespace.GetTrueVSize()
              << " essential_dofs=" << ess_tdofs.Size()
              << " self_consistency=" << self_consistency
              << " hcurl_error=" << hcurl_error << '\n';

    if (!std::isfinite(hcurl_error) || self_consistency >= 1.0e-6) {
        std::cerr << "CPP_ASAN_CHECK_FAILED\n";
        return 1;
    }
    return 0;
}

}  // namespace

int main(int argc, char** argv) {
    const std::string mesh_path =
        argc > 1 ? argv[1] : "data/seam_hcurl.mesh";

    int status = 0;
    status |= RunCase(mesh_path, 1, 0);
    status |= RunCase(mesh_path, 2, 0);
    status |= RunCase(mesh_path, 1, 1);

    std::cout << "CPP_ASAN_DONE status=" << status << '\n';
    return status;
}
