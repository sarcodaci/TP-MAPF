# IA log — TP 1 y TP 2

Actualizado el 27/11/2026. Asistente identificado en los registros: Codex (OpenAI). No se acredita una versión de modelo específica para las sesiones anteriores.

## Alcance de este registro

Este documento reúne la asistencia de IA verificable en la bitácora histórica del proyecto, los informes de cambios conservados y 18 chats recuperados. La cronología distingue los mensajes recuperados de los resúmenes históricos; la etapa del 10/09 no se localizó como transcripción y se conserva únicamente como antecedente resumido. Las descripciones de pruebas son resultados registrados en esas fechas, no ejecuciones nuevas realizadas al preparar esta entrega. Las cantidades de pruebas de distintas intervenciones se superponen y no deben sumarse.

En la entrega, este registro se guarda como `Entregables/AI_LOG.md` y la bitácora original se conserva como `Entregables/AI_LOG_antecedentes.md`. El anexo `IA_LOG_interacciones_recuperadas_20261127.md` contiene 121 turnos recuperados de 18 chats con sus prompts y respuestas finales, cuando existen. No incluye razonamiento interno ni salidas de herramientas. No se presenta como historial integral de todas las interacciones del proyecto. Las referencias siguientes a `Entregables/AI_LOG.md` como fuente histórica corresponden a esa bitácora original, renombrada en la copia de entrega.

## Uso de IA y responsabilidades

Se utilizó IA para organizar archivos, traducir fórmulas a Python, integrar módulos y Alpaca PAPER, revisar implementación matemática, construir pruebas y replays, analizar evidencia archivada y redactar documentación e informe académico. En varias intervenciones se utilizaron subagentes para revisiones independientes de matemática, datos, pruebas e informe; la bitácora señala expresamente que la reparación del 26/10 no utilizó subagentes.

Las razones de delegación que pueden verificarse son las tareas técnicas y documentales solicitadas en los mensajes. No se atribuyen al grupo motivos personales ni una revisión humana posterior que no esté documentada. El código previo, los datos y el archivo Heston aportado fueron insumos del usuario; la bitácora no permite reconstruir exhaustivamente la autoría de cada línea ni de cada decisión académica. La interpretación final, la elección del modelo y la revisión de la entrega corresponden al grupo.

## Cronología documentada

### 04/09/2026 — Fuentes de datos para la consigna

**Tarea delegada/razón verificable:** Evaluar qué fuentes podían suministrar los datos exigidos por la consigna. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

El chat «Datos de opciones yfinance» conserva tres consultas sobre datos históricos de opciones y subyacentes, proveedores alternativos y Alpaca. Las respuestas compararon posibilidades y limitaciones y propusieron calcular IV a partir de precios observados. Son recomendaciones históricas recuperadas, sin revalidación actual de productos, precios ni permisos; el anexo conserva su texto original.

### 10/09/2026 — Organización e integración del TP 1

**Tarea delegada/razón verificable:** Organizar e integrar el código del TP según el pedido resumido en la bitácora. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

Solicitud registrada: sustituir una interfaz por un conjunto de Python sencillo, organizar el material por los puntos del TP y explicar qué hace cada componente. Una aclaración posterior pidió conservar la ejecución por API y utilizar `descargar_datos.py` e `ibt_mapf.py` como base.

Trabajo resumido en la bitácora: organización en carpetas 01 a 09, integración del modelo binomial aportado, controles y monitoreo; después, descarga intradiaria, callbacks, trazabilidad, ejecución PAPER y stops persistentes. Se añadió detección de inconsistencias de butterfly, ejecución multileg y reservas compartidas.

Validación histórica registrada: 34 pruebas y calibración local COP sin conexión al broker para una de las integraciones. La comprobación posterior de identidad de cuenta bloqueó una cuenta distinta. Estas cifras describen intervenciones concretas y no constituyen una aprobación actual de la suite completa. Fuente: `Entregables/AI_LOG.md`.

