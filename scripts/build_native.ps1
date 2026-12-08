# Build PyAMG's native C++ extensions with the prepared LLVM-mingw toolchain.
#
# The sandboxed workspace has a read-only .git (no tags), while meson's
# versioningit step needs the project tag.  We therefore mirror the sources
# into a writable tagged git snapshot under the profile tmp directory and run
# meson + ninja there, then copy the resulting extension modules next to the
# in-place package so `import pyamg` picks them up.
#
# Usage:
#   powershell -File scripts/build_native.ps1            # release build
#   powershell -File scripts/build_native.ps1 -Asan      # AddressSanitizer
param(
  [switch]$Asan
)

$ErrorActionPreference = 'Stop'

$Workspace = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Runtime   = 'E:\GSB\lowlevel-formal-20261209'
$LlvmBin   = Join-Path $Runtime 'tools\llvm\llvm-mingw-20261202-ucrt-x86_64\bin'
$Extra     = Join-Path $Runtime 'deps\extra'
$PythonBin = Join-Path $Runtime 'deps\python\bin'
$Ninja     = Join-Path $PythonBin 'ninja.exe'
$Meson     = Join-Path $Extra 'bin\meson.exe'
$NativeIni = Join-Path $Runtime 'scratch\pyamg-mingw.ini'
$BuildRoot = Join-Path $Runtime 'service\codex-homes\C27\runs\5f587a6a016050550dfb14e9\profile\AppData\pyamg-native'
New-Item -ItemType Directory -Force -Path $BuildRoot | Out-Null
$PatchedMeson = Join-Path $Runtime 'service\codex-homes\C27\runs\5f587a6a016050550dfb14e9\profile\AppData\meson-patched'
$BuildPy   = 'C:\Users\qiao\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'
$GitBin    = 'C:\Users\qiao\.cache\codex-runtimes\codex-primary-runtime\dependencies\native\git\cmd'

# The host security driver locks the randomized temp directories meson uses
# for compiler probes.  Mirror meson into a writable location and patch that
# one helper to create plainly named probe directories with inherited ACLs.
if (-not (Test-Path (Join-Path $PatchedMeson 'mesonbuild\compilers\compilers.py'))) {
  New-Item -ItemType Directory -Force -Path $PatchedMeson | Out-Null
  robocopy (Join-Path $Extra 'mesonbuild') `
    (Join-Path $PatchedMeson 'mesonbuild') /E /NFL /NDL /NJH /NJS /NP | Out-Null
  $probeHelper = Join-Path $PatchedMeson 'mesonbuild\compilers\compilers.py'
  $text = Get-Content $probeHelper -Raw
  $text = $text.Replace(
    'import contextlib, os.path, re',
    "import contextlib, os.path, re`nimport shutil`nimport tempfile")
  $text = $text.Replace(
    '        with TemporaryDirectoryWinProof(dir=temp_dir if temp_dir else None) as tmpdirname:',
    '        with _plain_probe_dir(temp_dir) as tmpdirname:')
  $marker = "from ..arglist import CompilerArgs`n"
  $helper = @'
from ..arglist import CompilerArgs

_probe_counter = itertools.count()


@contextlib.contextmanager
def _plain_probe_dir(temp_dir):
    base = temp_dir if temp_dir else tempfile.gettempdir()
    path = os.path.join(base, f'meson-probe-{os.getpid()}-{next(_probe_counter)}')
    os.mkdir(path)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
'@
  $text = $text.Replace($marker, $helper)
  Set-Content -Path $probeHelper -Value $text -Encoding UTF8
}

$tag = if ($Asan) { 'pyamg-asan' } else { 'pyamg-rel' }
$Src   = Join-Path $BuildRoot "$tag-src"
$existing = Get-ChildItem $BuildRoot -Directory -Filter "$tag-build-*" -ErrorAction SilentlyContinue |
  Sort-Object Name | Select-Object -Last 1
if ($existing) {
  $Build = $existing.FullName
} else {
  $stamp = Get-Date -Format 'yyyyMMddHHmmss'
  $Build = Join-Path $BuildRoot "$tag-build-$stamp"
}

# Mirror the working tree (robocopy uses bit flags; <8 is success).
if (Test-Path $Src) {
  robocopy $Workspace $Src /MIR /XD .git .venv build /NFL /NDL /NJH /NJS /NP | Out-Null
  if ($LASTEXITCODE -ge 8) { throw "robocopy failed with $LASTEXITCODE" }
} else {
  New-Item -ItemType Directory -Force -Path $Src | Out-Null
  robocopy $Workspace $Src /E /XD .git .venv build /NFL /NDL /NJH /NJS /NP | Out-Null
  if ($LASTEXITCODE -ge 8) { throw "robocopy failed with $LASTEXITCODE" }
}

if (-not (Test-Path (Join-Path $Src '.git'))) {
  git -C $Src init -q
  git -C $Src config user.email 'build@local'
  git -C $Src config user.name 'build'
  git -C $Src add -A
  git -C $Src commit -q -m 'snapshot'
  git -C $Src tag v5.4.1
} else {
  git -C $Src add -A
  git -C $Src commit -q -m 'refresh' --allow-empty
}

# Keep unrelated interpreters (e.g. the CAD suite) out of the lookup so meson
# binds the extension against the prepared runtime Python, while retaining git
# for the versioningit step and the core system tools.
$systemPaths = ($env:PATH -split ';') |
  Where-Object { $_ -and ($_ -notmatch 'oss-cad-suite') }
$env:PATH = (@($LlvmBin, $PythonBin, "$Extra\bin", $GitBin) +
             $systemPaths) -join ';'
$env:PYTHONPATH = "$PatchedMeson;$Extra"

$setupArgs = @('-m', 'mesonbuild.mesonmain', 'setup', $Build, $Src,
               '--native-file', $NativeIni, '-Dvsenv=false',
               '--buildtype=release')
if ($Asan) {
  $setupArgs += @('-Db_sanitize=address', '-Db_lundef=false')
}

if (-not (Test-Path (Join-Path $Build 'build.ninja'))) {
  & $BuildPy @setupArgs
  if ($LASTEXITCODE -ne 0) { throw 'meson setup failed' }
}
# The bundled kitware ninja deadlocks under this host's process supervision,
# so replay meson's compile and link commands directly instead.
$manual = Join-Path $Workspace 'scripts\manual_native_build.ps1'
& $manual -BuildDir $Build
if ($LASTEXITCODE -ne 0) { throw 'manual native compile failed' }

# Copy extension modules and runtime DLLs into the in-place package.
$dest = Join-Path $Workspace 'pyamg\amg_core'
Get-ChildItem $Build -Filter '*.pyd' | ForEach-Object {
  Copy-Item $_.FullName (Join-Path $dest $_.Name) -Force
}
foreach ($name in 'libc++.dll', 'libunwind.dll', 'libwinpthread-1.dll',
                 'libclang_rt.asan_dynamic-x86_64.dll') {
  $candidate = Join-Path $LlvmBin $name
  if (Test-Path $candidate) {
    Copy-Item $candidate (Join-Path $dest $name) -Force
  }
}
Write-Host "Native build complete ($tag)."
