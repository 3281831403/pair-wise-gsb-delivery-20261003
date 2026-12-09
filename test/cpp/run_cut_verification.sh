#!/usr/bin/env bash
# End-to-end ASan verification for the degenerate cut-cell work.
#
# This script
#   1. configures (once) and builds an ASan+LAPACK MFEM shared library,
#   2. compiles test/cpp/cutcell_degenerate_asan.cpp against that library,
#   3. runs the resulting binary under AddressSanitizer.
#
# Override the MFEM checkout location with MFEM_SOURCE.  When
# CUT_SKIP_MFEM_BUILD=1 the configure/build steps are skipped and an existing
# install is reused.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

MFEM_SOURCE="${MFEM_SOURCE:-$HOME/cut-mfem-source}"
MFEM_BUILD="${MFEM_BUILD:-$MFEM_SOURCE/build-asan}"
MFEM_PREFIX="${MFEM_PREFIX:-$MFEM_BUILD/install}"

if [[ "${CUT_SKIP_MFEM_BUILD:-0}" != "1" ]]; then
  if [[ ! -d "$MFEM_SOURCE/fem" ]]; then
    echo "Missing MFEM source at $MFEM_SOURCE" >&2
    echo "Clone or unpack the pinned MFEM tree and export MFEM_SOURCE." >&2
    exit 2
  fi
  mkdir -p "$MFEM_BUILD" "$MFEM_PREFIX"
  cmake -S "$MFEM_SOURCE" -B "$MFEM_BUILD" \
    -DCMAKE_BUILD_TYPE=Custom \
    -DBUILD_SHARED_LIBS=ON \
    -DCMAKE_POSITION_INDEPENDENT_CODE=ON \
    -DCMAKE_CXX_COMPILER="${CXX:-g++}" \
    -DCMAKE_CXX_FLAGS='-std=c++17 -g -O1 -fsanitize=address -fno-omit-frame-pointer' \
    -DCMAKE_EXE_LINKER_FLAGS='-fsanitize=address' \
    -DCMAKE_SHARED_LINKER_FLAGS='-fsanitize=address' \
    -DCMAKE_INSTALL_PREFIX="$MFEM_PREFIX" \
    -DCMAKE_INSTALL_RPATH='$ORIGIN' \
    -DMFEM_USE_MPI=OFF \
    -DMFEM_USE_LAPACK=ON \
    -DMFEM_USE_ZLIB=OFF \
    -DMFEM_USE_OPENMP=OFF \
    -DMFEM_ENABLE_EXAMPLES=OFF \
    -DMFEM_ENABLE_MINIAPPS=OFF
  cmake --build "$MFEM_BUILD" --parallel "${CMAKE_JOBS:-3}"
  cmake --install "$MFEM_BUILD"
fi

MFEM_SOURCE="$MFEM_SOURCE" MFEM_BUILD="$MFEM_BUILD" MFEM_PREFIX="$MFEM_PREFIX" \
  bash "$SCRIPT_DIR/run_cutcell_asan.sh"
