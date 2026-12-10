Static condensation of internal bubbles
=======================================

Element-internal unknowns of higher order finite elements can be eliminated from the global linear system. This corresponds to the Schur-complement system for the coupling unknowns on the element boundaries.

To enable this option, set the `eliminate_internal` flag for the bilinear-form. This assembles the global Schur-complement system, and stores harmonic extensions, and internal inverses.

Automatic complete solution
---------------------------

The high-level ``condensed_solve`` helper performs the RHS transformation,
solves only the external Schur-complement DOFs, and reconstructs all
element-interior coefficients.  It returns a regular ``GridFunction`` that can
be evaluated, plotted, or written to VTK in the usual way::

    from ngsolve import H1, Mesh, BilinearForm, LinearForm, SymbolicBFI, SymbolicLFI
    from ngsolve import grad, x, y, sin, pi, condensed_solve
    from netgen.geom2d import unit_square

    mesh = Mesh(unit_square.GenerateMesh(maxh=0.2))
    fes = H1(mesh, order=8, dirichlet="bottom|right|top|left")
    u, v = fes.TnT()

    a = BilinearForm(fes, symmetric=True, condense=True)
    a += SymbolicBFI(grad(u) * grad(v))
    f = LinearForm(fes)
    f += SymbolicLFI(sin(pi*x) * sin(pi*y) * v)
    a.Assemble()
    f.Assemble()

    gfu = condensed_solve(a, f, dirichlet=0.0)

For several loads on the same condensed operator, use ``CondensedSolver``.
The Schur factorization is reused, while each call gets fresh RHS and
Dirichlet work vectors; call ``close`` (or use a context manager) to release
the cached factorization::

    from ngsolve import CondensedSolver

    with CondensedSolver(a) as solver:
        u1 = solver.solve(f1)
        u2 = solver.solve(f2)

The condensed matrix remains the active global solve.  The helper does not
assemble or retain a second full global matrix for reconstruction.

Manual factorization
--------------------

The user is responsible to transform the right-hand side and the solution vector. An example is as follows:

.. code-block:: python

                from netgen.geom2d import unit_square
                from ngsolve import *

                mesh = Mesh(unit_square.GenerateMesh(maxh=0.3))

                fes = H1(mesh, order=10, dirichlet=[1,2])
                u = fes.TestFunction()
                v = fes.TrialFunction()
                
                a = BilinearForm(fes, flags = { "eliminate_internal" : True } )
                a += SymbolicBFI (grad(u) * grad(v))
                a.Assemble()
                
                f = LinearForm(fes)
                f += SymbolicLFI (1 * v)
                f.Assemble()
                
                u = GridFunction(fes)

modify right-hand side

.. code-block:: python

                f.vec.data += a.harmonic_extension_trans * f.vec

solve for external unknowns 

.. code-block:: python

                u.vec.data = a.mat.Inverse(fes.FreeDofs(True)) * f.vec

and find element-internal solution

.. code-block:: python

                u.vec.data += a.harmonic_extension * u.vec
                u.vec.data += a.inner_solve * f.vec

                Draw (u)