### 14/09/2026 — Organización sin añadir contenido

**Tarea delegada/razón verificable:** Ordenar el material sin agregar contenido ni alterar su funcionamiento. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

El chat «Ordena el TP sin agregar contenido» documenta la solicitud de reorganizar consigna, informe y código conservando su contenido y funcionamiento. El prompt y la respuesta final se recuperaron íntegros como texto disponible y se incorporaron al anexo. No se sustituye esa solicitud por el resumen del 10/09, que corresponde a otro antecedente no localizado como chat.

### 13/10/2026 — Implementación inicial del TP 2

**Tarea delegada/razón verificable:** Programar Parte 2 con los papers y el modelo anterior como insumos. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

Solicitud resumida en la fuente: programar a partir de los cuatro PDF de bibliografía, conservar el trabajo previo como referencia y crear un archivo Python nuevo manteniendo sus variables.

Se documentan `ibt_mapf_parte2.py`, Black–Scholes europeo y griegas, Monte Carlo antitético, ajuste de Leland, réplica discreta con costos y comparación con el IBT. La revisión independiente cubrió datos, matemática y pruebas. Se identificaron decisiones sobre plazo y forward comunes, sigma ATM por vencimiento, costo Leland y caja autofinanciada.

Validación histórica: 19 pruebas de Parte 2 y benchmark IBT frente a CRR con volatilidad constante. La corrida de referencia utilizó 138 contratos y 72 combinaciones de cobertura/escenario, sin broker. La propia fuente aclara que se trató de comparación contemporánea y simulación bajo Q, sin validación histórica fuera de muestra. Fuente: `Entregables/AI_LOG.md`, sección 13/10.

### 14/10/2026 — Alpaca PAPER, Monte Carlo separado y devolución docente

**Tarea delegada/razón verificable:** Conectar e integrar Parte 2, simplificar salidas y atender la devolución docente. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

Solicitud registrada: conectar Parte 2 con Alpaca, ejecutar desde PowerShell, actualizar datos al iniciar y separar el experimento Monte Carlo. También se pidió ordenar las salidas y responder a los siete comentarios del profesor.

Se añadieron adaptador y launcher PAPER; controles de fecha y antigüedad de datos; experimento Monte Carlo reproducible con pares antitéticos; posteriormente se separó Monte Carlo del flujo operativo. La revisión docente incorporó referencias CRR N/200, revalidación frente al ask, costos históricos sin doble contabilización de spreads, escenarios hipotéticos de ventas descartadas, trazabilidad por cuenta y monitoreo con fuentes alternativas para stops.

Validaciones históricas registradas: pruebas REST con cuentas ficticias y SQLite temporal, análisis offline y vistas previas; la bitácora informa una etapa de 135 pruebas y una revisión docente posterior de 162. El experimento de referencia reportó 240 réplicas de precio y 180 pares BS/Leland de cobertura. No se transforman esas simulaciones en evidencia de rentabilidad. La auditoría encontró solo tres fechas históricas y mantuvo la validación OOS pendiente. Fuentes: `Entregables/AI_LOG.md`, `Entregables/correcciones_profesor.md` y `Parte_2/`.

### 26/10/2026 — Auditoría, reparaciones y topes

**Tarea delegada/razón verificable:** Auditar cumplimiento, reparar problemas verificables y retirar los topes solicitados. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

Solicitudes documentadas: auditar cumplimiento y operativa, reparar problemas verificables y volver a informar pendientes; después, retirar topes locales de dinero y cantidad.

La bitácora describe correcciones de permisos y reservas, atribución por modelo, FIFO, conciliación de actividades y ejercicios, rutas, replay BS/IBT, stops y continuidad del monitoreo. Se redactaron narrativa, guion e informe de estado. La retirada de topes conservó controles de identidad PAPER, fondos, liquidez, calidad e idempotencia.

