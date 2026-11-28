# Alpaca PAPER con Heston

## Perfil de mayor riesgo — 18/11/2026

Arranque con compras y paquetes habilitados, mayor presupuesto y filtros ampliados:

```powershell
& ".\.venv\Scripts\python.exe" ".\alpaca_heston.py" --perfil riesgo
```

El comando inicia el bot continuo con envío a la cuenta PAPER configurada. Ctrl+C
lo detiene. En PowerShell con scripts habilitados también sirve
`.\ejecutar_heston.ps1 -Perfil riesgo`.

| Parámetro | Controlado | Riesgo |
|---|---:|---:|
| Presupuesto global | USD 1.000 | todo el poder de compra disponible del broker |
| Presupuesto de paquetes | USD 1.000 | fondos disponibles, sin tope local |
| Cupo diario de intentos de apertura | 3 | sin cupo local |
| Unidades por operación | 1 | según fondos y profundidad |
| Máximo de paquetes abiertos | 3 | sin cupo local |
| pBE máximo del plan y del freno | 65% | 85% |
| Ventaja mínima relativa | 1% | 0,5% |
| Ventaja mínima neta | USD 5 | USD 2 |
| Spread relativo máximo | 10% | 20% |
| Profundidad mínima | 5 | 2 |
| Open interest | obligatorio, mínimo 100 | puede faltar; si está observado, mínimo 20 |
| Volumen desconocido | descarta entrada individual | permitido |
| Edad máxima de modelo / quote de entrada | 60 s / 30 s | 60 s / 60 s |
| Pérdida terminal máxima por nueva entrada | 0,25% del equity | sin tope porcentual local |
| Pérdida terminal máxima agregada | 1% | sin tope porcentual local |
| Pérdida terminal máxima por ticker | 0,5% | sin tope porcentual local |
| Freno por pérdida diaria | 1% | 3% |
| Cobertura automática con acciones | habilitada para puts | sin envío de acciones |

El pBE es la tasa de acierto necesaria para equilibrar el beneficio y la pérdida
del plan; no es una probabilidad de éxito estimada. El perfil riesgo elimina los topes porcentuales locales de capital; el broker sigue limitando fondos y garantías. El stop no garantiza la pérdida máxima. El freno diario compara equity con el cierre anterior y bloquea nuevas
entradas, manteniendo la supervisión de salidas.

Se evalúan compras de calls/puts, verticales, butterflies y ventas con garantías
verificables. Las ventas individuales admiten ahora referencias Heston. Una call
individual corta sigue bloqueada cuando el freno no puede reconocer una pérdida
acotada, aun si existen acciones; esta entrega no amplía ese cálculo de cobertura.
Los spreads con pata protectora conservan su validación de pérdida máxima.

El 18/11 la cuenta tenía aproximadamente USD 10.317,60 de riesgo terminal heredado
en EQT (10,97% del equity). El broker conserva las garantías comprometidas de esas posiciones: el perfil no las
cierra ni las excluye para aparentar disponibilidad. Mantiene costos, incertidumbre
del modelo, stops y verificación de datos nuevos. Una orden de apertura pendiente
de conciliación y un stop ejecutado en la sesión pueden impedir nuevas entradas.

En `riesgo` las compras individuales son direccionales: no se exige comprar
acciones para replicar una put ni se envían rebalanceos de acciones. Esa pata
consumía varios miles de dólares adicionales y podía bloquear la opción aun con
un plan aprobado. La pérdida terminal de una compra individual sigue incluyendo
la prima completa y costos. Se conservan sus stops y objetivos; las patas
protectoras de los paquetes siguen siendo obligatorias.

Los presupuestos y cupos predeterminados pertenecen al perfil seleccionado.
`--presupuesto` y `--max-trades` permiten sustituir esos dos valores explícitamente.
El arranque sin `--perfil riesgo` conserva el perfil controlado.

La reproducción local sobre tres capturas del lunes pasó de cero a un plan de
compra aprobado, sin enviar órdenes. Detalle en
`Resultados/perfil_riesgo_20261118/REPLAY.md`.

## Arranque controlado

Desde esta carpeta, el arranque equivalente al bot anterior, ahora con Heston:

```powershell
.\ejecutar_heston.ps1
```

Si Windows bloquea scripts, el mismo arranque directo es:

```powershell
& ".\.venv\Scripts\python.exe" ".\alpaca_heston.py"
```

Usa la misma cuenta y las mismas claves de `claves_alpaca.py`. Corre continuamente,
envía únicamente a PAPER y se detiene con Ctrl+C. No iniciar dos instancias: se
conserva el bloqueo único y el journal existente. Las opciones de comprobación son:

