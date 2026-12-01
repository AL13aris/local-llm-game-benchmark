param(
    [ValidateSet('tower','castle')][string]$Scene='castle',
    [ValidateSet('low','medium','high','epic','stress')][string]$Quality='epic',
    [int]$Seconds=120
)
$ErrorActionPreference='Stop'
& python (Join-Path $PSScriptRoot 'verify_scene.py') --scene landscape --preset $Scene --quality $Quality --seconds $Seconds
exit $LASTEXITCODE
