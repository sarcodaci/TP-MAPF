# AI log - registro parcial de esta reorganizacion

## 26/10/2026 - Pedido de quitar topes

El usuario pidió: «sacame todas las limitaciones y hacemoe pasos mar cortos».
Ante la distinción entre acortar comandos y quitar topes del código, respondió:
«Quitar topes de dinero y cantidad del código».

Se reemplazaron topes locales por None, manteniendo la validación de valores
finitos si se proporcionan explícitamente. Sizing automático por book y fondos
de opción/hedge; journal sin cupos monetarios/de cantidad; fondos reservados por
ciclo; nuevas entradas sobre hedge conciliado. Se mantuvieron identidad PAPER,
permisos, liquidez, calidad, stops e idempotencia. No hubo envíos ni cambios de
cuenta remotos. Se agregaron regresiones y CORRER.md con dos comandos. Evidencia
y respaldo del estado anterior: Resultados/sin_topes_20261026/.

Esta entrada es resumen; no sustituye el historial integral de interacciones.

## 26/10/2026 - Reparación posterior a la auditoría

Prompt del usuario, textual:

> Ahora que este informe detallado de la entrega ponete manos a la obra y arregla todo lo que puedas y luego volveme a armar el informe con las cosas que faltan y no cometas errores

Tarea delegada: corregir los problemas verificables del proyecto y volver a
informar lo pendiente. La autorización proviene de la solicitud anterior;
no se infiere autorización para cambiar permisos o posiciones del broker.

Respuesta y trabajo realizado (resumen, no transcripción integral): respaldo
del código y del journal; control de short de cuenta/configuración, reducción
de riesgo y reserva por ticker; identidad y metadatos por modelo, FIFO y deltas
del modelo propietario; rutas y entrada antigua unificadas; replay BS/IBT con
IS/OOS y costos identificados; stop consistente; monitoreo continuo con latidos
y bloqueo de entradas ante fallo de descarga; conciliación de actividades y
ejercicios; stress long BS/IBT con límites informados; instrucciones, narrativa,
guion e informe de estado actualizados. Se usaron herramientas de código y
fuentes oficiales de Alpaca. No se delegó a subagentes en esta reparación.

Validación: 190 pruebas distintas aprobadas; pip check sin incompatibilidades.
Análisis sobre 165 contratos y callback offline de 1.852 filas; EOG continúa
excluido por calidad. Conciliación real exclusivamente GET: nueve cierres,
dos ejercicios y 200 MPC, con cantidades y costo coincidentes. Bruto realizado
−2.816 USD, no realizado +11.068 USD; cargos agregados separados. El stress
incluye 72 casos; el IBT congelado sale de grilla en una fracción importante de
caminos, lo que queda explícito en su estado y no permite declarar ganador.
Vista previa PAPER en mercado cerrado: sin órdenes. No se modificaron permisos,
posiciones ni órdenes remotas. Los reportes no editaron los fills históricos.

Pendientes: recuperar panel/código de la grilla original, validar OOS, ejecución
cubierta efectiva, costos netos y atribución del hedge, mejorar stress operativo,
PPTX final, PDF consolidado e historial integral de IA. El guion y la narrativa
son documentos de trabajo. El informe vigente está en
Entregables/INFORME_ESTADO_ACTUAL.md; evidencias en Resultados/reparacion_20261026/.
Este registro sigue siendo parcial frente a lo exigido por la consigna.

Se generó también Informe_de_verificacion_26_10_2026.pdf desde el informe vigente,
con seis páginas renderizadas e inspeccionadas. Se verificó texto presente y
ausencia de palabras fuera de márgenes. Es un informe técnico de estado, no el
documento académico definitivo con los resultados que todavía faltan.

## 26/10/2026 - Auditoría de cumplimiento y estado operativo

Solicitud del usuario: verificar el cumplimiento de la consigna, las correcciones
del profesor, el uso de la bibliografía, la preparación para Alpaca y el funcionamiento.
El usuario reenvió en el chat la devolución docente original de siete puntos.
Esta entrada resume la intervención; no reemplaza la transcripción completa.
La tarea delegada fue la verificación y el contraste de evidencia.

