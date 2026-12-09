#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
# MFEM_SOURCE may point at a sibling checkout (the grading guest keeps the
# pinned MFEM tree outside the repository) or at an in-tree external/mfem.
MFEM_SOURCE="${MFEM_SOURCE:-$REPO_ROOT/external/mfem}"
MFEM_BUILD="${MFEM_BUILD:-$MFEM_SOURCE/build-asan}"
MFEM_PREFIX="${MFEM_PREFIX:-$MFEM_BUILD/install}"
OUTPUT="${OUTPUT:-/tmp/cutcell_degenerate_asan}"

CXX="${CXX:-g++}"
SANITIZER_FLAGS="${SANITIZER_FLAGS:--g -O1 -fsanitize=address -fno-omit-frame-pointer}"

if [[ ! -f "$MFEM_SOURCE/mfem.hpp" && ! -d "$MFEM_SOURCE/fem" ]]; then
  echo "MFEM_SOURCE does not look like an MFEM source tree: $MFEM_SOURCE" >&2
  echo "Set MFEM_SOURCE to a LAPACK+ASan configured MFEM checkout." >&2
  exit 2
fi

# The MFEM build must be configured with -DMFEM_USE_LAPACK=ON and the same
# -fsanitize=address flags.  The generated config header is in MFEM_BUILD.
# shellcheck disable=SC2086
"$CXX" -std=c++17 $SANITIZER_FLAGS \
  -I"$MFEM_SOURCE" \
  -I"$MFEM_BUILD" \
  "$SCRIPT_DIR/cutcell_degenerate_asan.cpp" \
  -L"$MFEM_PREFIX/lib" \
  -Wl,-rpath,"$MFEM_PREFIX/lib" \
  -lmfem -llapack -lblas \
  -o "$OUTPUT"

ASAN_OPTIONS="${ASAN_OPTIONS:-detect_leaks=0:abort_on_error=1:print_stats=0}" \
LD_LIBRARY_PATH="$MFEM_PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
  "$OUTPUT"
