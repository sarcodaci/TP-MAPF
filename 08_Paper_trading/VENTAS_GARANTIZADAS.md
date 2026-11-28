# Ventas individuales en PAPER

`ibt_mapf_parte2.py` habilita `ventas_garantizadas=True`. El mismo comando
`--modo paper --modelo bs --perfil operativo --enviar` evalua las senales
VENDER, despues de los paquetes y las compras.

- Put: exige efectivo libre por strike × 100 × contratos, sin descontar prima.
- Call: exige 100 acciones existentes y libres por contrato. No compra acciones
  para habilitar la venta ni toma prestadas las administradas por el hedge.
- Cantidad predeterminada: un contrato por senal; `--contratos` permite indicar
  otra cantidad, siempre limitada por garantias, profundidad y limites locales.
- No abre opciones descubiertas. Descuenta garantias de posiciones y ordenes
  existentes; espera si hay ordenes de paquetes pendientes sin poder conciliar.
- Usa cotizacion reciente, contrato estandar, modelo B&S fiable, filtros de
  liquidez y ventaja neta. Comparte presupuesto diario y numero de aperturas.
- Persiste el intento antes del envio. Un POST incierto bloquea nuevas entradas
  hasta conciliar por su identificador; no se reenvia automaticamente.
- Recompra cantidades propias por vencimiento, aumento de prima del 50%
  (`stop_pct_short`) o reduccion del 50% (`take_profit_short`). Son disparadores
  supervisados, con orden LIMIT DAY: no garantizan ejecucion ni perdida maxima.
- Una asignacion o cierre externo se informa para revision. El bot no atribuye
  automaticamente las acciones resultantes ni vuelve a abrir ese contrato.
- `--no-enviar` solo propone. Si hay compras/paquetes virtuales en ese ciclo,
  omite ventas individuales para evitar reutilizar sus garantias simuladas.

Los resultados aparecen en `resultado.json`, el resumen habitual y
`09_Monitoreo_y_stop_loss/estado_ventas_garantizadas.json`.
Se conserva el control de identidad de la cuenta PAPER.