Si el bot ya está activo, otro arranque informa `Ya hay un bot PAPER ejecutandose`
y termina sin modificar `DETENER_PAPER` ni detener la instancia que está operando.
El bloqueo se toma antes de liberar una detención anterior.

```powershell
.\ejecutar_heston.ps1 -Comprobar
.\ejecutar_heston.ps1 -VistaPrevia
```

`-Comprobar` consulta la cuenta sin operar. `-VistaPrevia` ejecuta un ciclo sin enviar
ni cancelar órdenes; respeta `DETENER_PAPER`, por lo que si ese archivo existe puede
terminar antes de descargar. El arranque continuo normal retira esa detención como
lo hacía el bot anterior y la vuelve a escribir al terminar.

## Estado actual

El 16/11/2026, por autorización expresa del usuario, se retiró
`08_Paper_trading/PAUSAR_ENTRADAS` y se estableció
`permitir_entradas_modelo=True`. El arranque normal usa modo PAPER con Heston:
puede abrir operaciones nuevas y mantener cierres/coberturas propios cuando
corresponda. Se conservan los límites, stops, filtros y frenos de riesgo de
`CORRER.md`.

Habilitar entradas no fuerza órdenes: cada propuesta debe superar los controles
del modelo, liquidez, costos, vencimiento, presupuesto y riesgo. El ZIP actualizado
no incluye el archivo de pausa. Una instalación que ya tenga su propio
`PAUSAR_ENTRADAS` seguirá respetándolo hasta que se retire explícitamente.

## Qué cambia

Heston sustituye la smile BS para nuevas referencias: calibra `a`, `b`, `sigma`,
`rho`, `v0`, con `a = kappa * theta` y `b = kappa` bajo la medida neutral al riesgo.
El carry continuo se infiere del forward por pares call-put del entrenamiento.
Los precios, deltas, incertidumbre y parámetros se registran como Heston. Los lotes
anteriores BS conservan deltas BS calculadas con la misma captura actual.

Cada vencimiento usa dos grupos alternados de strikes. Cada contrato y su par
call-put se excluyen del ajuste que lo evalúa. Los paquetes se valoran con una
referencia común que excluye todos sus strikes. Se mantienen liquidez, comisiones,
stops, tamaño, vencimientos, frescura de datos y riesgo del circuito anterior.

La integración estable usa la formulación Little Heston Trap y calibración local
acotada con varios inicios. Se controla además la diferencia entre cuadraturas.
No se ejecuta la optimización global lenta del archivo subido en cada ciclo.
El original se conserva en `heston_original.py`.

## Opciones y resultados

El ejecutor general también admite `--modelo heston` y `-Modelo heston`:

```powershell
& ".\.venv\Scripts\python.exe" ".\ibt_mapf_parte2.py" --modo paper --modelo heston --feed indicative --perfil controlado --ciclos 1 --no-enviar
& ".\.venv\Scripts\python.exe" ".\ibt_mapf_parte2.py" --modo analisis --modelo heston --snapshot "RUTA\snapshot_modelo.csv" --tickers COP
```

El análisis local usa la fecha de la captura y no conecta al broker. El modo
Alpaca exige datos nuevos; no sustituye una descarga fallida por capturas viejas.
En cada corrida `detalle/` guarda `senales.csv`, `plan_operativo.csv`,
`calibracion.csv`, `calidad_heston_*.csv` y los diagnósticos de paquetes. Los archivos
legados `paquetes_bs.json`, `precios_bs` y `ventaja_bs_usd` siguen como campos de
compatibilidad; `modelo_precio`, fuentes y versiones identifican Heston.

Heston aquí es europeo. Alpaca ofrece opciones sobre acciones americanas, por lo
que sigue siendo una aproximación sin ejercicio anticipado ni dividendos discretos.
El feed `indicative` modifica las cotizaciones y retrasa las operaciones. Un mejor
ajuste no demuestra mayor rentabilidad; la validación por strikes es contemporánea.
La variante continua con `rho=1` del archivo original no es el modelo GARCH de
Heston-Nandi y no se habilita bajo ese nombre.

Fuentes: [datos de opciones Alpaca](https://docs.alpaca.markets/us/reference/optionchain),
[operativa de opciones Alpaca](https://docs.alpaca.markets/us/docs/options-trading).

Para verificar sin red ni credenciales:

```powershell
& ".\.venv\Scripts\python.exe" -m unittest discover -s pruebas -p "test_*heston*.py" -v
```