Respuesta y trabajo realizado: se encontró la consigna original en Descargas y la
presentación de Parte 1 en Documentos. Se contrastaron código, cuatro PDF, 30
snapshots y SQLite de solo lectura. Pasaron 162 pruebas; pip check sin conflictos.
Se reprodujo el análisis de 165 contratos y el stress avanzado de cuatro tickers.
Se consultó Alpaca PAPER solo con GET, sin enviar/cancelar órdenes ni cambiar
configuración. Se comprobó ausencia de fills de hedge, short deshabilitado y 200
MPC asociados a ejercicios de calls compradas por el bot. Se reprodujo con API
ficticia que el preflight no bloquea la falta de permiso de short de la cuenta.

Resultado: cumplimiento parcial. Pendientes de backtest con costos corregidos,
IS/OOS, conciliación, competencia por modelo y entregables finales. Informe y
evidencias: Resultados/auditoria_20261026/INFORME_VERIFICACION.md. No se modificó
el código de estrategia ni el broker. Este registro y los anteriores siguen
siendo parciales frente al AI log integral pedido por la consigna.

Actualización documental del 14/10/2026: a pedido del usuario se incorporó el
apartado «1. Incorporación del feedback recibido en la presentación de la Parte
1 al proceso» en `correcciones_profesor.md`. Resume cambios y verificaciones ya
realizados y distingue las validaciones operativas pendientes. No se modificó
código ni se ejecutaron pruebas nuevas para esta edición de texto.

Fecha: 10/09/2026. Asistente: Codex (OpenAI).
Este registro NO reemplaza el historial completo requerido por la consigna. Las respuestas de abajo son resumenes identificados como tales, no transcripciones integrales.

## Solicitud actual (texto del usuario)

> Bueno para cuchame acordate que seguimos con el TP me fui a la mierda con la interfaz no es lo que queria borralo no queria eso quiero solo un codigo de python que una a todos y yo de ahi pueda mover cosas es decir lo maximo de plata que puede invertir los intervalos cantidad maxima de trades y cosas asi muy basico y en python. Ademas acordate que seguimos en el TP no nos podemos ir tan a la mierda ya lo de poner el API en alpaca era una banda volveme a crear una carpeta con todo la info y organizame todo por puntos del TP. Ademas creame un pdf con la explicacion de que hace cada cosa

## Respuesta y trabajo realizado (resumen)

Se leyo la consigna. Se elimino la interfaz creada en la intervencion anterior, se preparo TP_MAPF con carpetas 01 a 09 correspondientes a la Parte 1 y los seis puntos futuros de la Parte 2. tp.py es la entrada con parametros basicos editables. Se reutilizo el modelo binomial 2.0 del grupo, se agregaron limites para propuestas locales y monitoreo de un registro manual, sin API ni envio de ordenes. Se preservaron datos y evidencia anterior. Se creo una guia PDF y pruebas de limites/stop.

## Por que se delego

La tarea solicitada a la IA fue la organizacion de archivos, la integracion tecnica y la documentacion del codigo. Esta descripcion se basa en el pedido; no atribuye al grupo razones adicionales que no haya expresado.

## Antecedente visible (resumen, no transcripcion)

En la intervencion anterior se habia pedido organizar el proyecto y agregar liquidez, stop loss e interfaz Python. El usuario indico luego que habia un modelo nuevo. Se integro el modelo 2.0 y se creo una interfaz grafica; la solicitud actual corrige ese alcance y pide eliminarla.

## Pendiente para entregar

Agregar el historial completo de prompts y respuestas de las interacciones anteriores, y las razones del grupo para delegar cada tarea. El PDF es una guia tecnica, no el documento final del semestre.

## Correccion posterior: archivos nuevos y API

El usuario aclaro que la ejecucion API debe conservarse y que los archivos de base son descargar_datos e ibt_mapf, con sus mejoras nuevas. Se recibieron inicialmente vacios y luego completos. Se respaldaron los originales y se integraron descarga intradiaria, callbacks del modelo nuevo, plan global, trazabilidad, envio paper y stops persistentes. La entrada actual es ibt_mapf.py en la raiz; tp.py ya no es la entrada activa. Se aprobaron 34 tests y una calibracion completa sobre COP sin conexion al broker. La validacion de las claves de la cuenta nueva queda para el usuario, sin compartir secretos por chat. Este texto es un resumen y no reemplaza la transcripcion completa.


