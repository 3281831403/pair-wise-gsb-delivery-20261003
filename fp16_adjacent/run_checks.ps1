[CmdletBinding()]
param(
  [string]$ToolRoot = '',
  [switch]$SkipPytest,
  [switch]$SkipYosys,
  [switch]$DumpWave
)

$ErrorActionPreference = 'Stop'

$ScriptDir = $PSScriptRoot
$RepoRoot = Split-Path $ScriptDir -Parent
$SimDir = Join-Path $ScriptDir 'sim'
$BuildDir = Join-Path $SimDir 'build'
$RuntimeDir = Join-Path $SimDir 'runtime'
$VectorPath = Join-Path $SimDir 'fp16_vectors.tsv'
$RtlPath = Join-Path $ScriptDir 'fp16_adjacent.sv'
$TbPath = Join-Path $ScriptDir 'tb_fp16_adjacent.sv'

if ([string]::IsNullOrEmpty($ToolRoot)) {
  $envJson = Join-Path $RepoRoot '.gsb-environment.json'
  if (Test-Path -LiteralPath $envJson) {
    $config = Get-Content -LiteralPath $envJson -Raw | ConvertFrom-Json
    $ToolRoot = Join-Path $config.toolchain_root 'cad\oss-cad-suite'
  } else {
    $ToolRoot = 'F:\GSB\batches\lowlevel-formal-20261209\tools\cad\oss-cad-suite'
  }
}

$Python = Join-Path $RepoRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) {
  $Python = (Get-Command python.exe -ErrorAction Stop).Source
}

New-Item -ItemType Directory -Force -Path $BuildDir, $RuntimeDir | Out-Null

Write-Host '== Golden model: self-test and exhaustive vectors =='
& $Python (Join-Path $ScriptDir 'fp16_adjacent_ref.py') --check --vectors $VectorPath
if ($LASTEXITCODE -ne 0) { throw 'Golden model/vector generation failed' }

if (-not $SkipPytest) {
  Write-Host '== Python reference tests =='
  & $Python -m pytest (Join-Path $ScriptDir 'test_fp16_adjacent_ref.py') -q
  if ($LASTEXITCODE -ne 0) { throw 'Python reference tests failed' }
}

Write-Host '== Prepare workspace-local patched vvp runtime =='
& $Python (Join-Path $SimDir 'make_patched_vvp.py') --tool-root $ToolRoot --out-dir $RuntimeDir
if ($LASTEXITCODE -ne 0) { throw 'Local vvp runtime patch failed' }

$ConfigPath = Join-Path $BuildDir 'vvp_abs.conf'
$TargetDll = ($ToolRoot -replace '\\', '/') + '/lib/ivl/vvp.tgt'
Set-Content -LiteralPath $ConfigPath -Encoding ascii -Value @(
  'functor:cprop',
  'functor:nodangle',
  "flag:DLL=$TargetDll"
)

$env:PATH = "$ToolRoot\bin;$ToolRoot\lib;$env:PATH"

Write-Host '== Compile SystemVerilog testbench with Icarus backend =='
# ivl's direct backend always writes a.out in its working directory.  Set the
# child working directory through ProcessStartInfo because the restricted
# PowerShell host in this environment rejects shell location changes under
# the workspace root.
$compilePsi = New-Object System.Diagnostics.ProcessStartInfo
$compilePsi.FileName = Join-Path $ToolRoot 'lib\ivl\ivl.exe'
$compilePsi.Arguments = "-C `"$ConfigPath`" `"$RtlPath`" `"$TbPath`""
$compilePsi.WorkingDirectory = $BuildDir
$compilePsi.UseShellExecute = $false
$compilePsi.RedirectStandardOutput = $true
$compilePsi.RedirectStandardError = $true
$compilePsi.EnvironmentVariables['PATH'] = "$ToolRoot\bin;$ToolRoot\lib;$env:PATH"
$compileProc = [System.Diagnostics.Process]::Start($compilePsi)
$compileOut = $compileProc.StandardOutput.ReadToEnd()
$compileErr = $compileProc.StandardError.ReadToEnd()
$compileProc.WaitForExit()
if ($compileOut) { Write-Host $compileOut }
if ($compileErr) { Write-Host $compileErr }
if ($compileProc.ExitCode -ne 0) { throw 'Icarus compilation failed' }

Write-Host '== Run exhaustive, stream, and backpressure tests =='
$SimLog = Join-Path $BuildDir 'sim.log'
$AoutPath = Join-Path $BuildDir 'a.out'
$vvpArgs = @(
  '-M', (Join-Path $ToolRoot 'lib\ivl'),
  '-m', 'system',
  $AoutPath,
  "+VECTORS=$VectorPath"
)
  if ($DumpWave) {
    $vcdPath = (Join-Path $BuildDir 'fp16_adjacent_hold.vcd') -replace '\\', '/'
    $vvpArgs += @('+DUMP', "+DUMPFILE=$vcdPath")
  }

& "$RuntimeDir\vvp.exe" @vvpArgs 2>&1 | Tee-Object -FilePath $SimLog
if ($LASTEXITCODE -ne 0) { throw 'vvp simulation failed' }
if (-not (Select-String -LiteralPath $SimLog -Pattern 'TB PASS' -Quiet)) {
  throw 'TB PASS marker was not found in simulation log'
}

if (-not $SkipYosys) {
  Write-Host '== Yosys elaboration and latch/stat check =='
  $YosysLog = Join-Path $BuildDir 'yosys_stat.log'
  & "$ToolRoot\bin\yosys.exe" -p "read_verilog -sv $RtlPath; hierarchy -top fp16_adjacent; proc; opt; memory; opt; stat" > $YosysLog 2>&1
  if ($LASTEXITCODE -ne 0) { throw 'Yosys elaboration failed' }
  if (Select-String -LiteralPath $YosysLog -Pattern '\$dlatch' -CaseSensitive -Quiet) {
    throw 'Latch cell found in Yosys output'
  }
}

Write-Host 'ALL FP16 ADJACENT CHECKS PASSED'
