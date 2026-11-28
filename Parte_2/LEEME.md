# Uso simple

Actualización 26/10: estado y pendientes en `Entregables/INFORME_ESTADO_ACTUAL.md`.
El envío permanece desactivado por defecto. La cuenta actual no permite short
de acciones: las compras que requieran esa cobertura quedan bloqueadas.
Las 200 MPC de ejercicios no se gestionan automáticamente como hedge.

## Ejecutar el trabajo

Desde la carpeta del proyecto, en PowerShell:

```powershell
.\ejecutar_parte2.ps1 -Modo actualizar
```

Descarga datos y compara BS/IBT. No ejecuta Monte Carlo.
Para la vista previa operativa: `-Modo paper -Ciclos 1`.
Para enviar ordenes PAPER se mantienen `-Enviar` y `-CuentaEsperada`.

Para observar continuamente: `-Modo monitoreo -Continuo`. Termina con Ctrl+C o
`08_Paper_trading/DETENER_PAPER`. Sin `-Enviar` solo observa. El último latido y
el fin normal quedan en `09_Monitoreo_y_stop_loss/estado_proceso.json`.
Un archivo antiguo no demuestra que el proceso siga vivo. Ante fallo de datos
se bloquean entradas/hedge; las revisiones de stops requieren broker accesible.

## Conciliación, backtest comparado y stress

```powershell
& ..\.venv\Scripts\python.exe .\reconciliar_alpaca.py --actualizar
& ..\.venv\Scripts\python.exe .\comparar_backtests.py
& ..\.venv\Scripts\python.exe -m simulaciones.stress_estrategias
```

La conciliación consulta solo GET. El backtest hoy informa historia insuficiente.
`--panel RUTA` permite aportar quotes con timestamp, bid/ask de opciones y
acciones y dividendos por intervalo. No acepta OHLC como si fuera bid/ask.
`--perfil-costos RUTA --entrada-mid-estimado` permite costos estimados desde
mid solo si el perfil precede toda la muestra. Nunca se suma spread a otro
observado y los estimados quedan identificados en el detalle.

El stress nuevo compara opciones long BS/IBT/sin cobertura sobre la captura
archivada. No es cartera ejecutada ni backtest. `--posiciones RUTA_JSON_BROKER`
agrega escenarios deterministas separados sobre acciones actuales. Cada salida
identifica fechas, supuestos y exclusiones. EOG sigue bloqueado por calidad.

## Probar Monte Carlo por separado

```powershell
& ..\.venv\Scripts\python.exe .\experimento_monte_carlo.py
```

Usa parametros de ejemplo editables al principio del archivo. No usa Alpaca,
ni lee corridas anteriores. Cada ejecucion usa una muestra aleatoria nueva.
Agregar `--semilla 2026` permite repetir exactamente la misma prueba.
`--simulaciones 10000` cambia el numero de trayectorias (debe ser par).
No es un backtest historico.

## Que mirar

**Abrir la carpeta Resultados de la raiz.** Solo contiene resumenes breves:

- `analisis.txt`: ultimo analisis.
- `paper.txt`: ultima corrida operativa.
- `monte_carlo.txt`: ultima prueba aleatoria.
- `correcciones_profesor.txt`: auditoria local de costos, ventas hipoteticas y fills.

Las correcciones y pendientes de la devolucion estan en
`Entregables/correcciones_profesor.md`, con el comando de auditoria offline.

Cada archivo indica su fecha o semilla. Las nuevas corridas guardan el detalle
tecnico en `detalle/` y un `RESUMEN.txt` al lado. Las corridas anteriores siguen
con sus rutas originales, para conservar sus referencias y evidencia.

El estudio avanzado anterior se conserva en `simulaciones/experimento_completo.py`.
Solo si se necesita: `python -m simulaciones.experimento_completo`.
Las formulas compartidas estan en `simulaciones/modelos.py`.
La guia extensa anterior esta archivada en `Parte_2/documentacion/GUIA_ANTERIOR.md`;
sus comandos y estructura de salidas corresponden a la version anterior.
