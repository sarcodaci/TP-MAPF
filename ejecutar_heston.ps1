param(
    [switch]$VistaPrevia,
    [switch]$Comprobar,
    [ValidateSet('controlado','riesgo','operativo','revisado','activo','conservador')]
    [string]$Perfil = 'controlado',
    [switch]$Ayuda
)
$ErrorActionPreference = 'Stop'
if ($VistaPrevia -and $Comprobar) {
    throw 'Elegir -VistaPrevia o -Comprobar.'
}
$pythonExe = Join-Path (Split-Path -Parent $PSScriptRoot) '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonExe)) {
    $pythonExe = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $pythonExe)) {
    $pythonExe = (Get-Command python -ErrorAction Stop).Source
}
$pythonArgs = @((Join-Path $PSScriptRoot 'alpaca_heston.py'))
$pythonArgs += @('--perfil', $Perfil)
if ($Ayuda) { $pythonArgs += '--help' }
elseif ($Comprobar) { $pythonArgs += '--comprobar' }
elseif ($VistaPrevia) { $pythonArgs += '--vista-previa' }
& $pythonExe @pythonArgs
exit $LASTEXITCODE
