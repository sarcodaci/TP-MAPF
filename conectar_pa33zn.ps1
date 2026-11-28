# Alias de comprobacion: la cuenta y las dos claves estan en claves_alpaca.py.
# Para iniciar el bot, ejecutar ese archivo Python sin --comprobar.
$ErrorActionPreference = 'Stop'
$pythonCuenta = Join-Path (Split-Path -Parent $PSScriptRoot) '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonCuenta)) {
    throw 'No se encontro el Python del proyecto.'
}
& $pythonCuenta (Join-Path $PSScriptRoot 'claves_alpaca.py') --comprobar
if ($LASTEXITCODE -ne 0) {
    throw 'Revisar CUENTA_PAPER, API_KEY y SECRET_KEY en claves_alpaca.py.'
}
Write-Host 'Configuracion verificada desde claves_alpaca.py; no se enviaron ordenes.'
