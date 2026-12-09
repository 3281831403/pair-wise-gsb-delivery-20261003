#!/usr/bin/env bash
# Build and run the embedded-Python cut-rule test under ASan/UBSan.
# Used on the Linux grading guest; requires python3 development headers.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INC="$(python3-config --includes)"
LDF="$(python3-config --ldflags --embed 2>/dev/null || python3-config --ldflags)"
OUTPUT="${OUTPUT:-/tmp/test_cut_rule_py}"

g++ -std=c++17 -O1 -g -DUSE_PYTHON \
  -fsanitize=address,undefined -fno-omit-frame-pointer \
  -I"$HERE" $INC "$HERE/test_cut_rule.cpp" -o "$OUTPUT" $LDF

ASAN_OPTIONS="${ASAN_OPTIONS:-detect_leaks=0:abort_on_error=1}" "$OUTPUT"
