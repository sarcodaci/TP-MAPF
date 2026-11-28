param(
    [ValidateSet('analisis','conexion','actualizar','paper','monitoreo')]
    [string]$Modo = 'actualizar',
    [switch]$Enviar,
    [switch]$Continuo,
    [string]$CuentaEsperada,
    [ValidateScript({$_ -gt 0 -and -not [double]::IsInfinity($_) -and -not [double]::IsNaN($_)})][double]$Presupuesto,
    [ValidateScript({$_ -ge 1})][long]$MaxTrades,
    [ValidateScript({$_ -ge 1})][long]$Contratos,
    [ValidateRange(1,1000000)][int]$Ciclos,
    [ValidateRange(1,86400)][int]$Intervalo,
    [ValidateSet('bs','heston','ibt')][string]$Modelo,
    [ValidateSet('indicative','opra')][string]$Feed,
    [ValidateSet('controlado','riesgo','operativo','revisado','activo','conservador')][string]$Perfil,
    [string]$Vencimiento,
    [string]$Snapshot,
    [string[]]$Tickers,
    [string]$Salida,
    [switch]$Ayuda
)
$ErrorActionPreference = 'Stop'
$pythonExe = Join-Path (Split-Path -Parent $PSScriptRoot) '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonExe)) {
    $pythonExe = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $pythonExe)) {
    $pythonExe = (Get-Command python -ErrorAction Stop).Source
}
$pythonArgs = @((Join-Path $PSScriptRoot 'ibt_mapf_parte2.py'))
if ($Ayuda) {
    $pythonArgs += '--help'
} else {
    if ($Snapshot -and -not $PSBoundParameters.ContainsKey('Modo')) { $Modo = 'analisis' }
    $pythonArgs += @('--modo', $Modo)
    if ($Enviar) { $pythonArgs += '--enviar' } else { $pythonArgs += '--no-enviar' }
    if ($Continuo) { $pythonArgs += '--continuo' }
    $opciones = @{
        CuentaEsperada='--cuenta-esperada'; MaxTrades='--max-trades';
        Contratos='--contratos'; Ciclos='--ciclos'; Intervalo='--intervalo';
        Modelo='--modelo'; Feed='--feed'; Perfil='--perfil'; Vencimiento='--vencimiento';
        Snapshot='--snapshot'; Salida='--salida'
    }
    foreach ($nombre in $opciones.Keys) {
        if ($PSBoundParameters.ContainsKey($nombre)) {
            $pythonArgs += @($opciones[$nombre], [string]$PSBoundParameters[$nombre])
        }
    }
    if ($PSBoundParameters.ContainsKey('Presupuesto')) {
        $pythonArgs += @('--presupuesto', $Presupuesto.ToString([Globalization.CultureInfo]::InvariantCulture))
    }
    if ($Tickers) { $pythonArgs += '--tickers'; $pythonArgs += $Tickers }
}
& $pythonExe @pythonArgs
exit $LASTEXITCODE