Validaciones históricas: auditoría de 162 pruebas; reparación de 190; el estado posterior a la retirada de topes registra 196. Se reportaron análisis de 165 contratos y stress de 72 casos. Se mantuvieron pendientes la reproducción de la grilla original, OOS, cobertura ejecutada y atribución completa de costos. Los P&L de esos documentos son cortes históricos, anteriores a los resultados incorporados en noviembre. Fuentes: `Entregables/AI_LOG.md`, `Entregables/INFORME_ESTADO_ACTUAL.md`, `Resultados/ESTADO_ACTUAL.txt` y `Resultados/sin_topes_20261026/`.

### 27–30/10/2026 — Arranque, identidad y reglas operativas

**Tarea delegada/razón verificable:** Resolver problemas de ejecución e identidad y revisar reglas señaladas durante el uso. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

Los chats «Corrige ejecución de PowerShell» y «Corrige la cuenta de Alpaca» documentan problemas al iniciar scripts, cambios de claves/cuenta, preguntas sobre permisos de venta y solicitudes de revisar intentos, señales, liquidez, filtros y salidas. Las respuestas históricas indican sucesivas correcciones y comandos, con sus alcances de PAPER. Las solicitudes y respuestas se conservan en el anexo; una instrucción de una fecha no se presenta como configuración vigente de todas las versiones posteriores.

### 02/11/2026 — Modelo BS con smile y ejecución

**Tarea delegada/razón verificable:** Analizar resultados y mejorar funcionamiento, modelos, filtros y tiempos de respuesta. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

Los informes de cambios documentan revisión económica de entradas y salidas, comisiones, ticks, incertidumbre, reservas comunes y ejecución de paquetes; la referencia BS pasó a una smile suave con exclusión de strikes evaluados y referencias comunes para paquetes. Se corrigieron grupos de calibración, tick de stop y cálculo del objetivo neto.

Validaciones históricas registradas: una etapa de 344 pruebas y otra posterior de 352; replay offline de capturas reales, sin nuevos fills ni P&L. La referencia cruzada reduce autoajuste contemporáneo, pero no equivale a validación temporal fuera de muestra. Fuentes: `Resultados/mejoras_bot_20261102/CAMBIOS_Y_VALIDACION.md` y `Resultados/actividad_corregida_20261102/DIAGNOSTICO_Y_CAMBIOS.md`. Los prompts y respuestas finales recuperados de estas intervenciones se incluyen en el anexo, especialmente en «Analizar resultados y optimizar filtros» y «Optimizar intervalo de 10 s».

### 03–04/11/2026 — Cuenta, reservas y configuración de arranque

**Tarea delegada/razón verificable:** Revisar la cuenta operativa y facilitar configuración, comandos y comportamiento de órdenes. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

Los chats «Corregir cuenta de Alpaca» y «Reenviar instrucciones para correrlo» conservan preguntas de identidad de cuenta, ventas y garantías, comportamiento de paquetes, prioridad de individuales y sincronización del subyacente/opciones. También se pidió centralizar la edición de claves y cuenta y volver a proporcionar comandos. El anexo incluye las aclaraciones del usuario, salidas de consola pegadas por él y respuestas finales, omitiendo identificadores de cuenta.

### 04/11/2026 — Organización para GitHub

**Tarea delegada/razón verificable:** Asistir en la organización y conexión con GitHub y registrar su cancelación posterior. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

El único commit observado al revisar el historial local es `b5aad04d`, fechado 04/11/2026, con mensaje «Organizar proyecto para GitHub con documentacion y datos necesarios». El commit acredita ese registro del repositorio; por sí solo no prueba qué cambios fueron realizados por IA ni resume las modificaciones posteriores no comprometidas. El chat «Conecta Codex con GitHub» conserva la solicitud inicial, aclaraciones y la cancelación posterior de esa tarea de conexión; se incluye para registrar también el trabajo abandonado. Fuente: `git log` local.

### 05/11/2026 — Revisión tras pérdidas y controles de riesgo

