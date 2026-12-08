#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="$ROOT/test/cpp/seam_hcurl_asan.cpp"
BINARY="${SEAM_ASAN_BINARY:-$ROOT/build/seam_hcurl_asan}"
MESH="${SEAM_MESH:-$ROOT/data/seam_hcurl.mesh}"

if [[ -z "${MFEM_PREFIX:-}" ]]; then
    MFEM_PREFIX="$(python3 - <<'PY'
import pathlib
import mfem
print(pathlib.Path(mfem.__file__).parent / "external" / "ser")
PY
)"
fi

MFEM_INCLUDE="${MFEM_INCLUDE:-$MFEM_PREFIX/include}"
MFEM_LIB="${MFEM_LIB:-$MFEM_PREFIX/lib}"
CXX="${CXX:-g++}"

mkdir -p "$(dirname "$BINARY")"
"$CXX" -std=c++17 -O1 -g -fno-omit-frame-pointer \
    -fsanitize=address,undefined \
    -I"$MFEM_INCLUDE" \
    "$SOURCE" \
    -L"$MFEM_LIB" -lmfem \
    -Wl,-rpath,"$MFEM_LIB" \
    -o "$BINARY"

ASAN_OPTIONS="${ASAN_OPTIONS:-detect_leaks=1:halt_on_error=1:print_summary=1}" \
UBSAN_OPTIONS="${UBSAN_OPTIONS:-print_stacktrace=1:halt_on_error=1}" \
"$BINARY" "$MESH"
