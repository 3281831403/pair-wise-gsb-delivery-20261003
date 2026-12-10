# Source this file to set up the Verilator simulation toolchain on Windows.
$gfTools = "F:\GSB\batches\lowlevel-formal-20261209\tools"
$ossCad = Join-Path $gfTools "cad\oss-cad-suite"
$llvm = Join-Path $gfTools "llvm\llvm-mingw-20261202-ucrt-x86_64\bin"
$env:OSS_CAD_SUITE = $ossCad
$env:PATH = "$llvm;$ossCad\bin;$ossCad\lib;$env:PATH"
$env:VERILATOR_ROOT = Join-Path $ossCad "share\verilator"
$env:MAKE = "mingw32-make"
$env:CXX = Join-Path $llvm "clang++.exe"
$env:GF_VERILATOR = Join-Path $ossCad "bin\verilator_bin.exe"
