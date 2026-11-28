# Replica binomial y cobertura de opciones

El codigo ahora calcula la replica por nodo en ibt_mapf.py (replicar_ibt), la incluye en senales/plan y exporta replicas_nodos_TICKER.csv para senales con plan aprobado en las corridas paper. La replica es local y dinamica: no basta comprar las acciones una vez.

## Signos y carry

Sin dividendos: Delta=(fu-fd)/(Su-Sd), B=exp(-r*dt)*(fd-Delta*Sd). B es caja actual; B<0 significa financiarse y B>0 invertir efectivo.

El arbol usa forwards de mercado. Con g=F(t+dt)/F(t), delta_terminal=(fu-fd)/(Su-Sd), Delta_actual=delta_terminal*g/exp(r*dt). La equivalencia supone carry determinista reinvertido. Se exportan ambas deltas y carry_implicito; no asumir que ese carry es el dividendo efectivo del broker. Se comprueba Delta*S+B=valor de continuacion. Si conviene ejercicio americano se marca ejercicio=True: no se identifica la replica de continuacion con el ejercicio inmediato.

Para n contratos de multiplicador 100 y posicion opcion q (+1 comprada, -1 vendida), acciones de cobertura=-q*n*100*Delta y caja teorica=-q*n*100*B. Opcion comprada barata: vender replica. Opcion vendida cara: comprar replica. El efectivo real al abrir depende del precio ejecutado de opcion/accion; la diferencia con B es parte del edge inicial, no un deposito adicional a inventar.

## Alcance Alpaca

_api/cobertura.py administra acciones en un journal SQLite separado, por cuenta. Lee fills propios de opciones, cubre cantidad neta ejecutada (incluye parciales), agrega por ticker, redondea a acciones enteras y ajusta cuando hay nuevas deltas. Desarma acciones cuando se confirma el cierre de opciones. Una limit de opciones pendiente no se cuenta como fill. No cancela ordenes.

CONFIG contiene cobertura_delta=True, enviar_cobertura=True y tipos_opcion_cobertura=["put"]. Desde el 02/11/2026 solo las puts LONG individuales generan acciones; las calls LONG quedan sin hedge. La selección se aplica al plan, preflight, reserva, rebalanceo y replay histórico. Las patas protectoras de verticales y butterflies no cambian. Una call abierta del mismo ticker no exige delta ni bloquea el hedge de una put. El envio de acciones al simulador se habilita al ejecutar con ENVIAR_ORDENES=True; False conserva todo el recorrido en vista previa. No se enviaron ordenes para validar estos cambios. El monitor debe estar activo; no hay cobertura atomica entre opcion y accion, y una limit de acciones puede no llenarse. No se garantiza exposicion neutral en todo momento.

Las acciones propias anteriores se ajustan hacia el objetivo agregado de puts; si solo quedan calls, el objetivo de acciones es cero. Solo se ajustan posiciones conciliadas con fills del journal y sin órdenes pendientes. Una discrepancia, acción manual, asignación o POST incierto sigue bloqueando el ticker. La política no autoriza opciones short individuales. Una put comprada y una call comprada arriesgan la prima pagada (más costos); cubrir delta agrega operaciones y riesgo de acciones, no garantiza ganancia.

Con envio de cobertura habilitado se comprueba operabilidad/ETB y presupuesto de ambas patas antes de una nueva opcion. Es un preflight conservador, no un motor completo de margen. Limites, rechazos y fallos del broker pueden impedir cubrir una opcion que ya se ejecuto.

Bloquea cobertura ante acciones ajenas/asignaciones, discrepancias broker-journal, delta vieja/no confiable, ejercicio inmediato, prestamo ETB no disponible, ordenes pendientes, respuesta incierta o limite nocional. No reintenta automaticamente un hedge rechazado. Los estados se escriben en 09_Monitoreo_y_stop_loss/estado_cobertura.json; requieren revision humana si estan bloqueados. Los modos paper y monitoreo recalibran deltas en cada ciclo de mercado abierto. La cobertura se habilita despues de actualizar; una calibracion fallida no conserva deltas anteriores. Al superar max_edad_delta_segundos se bloquean nuevos ajustes.

B se contabiliza como caja/financiacion; no se manda una orden ficticia de bono ni se usa un ETF como si fuera efectivo libre de riesgo. No se automatiza la apertura de opciones short: las restricciones de Alpaca para covered calls/cash-secured puts no equivalen a una replica con Delta acciones. El lado caro se calcula en el plan pero sigue sin enviarse. El tratamiento de ejercicio anticipado/dividendos discretos requiere ampliacion antes de declarar replica exacta de opciones americanas reales.

## Comparacion historica y costos

VALIDACION['cubrir_delta']=True habilita un overlay de acciones sobre las mismas operaciones de opciones del evaluador IS/OOS. Selecciona por PnL marcado cubierto solo en IS y mantiene reglas en OOS. Requiere panel con underlying_bid, underlying_ask y dividendo_intervalo (importe por accion en ese intervalo; cero explicito si no hubo). Los valores deben ser conocidos en cada captura, consistentes entre contratos del mismo ticker y contener eventos de dividendos una sola vez.

El overlay rebalancea con deltas del modelo, usa bid/ask para acciones, aplica comision por accion, tasa de deuda, alquiler de shorts y flujos de dividendos con signo. Tasas configurables, inicialmente supuestas 10% borrowing, 3% shorting, 0% caja y USD 0.005 por accion; NO son tarifas actuales verificadas de la cuenta. Costos ACT/365 simples. Ver costo_carry(). Reporta PnL sin cobertura y cubierto, costos y drawdown; PnL realizado de opciones se identifica por separado. Tasas/dividendos se contabilizan en la simulacion, no se inyectan al saldo de Alpaca.

Es una comparacion de cobertura de las mismas operaciones, sin simulacion de margen/locates, cola, latencia, recalls o ejecuciones parciales de acciones. No demuestra que el paquete completo hubiera sido ejecutable. Falta historial con estos campos para obtener resultados reales; no se fabricaron precios de acciones a partir del cierre. Arbitraje dentro del arbol no garantiza ganancia fuera del modelo, con costos, saltos, dividendos y rebalances discretos.

## Referencias verificadas 10/09/2026

- https://docs.alpaca.markets/us/docs/options-orders : covered calls requieren 100 acciones por contrato; cash-secured puts requieren garantia.
- https://docs.alpaca.markets/us/docs/paper-trading : no simula borrow fees ni dividendos y tiene limitaciones de fills/profundidad.
- La consigna, Parte 1 punto 6, exige costos de transaccion y borrowing/shorting. No exige literalmente una estrategia Delta*S+B; esa es la estrategia de replica que se esta agregando.
