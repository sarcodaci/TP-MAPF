# Ejecutar y supervisar el bot PAPER

La variante Heston se inicia con `ejecutar_heston.ps1` o `alpaca_heston.py`.
Ver [CORRER_HESTON.md](CORRER_HESTON.md) para comandos, alcance y validación.
Conserva las mismas claves, journal y frenos del circuito descrito abajo.

Estado actualizado el 16/11/2026 tras la reactivación autorizada de Heston PAPER;
se conservan los controles incorporados tras la auditoría del 05/11/2026.
El perfil por defecto es
**controlado**. Estos límites son una política de resguardo, no parámetros de una
estrategia cuya rentabilidad esté demostrada.

## Estado de aperturas y salidas

El 16/11/2026 el usuario autorizó retirar la pausa y habilitar entradas del modelo.
Se archivó y retiró `08_Paper_trading/PAUSAR_ENTRADAS` y la configuración vigente
usa `permitir_entradas_modelo=True`. El arranque Heston normal permite aperturas
PAPER, además de los cierres y coberturas propios, conservando todos los controles
descritos abajo. La habilitación no fuerza órdenes ni garantiza que haya señales
aprobadas.

Si vuelve a crearse `08_Paper_trading/PAUSAR_ENTRADAS`, el arranque respeta ese
archivo y elige modo monitoreo: puede cerrar o cubrir posiciones propias según sus
políticas, pero no abre operaciones nuevas. Esa pausa persiste al reiniciar y no
se elimina automáticamente al cambiar de día.

La pausa también retira remanentes de órdenes propias de apertura, consultando el
estado antes y después. Conserva fills parciales, órdenes manuales, hedges y cierres.
Una vista previa nunca cancela órdenes.

`DETENER_PAPER` es diferente: detiene todo el proceso, incluidas las salidas.
No usarlo como pausa de aperturas si se necesita mantener la vigilancia.

## Cuenta, comprobación y monitoreo

Las credenciales se guardan únicamente en `claves_alpaca.py` (excluido de Git).
Las claves y la cuenta esperada se verifican antes de operar. Desde esta carpeta:

```powershell
& ".\.venv\Scripts\python.exe" ".\claves_alpaca.py" --comprobar
```

Arranque habitual con Heston y las entradas autorizadas:

```powershell
& ".\.venv\Scripts\python.exe" ".\alpaca_heston.py"
```

No iniciar una segunda instancia. El proceso usa bloqueo de instancia única.
Para un ciclo sin enviar ni cancelar órdenes:

```powershell
& ".\.venv\Scripts\python.exe" ".\ibt_mapf_parte2.py" --modo paper --modelo heston --feed indicative --perfil controlado --ciclos 1 --no-enviar
```

## Controles de aperturas

- Un contrato o una unidad completa de paquete por entrada; hasta tres intentos y
  USD 1.000 de presupuesto compartido por día en el arranque predeterminado.
- Pérdida máxima de entrada: 0,25% del equity consultado. En un long se usa la prima
  completa más costos, no la distancia al stop. En paquetes se usa el peor payoff
  terminal más costos. No elimina riesgos de asignación o financiación.
- Riesgo agregado máximo: 1% del equity; por ticker: 0,5%. Incluye posiciones ya
  existentes, marcas disponibles y reservas virtuales. Un short sin cota verificable
  bloquea aperturas, aunque haya poder de compra disponible.
- Caída diaria de equity de 1% sobre `last_equity`: bloquea nuevas aperturas.
  No cierra automáticamente la cartera ni garantiza que la pérdida quede en 1%.
- Un stop ejecutado bloquea reentradas del ticker durante ese día bursátil de Nueva
  York. Las órdenes de apertura pendientes o datos de riesgo incompletos bloquean
  nuevas aperturas hasta su conciliación.
- Para el TP, las aperturas de paquetes por payoff en PAPER admiten `indicative`.
  El circuito identifica esas propuestas como simulación con cotizaciones indicativas.
- Las entradas individuales y los paquetes basados en el modelo están habilitados
  (`permitir_entradas_modelo=True`) por autorización del 16/11/2026. Cada propuesta
  sigue sujeta a los filtros y frenos compartidos. Las nuevas ventas individuales
  garantizadas siguen deshabilitadas.
- Los perfiles históricos siguen disponibles para analizar sus umbrales. Elegir
  otro perfil no desactiva los frenos compartidos ni la pausa persistente.

La reactivación autorizada conserva los requisitos de datos ejecutables y costos.
Los datos actuales no acreditan ganancia fuera de muestra ni sustituyen la
validación cronológica.

## Modelo, stops y registro

El margen de incertidumbre predeterminado usa RMSE contra mids de strikes retenidos;
estar dentro de un spread ancho ya no se cuenta como error cero. Es una medida
contemporánea de imprecisión, no una probabilidad de éxito. El pBE máximo compartido
es 65% y representa la tasa requerida para empatar stop/objetivo, no una tasa estimada.

Las futuras entradas de paquetes conservan pisos de ventaja y stop por pérdida.
Una política antigua que guardó stop cero no se convierte en un stop al precio cero.
Los stops existentes siguen siendo disparadores supervisados, sujetos a liquidez,
gaps y demoras; no garantizan precio ni pérdida máxima. No se ampliaron para ocultar
resultados. Se conserva la selección de cobertura de acciones solo para puts long.

El journal registra la quote exacta usada al enviar una entrada y la política de
salida. La conciliación reconoce fills de patas MLeg y evita contar dos veces el
agregado padre. El estado del proceso identifica modo y habilitación de aperturas.

## Evidencia

- `Resultados/auditoria_perdida_20261105/INFORME.md`: conciliación del corte de hoy.
- `Resultados/auditoria_perdida_20261105/papers/LECTURA_Y_APLICACION.md`: originales.
- `Resultados/auditoria_perdida_20261105/EVALUACION_VALIDACION_Y_LIMITES.md`:
  revisión de las 22 compras y límites de la validación temporal.
- `Resultados/auditoria_perdida_20261105/CORRECCIONES_Y_PRUEBAS.md`: cambios y pruebas.

Las simulaciones Monte Carlo y los ajustes de Leland siguen disponibles como
experimentos de valuación/cobertura. No se usan como promesa de rentabilidad.
