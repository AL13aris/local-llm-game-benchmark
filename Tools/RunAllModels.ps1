param(
    [string]$EngineRoot = 'C:\Program Files\Epic Games\UE_5.7',
    [string]$Registry = '',
    [string]$Plan = '',
    [string]$ServerExe = '',
    [string[]]$Models = @(),
    [int]$Port = 8080,
    [switch]$DownloadMissing,
    [switch]$Measured,
    [switch]$Export,
    [string]$ReuseCalibration = '',
    [switch]$CalibrateOnly,
    [switch]$Check
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$arguments = @((Join-Path $PSScriptRoot 'run_matrix.py'), '--project-root', $projectRoot,
    '--engine-root', $EngineRoot, '--port', $Port)
if ($Registry) { $arguments += @('--registry', [IO.Path]::GetFullPath($Registry)) }
if ($Plan) { $arguments += @('--plan', [IO.Path]::GetFullPath($Plan)) }
if ($ServerExe) { $arguments += @('--server-exe', [IO.Path]::GetFullPath($ServerExe)) }
foreach ($model in $Models) { $arguments += @('--model', $model) }
if ($DownloadMissing) { $arguments += '--download-missing' }
if ($Measured) { $arguments += '--measured' }
if ($Export) { $arguments += '--export' }
if ($ReuseCalibration) { $arguments += @('--reuse-calibration', [IO.Path]::GetFullPath($ReuseCalibration)) }
if ($Check) { $arguments += '--check' }
if ($CalibrateOnly) { $arguments += '--calibrate-only' }
& python @arguments
if ($LASTEXITCODE -ne 0) {
    Write-Warning "Benchmark ended with status $LASTEXITCODE. Review the printed detail and batch summary."
}
exit $LASTEXITCODE
