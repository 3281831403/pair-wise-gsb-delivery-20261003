#!/usr/bin/env bash
# Build and run the native ASan/UBSan harness for the mixed-cell DG Euler
# path.  The harness is linked against the MFEM headers and shared library
# shipped with the prepared PyMFEM wheel (the same runtime used by
# examples/dg_euler_mixed.py in the grading guest).
#
# Usage: bash test/cpp/run_dg_euler_mixed_asan.sh
# Overrides: CXX, PYTHON, OUT, ASAN_OPTIONS, EXTRA_CXXFLAGS
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Prefer the prepared venv that has the mfem wheel installed; fall back to
# the unpacked ~/gsb-wheels layout used by the guest evaluation driver.
PYTHON="${PYTHON:-}"
if [ -z "$PYTHON" ]; then
    if [ -x "$HOME/gsb-venv/bin/python" ]; then
        PYTHON="$HOME/gsb-venv/bin/python"
    else
        PYTHON="python3"
        export PYTHONPATH="$HOME/gsb-wheels${PYTHONPATH:+:$PYTHONPATH}"
    fi
fi

SITE="$("$PYTHON" -c 'import pathlib, mfem; print(pathlib.Path(mfem.__file__).resolve().parent)')"
INC="$SITE/external/ser/include"
LIB="$SITE/external/ser/lib"
if [ ! -f "$INC/mfem.hpp" ] || [ ! -f "$LIB/libmfem.so" ]; then
    echo "ERROR: MFEM headers/library not found under $SITE/external/ser" >&2
    echo "       install the mfem wheel or set PYTHON to the interpreter that has it." >&2
    exit 10
fi

CXX="${CXX:-g++}"
OUT="${OUT:-${TMPDIR:-/tmp}/dg_euler_mixed_asan}"
SAN_FLAGS="-std=c++17 -g -O1 -fno-omit-frame-pointer -fsanitize=address"
# Leak detection is disabled by default because MFEM's process-scoped device
# / memory-manager globals are not torn down before exit; ASan still reports
# out-of-bounds/use-after-free during assembly and object destruction.
export ASAN_OPTIONS="${ASAN_OPTIONS:-detect_leaks=0:halt_on_error=1:abort_on_error=1:print_stats=0}"

echo "== compiler: $($CXX --version | head -1)"
echo "== mfem site: $SITE"
echo "== include: $INC"
echo "== lib:     $LIB"

# shellcheck disable=SC2086
"$CXX" $SAN_FLAGS ${EXTRA_CXXFLAGS:-} \
    test_dg_euler_mixed_asan.cpp \
    -I"$INC" -I"$INC/mfem" \
    -L"$LIB" -lmfem -lmfem-common \
    -Wl,-rpath,"$LIB" \
    -o "$OUT"

echo "== running ASan harness: $OUT"
"$OUT"

echo "DG_EULER_ASAN_SCRIPT_OK"
