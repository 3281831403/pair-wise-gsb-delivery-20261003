#requires -Version 5.1

<#
  CLI entry point for the RSpec tag-derivation / shared-context ordering
  diagnostic (task 56570).

  It runs the SAME fixture spec through three filter entries
  (--tag slow / --tag ~slow / no filter) in two registration-timing rounds,
  plus preread/registration-order controls and two context timing probes.

  Usage:
    powershell -ExecutionPolicy Bypass -File .\run_diagnostic.ps1
    powershell -ExecutionPolicy Bypass -File .\run_diagnostic.ps1 -Only R1_slow,R1_none

  Outputs:
    runs\<case>\console.log   raw RSpec output
    runs\<case>\result.json   exit code + invocation metadata
    runs\<case>\trace.json    events + introspection audit (written by Diag)
    runs\MATRIX_REPORT.md     generated comparison table
    runs\matrix.json          machine-readable matrix
#>

[CmdletBinding()]
param(
  [string]$Ruby = $(if ($env:DIAG_RUBY) { $env:DIAG_RUBY } else { "ruby" }),
  [string[]]$Only = @()
)

$ErrorActionPreference = "Continue"

$DiagRoot  = $PSScriptRoot
$RepoRoot  = (Resolve-Path (Join-Path $DiagRoot "..")).Path
$Project   = Join-Path $DiagRoot "project"
$RunsDir   = Join-Path $DiagRoot "runs"
$ToolsDir  = Join-Path $DiagRoot "tools"

New-Item -ItemType Directory -Force -Path $RunsDir | Out-Null

# The workspace ships the RSpec source trees; run rspec-core from source so
# the diagnostic is tied to the exact snapshot under investigation. A real
# project would instead use its installed `rspec` binary (see README).
$libPaths = @(
  (Join-Path $RepoRoot "rspec-support\lib"),
  (Join-Path $RepoRoot "rspec-core\lib"),
  (Join-Path $RepoRoot "rspec-expectations\lib"),
  (Join-Path $RepoRoot "rspec-mocks\lib")
)
$env:RUBYLIB = ($libPaths -join ";") + $(if ($env:RUBYLIB) { ";$($env:RUBYLIB)" } else { "" })

$RspecExe   = (Join-Path $RepoRoot "rspec-core\exe\rspec") -replace '\\', '/'
$MainSpec   = (Join-Path $Project "spec\io_work_groups_spec.rb") -replace '\\', '/'
$MissingSpec = (Join-Path $Project "spec\timing_context_missing_spec.rb") -replace '\\', '/'

$SupportDir = (Join-Path $Project "spec\support") -replace '\\', '/'
$ReqRecorder = "$SupportDir/diag_recorder.rb"
$ReqAudit    = "$SupportDir/diag_audit.rb"
$ReqCi       = "$SupportDir/ci_slow_filter.rb"
$ReqContext  = "$SupportDir/io_shared_context.rb"