**Tarea delegada/razón verificable:** Investigar la pérdida comunicada y revisar controles e implementación con la bibliografía. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

El informe conserva una revisión de los cuatro papers, del P&L y de los controles operativos. Documenta pausa persistente de aperturas, perfil controlado, riesgo por entrada/agregado/ticker, freno diario, reentradas, incertidumbre del modelo, frescura de datos, conciliación multileg y persistencia.

Validación histórica informada: 621 pruebas de la suite completa y después 36 focales superpuestas. El informe distingue las pruebas con REST falso de acciones operativas documentadas, incluidas una cancelación PAPER propia y el paso a monitoreo. No se afirma que durante toda la historia del proyecto nunca se hayan enviado o cancelado órdenes.

El documento reconoce que no había una estrategia de rentabilidad acreditada, que la validación de backtest quedó incompleta y que las capturas carecían de información necesaria para comparar correctamente cobertura y costos. Fuente: `Resultados/auditoria_perdida_20261105/CORRECCIONES_Y_PRUEBAS.md`. El prompt y los pedidos posteriores de esta intervención se recuperaron en «Investiga la pérdida del 6%» y se incluyen en el anexo.

### 10/11/2026 — Continuación de habilitación PAPER

**Tarea delegada/razón verificable:** Atender las preguntas de configuración, aperturas y feed durante la continuación PAPER. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

En «Investiga la pérdida del 6%» aparecen consultas posteriores a la intervención del 05/11: comprobar claves, permitir aperturas, mantener `indicative` al no disponer de OPRA y consultar si estaban entrando órdenes. Se preservan los mensajes y respuestas en el anexo. No se interpreta la elección de un feed ni el envío PAPER como validación de una ventaja ejecutable en mercado real.

### 16/11/2026 — Heston e integración PAPER

**Tarea delegada/razón verificable:** Integrar el pricing Heston aportado con Alpaca y revisar su arranque. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

Prompt recuperado: el usuario aportó un archivo Heston y pidió utilizar ese pricing en el flujo existente de Alpaca. Se conservaron el original como `heston_original.py` y una implementación operativa, y se integraron señales, paquetes y coberturas.

La validación inicial registró 38 pruebas específicas y un análisis local de 484 contratos. La fuente describe contraste del motor con una integración independiente, paridad y límite BS, además de calibración con exclusión del strike evaluado. La batería histórica completa no estaba limpia al iniciar esta integración: 621 casos, 29 fallos y 90 errores. Por ello, la aprobación de suites focales de Heston no puede presentarse como aprobación global actual.

Los mensajes posteriores documentan autorización explícita para retirar la pausa y poner `permitir_entradas_modelo=True`, así como la reparación del arranque duplicado. Las respuestas históricas informan verificación de una instancia PAPER con envío habilitado; esto describe aquel momento, no el estado actual del bot. Fuentes: chat «Adaptar pricing Heston a Alpaca» y `Resultados/heston_alpaca_20261116/VALIDACION_HESTON.md`.

### 18/11/2026 — Falta de aperturas, frescura y perfil de riesgo

**Tarea delegada/razón verificable:** Diagnosticar ausencia de aperturas y ajustar el perfil según pedidos posteriores. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

Prompt recuperado: investigar por qué no abrió operaciones durante el lunes 16/11. El diagnóstico archivado identificó datos viejos en la calibración Heston, rechazos por relación beneficio/riesgo y reservas de paquetes superiores al presupuesto disponible. Se corrigió el filtro previo de frescura y se amplió el diagnóstico de presupuesto.

Validación histórica: 70 pruebas focales; replay de 1.515 contratos conservados y cero compras válidas en la última captura. Una solicitud posterior pidió asumir mayor riesgo y luego usar el presupuesto completo. La documentación registra un perfil de riesgo y su actualización para quitar topes locales, conservando stops y freno diario del 3%; la actualización reportó 42 pruebas. Las pruebas integradas emplearon broker falso y journal temporal, sin órdenes reales durante esa preparación.

