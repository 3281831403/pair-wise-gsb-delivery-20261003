# Deterministic native build driver that bypasses the ninja scheduler.
#
# The bundled kitware ninja deadlocks under this host's process supervision.
# This script reproduces exactly what ninja would do by replaying the
# compile commands emitted by meson and the LINK_ARGS recorded in build.ninja.
param(
  [string]$BuildDir
)

$ErrorActionPreference = 'Stop'
$Runtime = 'E:\GSB\lowlevel-formal-20261209'
$LlvmBin = Join-Path $Runtime 'tools\llvm\llvm-mingw-20261209\..\llvm\llvm-mingw-20261202-ucrt-x86_64\bin'
$LlvmBin = Join-Path $Runtime 'tools\llvm\llvm-mingw-20261202-ucrt-x86_64\bin'
$Clang = Join-Path $LlvmBin 'clang++.exe'
$env:PATH = "$LlvmBin;$env:PATH"

if (-not $BuildDir) {
  $root = Join-Path $Runtime 'service\codex-homes\C27\runs\5f587a6a016050550dfb14e9\profile\AppData\pyamg-native'
  $BuildDir = (Get-ChildItem $root -Directory -Filter 'pyamg-rel-build-*' |
    Sort-Object Name | Select-Object -Last 1).FullName
}

Push-Location $BuildDir
try {
  $commands = Get-Content (Join-Path $BuildDir 'compile_commands.json') -Raw |
    ConvertFrom-Json
  foreach ($entry in $commands) {
    $leaf = Split-Path $entry.file -Leaf
    $attempt = 0
    $done = $false
    while (-not $done -and $attempt -lt 4) {
      $attempt += 1
      Write-Host "CC  $leaf (attempt $attempt)"
      cmd /c $entry.command
      if ($LASTEXITCODE -eq 0) {
        $done = $true
      } else {
        Start-Sleep -Seconds 2
      }
    }
    if (-not $done) { throw "compile failed: $($entry.file)" }
  }

  # Link every extension module from its object using ninja's LINK_ARGS.
  $ninja = Get-Content (Join-Path $BuildDir 'build.ninja')
  $linkRules = @()
  for ($i = 0; $i -lt $ninja.Count; $i++) {
    if ($ninja[$i] -match '^build (\S+\.pyd): cpp_LINKER (\S+)') {
      $pyd = $Matches[1]
      $obj = $Matches[2]
      $linkLine = $ninja[$i + 1]
      if ($linkLine -notmatch 'LINK_ARGS = (.*)') {
        throw "missing LINK_ARGS for $pyd"
      }
      $argString = $Matches[1]
      $args = $argString -split '" "' | ForEach-Object { $_.Trim('"') }
      $outArg = @('-o', $pyd)
      Write-Host "LINK $pyd"
      & $Clang @outArg $obj @args
      if ($LASTEXITCODE -ne 0) { throw "link failed: $pyd" }
    }
  }
} finally {
  Pop-Location
}
Write-Host 'Manual native build complete.'
