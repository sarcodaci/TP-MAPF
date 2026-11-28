# Entrega final - TP 1 y TP 2

Este paquete contiene el código de ambas partes, sus dependencias, pruebas,
datos de mercado, resultados numéricos finales, bibliografía fuente y el IA log.
El informe final lo entrega el grupo por separado: no se incluye ningún informe,
fuente LaTeX, figura del informe, guion ni documento de auditoría o desarrollo.

## Contenido

- Código compartido y puntos de entrada Python en la raíz.
- Carpetas 01 a 09: componentes del TP 1 y ejecución/monitoreo PAPER.
- `Parte_2/` y `simulaciones/`: BS, IBT, griegas, Monte Carlo, réplica y stress.
- `pruebas/`: pruebas del código.
- `08_Paper_trading/corridas_api/` y `corridas_anteriores/`: capturas de mercado,
  tasas y metadatos de ejecución. Se conservan las 5.556 capturas originales.
- `Resultados/`: resultados finales de calibración, modelos, cobertura, stress,
  backtest y paper trading; se excluyen los ensayos y diagnósticos de desarrollo.
- `Bibliografia esencial/`: los cuatro papers usados como fuentes del código.
- `Entregables/TP1_Presentacion.pptx`: presentación original de Parte 1.
- `Entregables/AI_LOG.md`: registro de uso de IA.
- `Entregables/IA_LOG_interacciones_recuperadas_20261127.md`: prompts y respuestas
  recuperados. `AI_LOG_antecedentes.md` conserva la bitácora histórica anterior.

El IA log declara los huecos del historial y el alcance de los adjuntos. Los
enlaces y rutas de sus interacciones históricas describen esas sesiones; los
informes mencionados allí se excluyeron de esta entrega por pedido del grupo.

## Uso local

Python 3.12. Desde esta carpeta, en PowerShell:

```powershell
py -3.12 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r .\requirements_parte2.txt
& .\.venv\Scripts\python.exe .\experimento_monte_carlo.py --semilla 2026
& .\.venv\Scripts\python.exe .\ibt_mapf_parte2.py --modo analisis --no-enviar --modelo bs
```

Monte Carlo utiliza parámetros ilustrativos. El análisis usa una captura local.
`claves_alpaca.py` incluye sus tres campos vacíos. La operación conectada requiere
credenciales propias; las guías de ejecución son `CORRER.md` y `CORRER_HESTON.md`.
Para revisar localmente usar explícitamente `--modo analisis --no-enviar`.

No se incluyen entornos virtuales, cachés, bases operativas, claves, logs de
consola, respaldos, informes ni herramientas para generarlos. El manifiesto
SHA256 permite comprobar los archivos; no se ejecutó el bot al depurar la entrega.