El último mensaje recuperado de ese chat, del 19/11, pide revisar si se había colgado; no hay una respuesta final registrada para ese turno y no se atribuye una resolución. Fuentes: chat «Revisar por qué no abrió», `Resultados/diagnostico_sin_aperturas_20261118/DIAGNOSTICO.md` y `Resultados/perfil_riesgo_20261118/VALIDACION.md`.

### 26/11/2026 — Consolidación del informe, backtest y conclusión

**Tarea delegada/razón verificable:** Completar resultados e informe, revisar consistencia y fundamentar la conclusión. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

Los chats recuperados documentan la solicitud de reunir resultados, revisar el informe y explicar cómo los atrasos de 10–20 minutos pudieron contribuir a las pérdidas. Se prepararon un PDF y un fragmento LaTeX con Monte Carlo, réplica, stress y resultados operativos. La respuesta distinguió contribución posible de la latencia de una explicación causal completa no demostrada.

Una solicitud posterior pidió sección de backtest continuo, consistencia con el feedback y conclusión de elección de modelo. La respuesta informó la elección metodológica de Black–Scholes con smile como base, manteniendo la falta de una comparación OOS reproducible. El resultado previamente citado de USD 10.142,91 en 206 operaciones OOS se identificó como pendiente de reproducción, no como validación nueva.

Otra instrucción del usuario afirmó que los tres nombres correspondían a una misma cuenta Alpaca y pidió unificarlos. El informe se consolidó sobre esa declaración del usuario; este registro de IA no acredita independientemente esa identidad. La respuesta final reportó cierres consolidados por −USD 24.685,96 brutos y compilación del LaTeX. El anexo conserva la instrucción y la respuesta para mantener su trazabilidad.

Fuentes: chats «Completar informe de resultados» y «Actualizar informe de backtest». Las verificaciones locales archivadas del 26/11 registran revisión de un PDF de 25 páginas y controles de referencias/figuras del paquete LaTeX; corresponden a sus versiones y hashes de entonces, sin certificar automáticamente cualquier edición posterior.

### 27/11/2026 — Preparación de la entrega e IA log

**Tarea delegada/razón verificable:** Preparar la entrega de ambos TP y documentar la asistencia de IA. Se registra la finalidad observable del pedido, no una razón subjetiva de delegación.

Solicitud actual: filtrar lo innecesario para la entrega, conservar el TP 1 y el TP 2 y proporcionar el IA log. Se preparó una copia de entrega que conserva el código, las pruebas y los resultados de ambos TP; se excluyeron el entorno de ejecución, credenciales, cachés y respaldos temporales. Se conservaron los snapshots originales sin transformación: 5.556 archivos, 9.405.203 filas y 2.960,23 MiB, según el inventario de preparación. La selección y el inventario de archivos se documentan por separado en el paquete final.

Se regeneró el PDF del informe a partir del TEX vigente, porque el PDF disponible en `output` era anterior a la unificación final de la cuenta. Las verificaciones de este turno corresponden a integridad de archivos y compilación documental; no se ejecutaron nuevas pruebas del sistema de trading. Para reconstruir este registro se leyeron documentos locales, metadatos Git y los 18 chats incorporados, y se escribió este documento y el anexo de interacciones. No se ejecutaron bots, no se accedió al broker y no se enviaron ni cancelaron órdenes durante este turno.

## Herramientas y límites de la asistencia

Los registros identifican Codex y herramientas de lectura/edición de archivos, Python y pruebas `unittest`, PowerShell, Git, replays con capturas locales y pruebas REST/SQLite temporales. En sesiones históricas se consultaron documentación oficial y Alpaca PAPER; cuando existieron acciones conectadas se distinguen de verificaciones offline. La reconstrucción del 27/11 utilizó lectura de archivos y `read_thread`, sin consultas financieras externas.