10/09/2026: se completo detector de inconsistencias de butterfly separado del modelo, ejecutor/monitor mleg paper, reservas compartidas, pruebas de idempotencia/cierre y documentacion. Se habilito la cobertura de fills bajo ENVIAR_ORDENES. Prueba de conexion read-only bloqueo por cuenta distinta; no hubo envios ni cambio de cuenta esperada. Este resumen no reemplaza el historial de interacciones.

## 13/10/2026 - Primera implementacion de la parte 2

Solicitud resumida: comenzar a programar a partir de los cuatro PDF de
Bibliografia esencial, usar el trabajo previo como referencia y crear un archivo
Python nuevo conservando las variables del anterior. El usuario pidio continuar
despues de una interrupcion. Este apartado es un resumen, no una transcripcion.

Se creo ibt_mapf_parte2.py y se reutilizo ibt_mapf.py sin modificarlo. CONFIG
conserva sus claves; PARTE2 agrega parametros de simulacion. Se implementaron
Black-Scholes europeo, cinco griegas, Monte Carlo antitetico, ajuste de Leland,
replica discreta con costos y comparacion con el IBT existente. La IA se utilizo
para traduccion de formulas a codigo, integracion y pruebas; se delegaron la
inspeccion de datos, revision matematica y elaboracion de pruebas independientes.

Decisiones tecnicas: misma fecha/plazo/forward para comparar modelos; sigma ATM
unica por vencimiento, no IV individual; griegas a carry fijo; error estandar MC
sobre promedios de pares; costo Leland por lado (factor 2 respecto del costo
round trip del paper); caja autofinanciada y carry reinvertido; apertura y
liquidacion incluidas. Se separan precios europeos y proxy americano; se informan
metricas de cobertura con prima propia y con igual prima BS. La sensibilidad
paralela a IV no implementa los gadgets locales de Kani-Derman-Kamal. Los costos,
shocks y frecuencias son supuestos declarados, no datos empiricos de los PDF.

Verificacion ejecutada: 19 pruebas de pruebas/test_parte2.py aprobadas; test
original de IBT contra CRR con volatilidad constante aprobado para N=5,10,20,40.
Corrida final 20261013T231738_831959Z: snapshot local de 10/09/2026, 138 contratos
(COP 30, EOG 28, MPC 37, VLO 43) y 72 combinaciones de cobertura/escenario.
Se comprobaron finitud, signos de costos, prima de ejercicio no negativa y hash
del codigo usado. Estado completado para los cuatro tickers; sin conexion ni
envio de ordenes. La sensibilidad de VLO queda no disponible porque el bump
positivo genera probabilidades invalidas; su arbol base pasa el control de
calidad. Las corridas previas se conservaron como evidencia de depuracion.

No se ejecuto la suite historica completa con referencias obsoletas. La
comparacion es in-sample sobre quotes indicativas y los stress tests son
simulaciones bajo Q; no se declara backtest/OOS ni rentabilidad empirica.
Dependencias verificadas y uso documentados en requirements_parte2.txt y
Parte_2/LEEME.md. Los resultados registran configuracion y hashes de datos,
codigo y bibliografia para reproducibilidad.

## 14/10/2026 - Integracion PAPER y experimento Monte Carlo

Solicitud resumida: conectar la parte 2 con Alpaca, ejecutar desde PowerShell,
tomar datos al iniciar y crear un archivo separado para el experimento Monte
Carlo. Las correcciones del profesor se revisaran despues. Este registro es un
resumen de la intervencion, no una transcripcion completa del chat.

Se agregaron alpaca_parte2.py, ejecutar_parte2.ps1 y experimento_monte_carlo.py;
ibt_mapf_parte2.py incorpora modos de consola. Se conserva ibt_mapf.py sin
cambios (SHA256 3a9b89880d4932024b5a116b445eb2fd1085491dd4a2ec8e5e957271a0d8217b).
Se reutilizaron el ejecutor, journal, limites y stops anteriores. El envio es
PAPER, desactivado por defecto y sujeto a identidad de cuenta. El presupuesto
de primas y el limite nocional de cobertura se documentaron por separado.

