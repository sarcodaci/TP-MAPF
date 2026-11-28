# Butterfly: deteccion y ejecucion multileg PAPER

El recorrido activo esta completo en _api/butterfly.py y api_alpaca.py: detector, revalidacion, envio, reconciliacion y cierre por paquete. Se invoca desde ibt_mapf.py. No necesita que el arbol calibre para detectar una inconsistencia de convexidad.

## Que se envia

Solo calls estandar del mismo subyacente/vencimiento, strikes equidistantes K1<K2<K3. Dos sentidos:

- Larga 1:-2:1: ask(K1)-2*bid(K2)+ask(K3). Se considera candidata si el debito es negativo y el credito supera comisiones estimadas de apertura/cierre mas la ganancia minima. Payoff ideal al vencimiento entre 0 y ancho.
- Inversa -1:2:-1: -bid(K1)+2*ask(K2)-bid(K3). Se exige credito superior al ancho mas costos y ganancia minima. Payoff ideal entre -ancho y 0.

El precio limit firmado se redondea hacia abajo al centavo, preservando el credito minimo. Los costos son 8 contratos-lado por paquete (4 abrir y 4 cerrar) por la comision supuesta; no son tarifas de la cuenta. No se descartan las violaciones estaticas antes de buscar: son justamente la inconsistencia investigada. Si no existe candidata, no inventa una operacion.

Los butterflies_TICKER.csv previos siguen describiendo butterflies de debito positivo exploratorias. No son arbitrajes por si mismas y no se ejecutan por ese solo hecho. El nuevo detector produce butterflies_arbitraje.json directamente desde el snapshot limpio, antes del filtro de no-arbitraje del arbol.

## Configuracion actual

En `ibt_mapf_parte2.py` estan activas las dos busquedas en el mismo ciclo:
`butterfly_arbitraje=True` busca inconsistencias de payoff en calls directamente
en las cotizaciones, y `butterfly_modelo_bs=True` busca butterflies de calls/puts
y verticales de credito con ventaja contra B&S. La primera conserva sus
candidatas aunque falle la calibracion de B&S. Ambas pasan juntas por una sola
evaluacion de apertura, con prioridad para las inconsistencias de payoff;
comparten reservas y bloqueo de patas ocupadas, tambien en vista previa.
El resumen muestra ambos conteos y el origen de cada decision. Se conservan
`butterflies_arbitraje.json` y `paquetes_bs.json` como registros de cada busqueda.
`butterfly_arbitraje=False` permite dejar solo la busqueda B&S. Si esa opcion no
esta definida, se conserva la seleccion anterior segun `butterfly_modelo_bs`.

En CONFIG de ibt_mapf.py:

- estrategia_paper='mixta': evalua butterfly y compras del modelo con cobertura. 'butterfly' ejecuta solo este detector, sin calibrar el arbol; 'modelo_cubierto' usa el camino del modelo.
- butterfly_habilitada=True. El envio usa ENVIAR_ORDENES: True envia a PAPER, False genera vista previa. No requiere otro script ni activar una segunda confirmacion.
- butterfly_max_paquetes=1, butterfly_max_abiertas=3, butterfly_presupuesto_usd=1000.
- butterfly_ganancia_min_usd=5, butterfly_comision_contrato=0.65, butterfly_stop_usd=50.
- quotes de como maximo 60 segundos, desfase entre patas de como maximo 2 segundos, profundidad para la proporcion completa, open interest de al menos 100 y de fecha reciente. Se revalidan contratos y quotes antes del POST.

Las reservas de capital y el cupo diario se comparten con el camino de compras del modelo. No se reutilizan contratos ocupados. Se reserva ancho*100 mas costos por paquete aunque el payoff teorico sugiera una ganancia; el credito no se trata como presupuesto extra. Las operaciones del modelo pueden quedar bloqueadas mientras la cuenta tiene shorts de paquetes: se conserva el control existente sobre nuevas compras y sigue el monitoreo multileg.

## Ordenes y monitoreo

Apertura: POST /v2/orders con order_class='mleg', qty=paquetes y tres legs con ratios 1:2:1. Sin symbol ni side en el padre. Limit negativa significa credito. No manda patas sueltas. Requiere nivel de opciones >=3, cuenta activa, permisos y poder de compra. Que la API soporte mleg no garantiza que acepte una estructura o precio particular; registra los rechazos sin cambiar la orden por patas separadas.

Las tablas bf_paquetes y bf_ordenes de paper_ordenes.sqlite3 conservan identificadores, payloads, fills y respuestas por cuenta. Journal antes del POST; respuestas inciertas se reconcilian por client_order_id, sin reenvio automatico. Cuenta las patas efectivamente ejecutadas y comprueba la proporcion del paquete. Una apertura parcialmente ejecutada queda supervisada y no genera un cierre que compita con lo pendiente.

El cierre invierte las tres patas en otra mleg completa (sell_to_close/buy_to_close). Se solicita al alcanzar beneficio neto liquidable, stop del paquete o fecha de cierre anterior al vencimiento. El calculo usa fills por pata, bid/ask para liquidar y comisiones estimadas. No calcula PnL a partir del credito propuesto como si fuera un fill.

No cancela ninguna limit por tiempo ni al detener. DAY conserva el vencimiento de sesion de Alpaca. Mientras hay una orden de paquete pendiente no duplica ni envia otra de cierre. Si una orden de cierre se rechaza, requiere revision; no crea reintentos en bucle.

Estado: TP_MAPF/09_Monitoreo_y_stop_loss/estado_butterfly.json. Si faltan patas o la posicion difiere del journal (posible asignacion anticipada/manual), bloquea nuevas decisiones para ese paquete y reporta la inconsistencia. No liquida acciones ni opciones ajenas automaticamente. El proceso debe estar activo; al terminar CICLOS el monitoreo termina.

## Limites de la afirmacion de arbitraje

Son candidatas por payoff teorico, no una garantia de ganancia. Las opciones sobre acciones son americanas: asignacion anticipada, dividendos, financiacion transitoria, margen y riesgo de ejecucion pueden cambiar el resultado. El cierre anticipado tampoco garantiza conservar el piso de payoff del vencimiento. Esas contingencias no se resuelven simplemente llamando mleg.

Con feed indicative se admite el envio al simulador para probar la integracion, pero se etiqueta evidencia='simulacion_indicative'. Ni sus quotes ni los fills de Alpaca paper prueban arbitraje explotable en un mercado real. OPRA tampoco garantiza fills ni elimina asignacion.

## Verificacion de esta implementacion

Pruebas automatizadas: deteccion de creditos, rechazo de debitos ordinarios, sincronizacion, nivel de cuenta, presupuesto, revalidacion, vista previa, envio conjunto, idempotencia, POST incierto, fills parciales, cierre completo, PnL y discrepancias de posiciones. Tambien se prueba la entrada de ibt_mapf/api sin depender de la calibracion.

Replay local de la ultima foto disponible: 2338 filas, 0 candidatas con estos filtros; ver verificacion_butterfly_local.json. No es una consulta de oportunidades actuales.

La comprobacion read-only de Alpaca encontro credenciales de otra cuenta distinta a CUENTA_PAPER_ESPERADA. No se cambiaron claves ni cuenta esperada, ni se enviaron ordenes. La aceptacion y fills en la cuenta prevista quedan pendientes de cargar sus credenciales y verificar nivel 3.

Referencias oficiales consultadas:
- https://docs.alpaca.markets/us/docs/options-level-3-trading
- https://docs.alpaca.markets/us/reference/postorder
- https://docs.alpaca.markets/us/docs/paper-trading