Quedan fuera del material recuperado las etapas que no aparecieron en los chats disponibles, en particular la interacción del 10/09 resumida en la bitácora. La búsqueda amplió la cobertura a todos los chats Codex localizados por proyecto/carpeta, con sus páginas completas, más un chat de ChatGPT sobre la consigna; no demuestra recuperar conversaciones borradas, no sincronizadas o existentes en otros historiales. Tampoco se conocen todas las versiones del modelo de IA, todos los motivos de delegación ni toda la revisión humana posterior. No se inventan esos datos para completar el registro.

Las validaciones de código no demuestran rentabilidad ni equivalencia con ejecución real. Monte Carlo es simulación de valoración/cobertura bajo supuestos; las cotizaciones contemporáneas, replays y PAPER tienen alcances distintos de un OOS reproducible. Los documentos antiguos de estado y parámetros describen su fecha y pueden haber quedado reemplazados. Este log facilita auditar la asistencia utilizada; no sustituye la revisión académica ni el historial íntegro que la consigna pudiera exigir.

## Evidencias consultadas

- `Entregables/AI_LOG_antecedentes.md`: bitácora histórica parcial, leída bajo su nombre original `Entregables/AI_LOG.md` y preservada en la entrega.
- `Entregables/correcciones_profesor.md`, `INFORME_ESTADO_ACTUAL.md` y `Resultados/ESTADO_ACTUAL.txt`: estado histórico, límites y pruebas de octubre.
- Informes de cambios de 02/11, 05/11, 16/11 y 18/11 citados en la cronología.
- Historial Git local: un commit observado, `b5aad04d`.
- Chats recuperados: 18 en total, con 121 turnos; el índice completo de títulos, origen, fechas y cantidades está en el anexo. Se recorrieron las dos páginas del historial Codex disponible (74 chats) y su archivo vacío, y dos páginas de ChatGPT (100 títulos) y su archivo (1 chat), seleccionando únicamente los vinculados al TP. Todos los incorporados devolvieron `hasMore=false`; esto no implica que sean todas las interacciones históricas del grupo.
- `tmp/informe_20261126/validacion_final.json` y `tmp/verificacion_latex_20261126.json`: registros consultados de verificaciones documentales del 26/11; son evidencia histórica del workspace y pueden excluirse como temporales del paquete de entrega.


## 27/11/2026 - Corrección del alcance de la entrega

El usuario aclaró: «el informe ya esta no te lo pase pero ya esta borra todo tipo
de informe y te repito borra toda cosa que no sirva de este archivo para la entrega final».

Tarea delegada verificable: depurar el archivo de entrega, porque el informe
final se entrega por separado. Se quitaron los informes y sus fuentes LaTeX,
figuras, guiones, notas históricas, documentos y registros de desarrollo, así
como la copia PDF redundante del IA log. Se conservaron el código actual de TP 1
y TP 2, las pruebas, datos, resultados numéricos finales, bibliografía, presentación
de TP 1 y los tres Markdown del IA log. Los datos de calibración, cobertura y stress
se reorganizaron para separar resultados finales de ensayos de desarrollo.
Se actualizó el mismo ZIP de entrega. No se ejecutaron bots ni consultas al broker.

## 27/11/2026 - Revisión de preparación para entregar

Pregunta del usuario: «vos decis que eso ya esta para entregar?».
Tarea delegada verificable: contrastar el paquete con los materiales solicitados
y revisar su uso tras descomprimirlo. Se corrigieron las rutas de las dos guías
de ejecución para usar el entorno `.venv` dentro de la carpeta, igual que el README.
Se ejecutaron 31 pruebas numéricas de `test_mc_simple`, `test_heston` y
`test_parte2`: todas aprobadas. Son pruebas offline de modelos; no constituyen
una validación de la suite global ni de ejecución conectada. No se ejecutó el bot
ni se consultó al broker. El informe final y la presentación TP2 se adjuntan
por separado; el historial IA conserva las limitaciones declaradas.