Decisiones: descargar en cada ciclo sin respaldo silencioso a CSV antiguos;
seleccionar vencimiento comun observado; exigir tasa no futura y reciente;
conservar timestamps intradiarios de spot/quotes y limitar su edad/desfase por
feed. Los modelos de delta se reemplazan por cuenta en cada ciclo, y la
cobertura solo se habilita despues de la recalibracion. Monitoreo actualiza
deltas sin abrir opciones. Se conservaron los fills vencidos del journal,
distinguiendolos de posiciones vigentes y posibles acciones por asignacion.
La edad del modelo considera el dato mas antiguo de superficie y subyacente.

Monte Carlo usa semillas SeedSequence independientes, pares antiteticos para
precio y caminos comunes BS/Leland dentro de cada replica de cobertura. Ambas
estrategias usan prima inicial BS; se descuenta la prima adicional de Leland
capitalizada. Los IC de diferencias se calculan entre replicas independientes.
Se registran configuracion, versiones y hashes. Es un experimento simulado;
el snapshot unico no permite atribuirle resultados de backtest historico/OOS.

Verificacion realizada: conexion real de solo lectura a Alpaca PAPER, cuenta
ACTIVE; ningun envio al broker. El comando actualizar bloqueo correctamente
el mercado cerrado a las 13:23 UTC y anuncio apertura 09:30 America/New_York.
El adaptador se valido tambien offline con datos originales del 10/09/2026:
1813 deltas y 12 filas de plan entre los cuatro tickers, sin transmitirlas.
El experimento 20261014T132456_915118Z completo 240 replicas de precio y 180
pares BS/Leland de cobertura (360 filas); se comprobaron estados y finitud.
Las pruebas REST usan cuentas/cotizaciones ficticias y SQLite temporal.

Se delegaron auditoria independiente de matematica/integracion y pruebas del
circuito. La auditoria detecto y motivo corregir cobertura con delta anterior
y perdida del timestamp del subyacente. No se interpretaron los resultados
simulados como rentabilidad empirica. Instrucciones, dependencias y limites
quedaron en Parte_2/LEEME.md y requirements_parte2.txt.

Continuacion 14/10, sesion de mercado: 132 pruebas conjuntas aprobadas. Primera
descarga real: 2289 filas actuales; se bloqueo la calibracion porque Yahoo no
pudo renovar la tasa (CertificateVerifyError) y la tasa local era antigua.
Se corrigio bajar_tasa pasando una sesion curl_cffi con verify=True y
CURLSSLOPT_NATIVE_CA en Windows. No se desactivo la validacion TLS ni se
sustituyo la tasa por un dato inventado; se fijo curl_cffi==0.16.3 entre las
dependencias verificadas. La eleccion se fundamento en documentacion oficial
de libcurl y una consulta publica Yahoo comprobada con HTTP 200.

La corrida de analisis 20261014T192509_905947Z finalizo con captura real de
2282 filas del 14/10, tasa continua observada 0.041633 y vencimiento comun
20/11/2026. Comparo 172 contratos (COP35, EOG30, MPC55, VLO52); los cuatro
arboles y sus bumps pasaron controles. El experimento
20261014T192655_607497Z completo nuevamente 240 replicas de precios y 180 pares
de cobertura usando esa captura nueva.

La primera vista previa completa detecto un numpy.bool no serializable al
guardar modelos en SQLite/JSON. Se corrigio una conversion a bool nativo y se
agrego una prueba de serializacion sobre filas reales de la funcion. Con dos
tests TLS y ese caso adicional, se aprobaron 135 pruebas distintas en total;
se repitieron los modulos afectados. pip check no encontro incompatibilidades.
Los parametros operativos se guardan despues de la descarga para reflejar el
vencimiento y las rutas efectivamente usados.

Vista previa real final 20261014T192823_509122Z: exit code 0, enviar=False,
2280 filas descargadas, cuatro calibraciones confiables y 1852 filas de modelo.
Hubo 1849 MANTENER y 3 VENDER; ninguna COMPRAR, por lo que no se propusieron
nuevas compras. Se verificaron vencimiento/rutas efectivos en parametros.json.
El circuito de envio se probo con REST simulado; no se enviaron ordenes al
broker durante ninguna de estas verificaciones. Al terminar, el monitor quedo
inactivo, tal como informa el programa.

