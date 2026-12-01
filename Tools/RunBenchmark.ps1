param(
    [string]$EngineRoot = 'C:\Program Files\Epic Games\UE_5.7',
    [string]$Config = '',
    [int]$Actors = 0
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$exe = Join-Path $EngineRoot 'Engine\Binaries\Win64\UnrealEditor.exe'
$arguments = @((Join-Path $projectRoot 'Benchmark.uproject'), '/Engine/Maps/Entry', '-game', '-windowed', '-ResX=1280', '-ResY=720', '-nop4', "-BenchmarkActors=$Actors")
if ($Config) { $arguments += "-BenchmarkConfig=$([IO.Path]::GetFullPath($Config))" }
& $exe @arguments
