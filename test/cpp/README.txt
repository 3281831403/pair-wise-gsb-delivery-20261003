## this is a place to put a test routine used for debugging.

## build command (nvcc)
> SITE=$(python3 -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
nvcc -ccbin mpic++  -I ${SITE}/mfem/external/par/include/ -I${SITE}/mfem/external/par/include/mfem -I ${SITE}/mfem/external/include/  -L ${SITE}/mfem/external/par/lib -lmfem -Xlinker "-rpath,${SITE}/mfem/external/par/lib" -expt-extended-lambda -O3 -DNDEBUG --generate-code=arch=compute_75,code=[compute_75,sm_75] -std=c++11 -MD  -x cu cpp/test_innerproduct.cpp

## build command (c++)
> SITE=$(python3 -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
> mpic++ cpp/test_innerproduct.cpp -I ${SITE}/mfem/external/par/include/ -I ${SITE}/mfem/external/include/  -L ${SITE}/mfem/external/par/lib -lmfem -Wl,-rpath,${SITE}/mfem/external/par/lib

## gdb with mpi
mpirun -np 2  xterm -e "gdb -ex "run" ./a.out"


## samples placed here

meshOptMWE.cpp  : minimum working example of mesh optimization (contribution by Ketan Mittel)

## cut-cell level-set verification

cutcell_degenerate_asan.cpp
  Moment-fitting (MFEM C++) audit for a vertex-only touch and an affine
  thin strip. Build and run with run_cutcell_asan.sh against an MFEM tree
  configured with -DMFEM_USE_LAPACK=ON and -fsanitize=address.

run_cutcell_asan.sh
  Compiles and runs cutcell_degenerate_asan.cpp under AddressSanitizer.
  Set MFEM_SOURCE/MFEM_BUILD/MFEM_PREFIX to an existing ASan+LAPACK install.

run_cut_verification.sh
  End-to-end driver: configures and builds the ASan+LAPACK MFEM shared
  library when needed, then invokes run_cutcell_asan.sh. Set
  CUT_SKIP_MFEM_BUILD=1 to reuse an existing install.

The pure-Python cut-cell mirror lives in cutcell/cpp (cut_rule.hpp plus
test_cut_rule.cpp); build_python_asan.sh runs it with and without an
embedded Python level-set callback under ASan/UBSan.