## 14/10/2026 - Salidas simples y Monte Carlo independiente

Pedido resumido: ordenar archivos, reducir informacion visible y separar Monte
Carlo como codigo aleatorio de prueba. Se crearon resumenes breves en Resultados/;
las nuevas corridas guardan CSV/logs/diagnosticos dentro de detalle/ y RESUMEN.txt
afuera. Las corridas anteriores conservan sus rutas y se agregaron vistas breves.
La guia extensa se archivo en Parte_2/documentacion/GUIA_ANTERIOR.md; LEEME.md
y Parte_2/LEEME.md contienen instrucciones cortas actualizadas.

Se extrajeron las formulas sin cambiar sus algoritmos a simulaciones/modelos.py.
El flujo principal ya no llama Monte Carlo ni cobertura simulada; PAPER omite
tambien la comparacion cientifica que no interviene en las ordenes. El estudio
avanzado anterior se conserva en simulaciones/experimento_completo.py. El nuevo
experimento_monte_carlo.py es una prueba independiente con parametros ilustrativos,
sin datos externos ni broker. Genera una semilla nueva por ejecucion y la informa;
--semilla permite reproducirla. Muestra BS, precio MC e IC de simulacion, sin
presentarlos como backtest. Mantiene pares antiteticos y su error estandar correcto.

Verificacion: 61 pruebas relevantes aprobadas; pruebas de separacion MC, resumen
PAPER con REST simulado, reproducibilidad y formulas. Prueba independiente ejecutada
con semilla fija y aleatoria. Analisis offline completo de cuatro tickers terminado,
con llamadas MC/cobertura reemplazadas por errores de prueba para confirmar que
no se ejecutan; salidas separadas verificadas. El estudio avanzado encuentra el
nuevo formato. Sintaxis verificada. ibt_mapf.py conserva su hash original. No hubo
envios ni consultas nuevas al broker durante esta reorganizacion.

## 2026-10-14 — Devolucion docente

Pedido: revisar y mejorar Parte 2 segun los siete comentarios del profesor.
Cambios incrementales: margen CRR N/200 por contrato, separando discretizacion
y diferencia entre modelos; revalidacion contra ask antes de preparar compras;
vencimientos desde diciembre; stop con ultimo trade/barra cerrada cuando falta
bid valido. Se mantienen limites de edad y se registra la fuente del control.
Corregida una carrera temporal: el reloj para validar la quote de acciones se
lee despues de recibirla. La cobertura continua basandose en fills y conserva
el bloqueo ante posiciones ajenas o asignaciones sin reconciliar.

Nuevo auditar_modelo.py: lectura SQLite sin escritura, aislamiento por cuenta
y prefijo, FIFO de fills acumulados, opciones y hedge separados; costos medianos
de snapshots previos al corte; escenarios short hipoteticos con cotizaciones
posteriores a disponibilidad de la senal. Se persiste senal_generada_utc para
nuevas corridas; en archivos antiguos se usa mtime conservador. No se atribuye
retrospectivamente hedge agregado a opciones individuales ni se inventa P&L de
vencimiento/asignacion. Los costos estimados son sensibilidad separada; el
backtest con bid/ask observados no recibe nuevamente el spread.

Reparadas referencias obsoletas de tests al CLI y raiz actual; restablecidas
funciones locales de plan/monitoreo que sus tests exigian. Indices 01 a 06
referencian implementaciones existentes sin duplicar algoritmos. Documentado
monitoreo y texto de conclusion en correcciones_profesor.md; no habia PPTX.

Validacion: 162 tests offline aprobados, con casos sinteticos de corte temporal,
aislamiento de cuentas, FIFO parcial/short, fallback obsoleto/futuro, vencimiento
minimo y revalidacion de edge. Analisis real local: 165 contratos de cuatro
tickers; referencias numericas finitas. EOG queda no confiable por overrides.
Auditoria: 30 snapshots, solo tres fechas; 50 buckets de spread, 78 escenarios
de venta con entrada/salida entre 171 senales. No es una nueva validacion IS/OOS.
No se enviaron ordenes ni se consulto al broker en esta revision. El archivo
ibt_mapf.py conserva SHA256 3A9B89880D4932024B5A116B445EB2FD1085491DD4A2EC8E5E957271A0D8217B.