function Invoke-Case {
  param(
    [Parameter(Mandatory=$true)][string]$Name,
    [string[]]$Require = @($ReqRecorder, $ReqAudit, $ReqCi, $ReqContext),
    [string[]]$TagArgs = @(),
    [string]$Timing = "parent",
    [string]$Preread = "0",
    [string]$SpecFile = $MainSpec
  )

  if ($Only.Count -gt 0 -and ($Only -notcontains $Name)) {
    Write-Host "skip $Name (not in -Only list)"
    return
  }

  $caseDir = Join-Path $RunsDir $Name
  New-Item -ItemType Directory -Force -Path $caseDir | Out-Null

  $env:DIAG_RUN_DIR          = $caseDir
  $env:DIAG_CONTEXT_TIMING   = $Timing
  $env:DIAG_PREREAD          = $Preread

  $cli = @("--disable-gems", $RspecExe, "--order", "defined", "--no-color", "--format", "documentation")
  foreach ($requireFile in $Require) { $cli += @("-r", $requireFile) }
  $cli += $SpecFile
  if ($TagArgs.Count -gt 0) { $cli += $TagArgs }

  $logPath = Join-Path $caseDir "console.log"
  $argDisplay = ($cli | ForEach-Object { if ($_ -match '\s') { "`"$_`"" } else { $_ } }) -join " "
  Write-Host "==> $Name"
  Write-Host "    ruby $argDisplay"

  Push-Location $Project
  try {
    & $Ruby @cli 2>&1 | Out-File -FilePath $logPath -Encoding utf8
    $exitCode = $LASTEXITCODE
  } finally {
    Pop-Location
  }

  # The harness occasionally sees a killed/empty boot on a busy machine
  # (exit -1 with an empty log); a single retry keeps the matrix complete.
  if ($exitCode -eq -1 -and (Get-Item $logPath).Length -eq 0) {
    Write-Host "    transient boot failure (exit=-1, empty log); retrying once..."
    Push-Location $Project
    try {
      & $Ruby @cli 2>&1 | Out-File -FilePath $logPath -Encoding utf8
      $exitCode = $LASTEXITCODE
    } finally {
      Pop-Location
    }
  }

  $result = [ordered]@{
    case       = $Name
    exit_code  = $exitCode
    tag_args   = ($TagArgs -join " ")
    timing     = $Timing
    preread    = $Preread
    require    = ($Require -join "|")
    spec       = $SpecFile
    command    = "ruby $argDisplay"
    recorded_at = (Get-Date).ToString("s")
  }
  $resultJson = $result | ConvertTo-Json -Depth 4
  $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
  [System.IO.File]::WriteAllText((Join-Path $caseDir "result.json"), $resultJson, $utf8NoBom)

  $tracePath = Join-Path $caseDir "trace.json"
  $traceNote = if (Test-Path $tracePath) { "trace ok" } else { "no trace (load/boot failure?)" }
  Write-Host "    exit=$exitCode  $traceNote  -> $logPath"
}

Write-Host "RSpec source: $RspecExe"
Write-Host "Ruby:         $((& $Ruby -v) 2>&1)"
Write-Host ""

# Round 1 — baseline timing: derived slow + tagged shared context co-occur.
Invoke-Case -Name "R1_slow"           -TagArgs @("--tag", "slow")
Invoke-Case -Name "R1_exclude_slow"    -TagArgs @("--tag", "~slow")
Invoke-Case -Name "R1_none"

# Round 2 — changed shared-context registration/inclusion timing
# (context included late inside the untagged plain subgroup).
Invoke-Case -Name "R2_slow"            -Timing "late_child" -TagArgs @("--tag", "slow")
Invoke-Case -Name "R2_exclude_slow"    -Timing "late_child" -TagArgs @("--tag", "~slow")
Invoke-Case -Name "R2_none"            -Timing "late_child"

# Round 3 — pre-read final metadata and registration-order controls.
$reqAuditLast  = @($ReqRecorder, $ReqCi, $ReqContext, $ReqAudit)
$reqAuditFirst = @($ReqRecorder, $ReqAudit, $ReqCi, $ReqContext)
Invoke-Case -Name "R3_preread_on_audit_last"  -Require $reqAuditLast  -Preread "1"
Invoke-Case -Name "R3_preread_on_audit_first" -Require $reqAuditFirst -Preread "1"
Invoke-Case -Name "R3_preread_off_audit_first" -Require $reqAuditFirst -Preread "0"

# Timing probes for the "hooks not installed" outcome.
Invoke-Case -Name "R4_context_skipped" -Timing "skip"
Invoke-Case -Name "R5_context_missing" `
  -Require @($ReqRecorder, $ReqAudit, $ReqCi) `
  -Timing "missing_registration" `
  -SpecFile $MissingSpec

Write-Host ""
Write-Host "==> Summarizing runs"
& $Ruby --disable-gems (Join-Path $ToolsDir "summarize.rb") $RunsDir

Write-Host ""
Write-Host "Done. See:"
Write-Host "  $RunsDir\MATRIX_REPORT.md"
Write-Host "  $RunsDir\matrix.json"
