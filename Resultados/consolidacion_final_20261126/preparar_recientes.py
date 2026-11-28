from pathlib import Path
from decimal import Decimal, ROUND_HALF_UP
from collections import defaultdict
import json

H=Path(__file__).resolve().parent
d=json.loads((H/'journal_consolidado.json').read_text(encoding='utf-8'))
inv=json.loads((H/'inventario_snapshots_actual.json').read_text(encoding='utf-8'))
names={'0da2044cafd5ee31':'A','6821bd5ff4c9fa11':'B','5f61f0858390fb7f':'C'}
def money(v):
    s=f'{Decimal(str(v)).quantize(Decimal(".01"),rounding=ROUND_HALF_UP):,.2f}'
    return s.replace(',','X').replace('.',',').replace('X','.')
tot=defaultdict(lambda:defaultdict(Decimal))
for r in d['closed']:tot[names[r['account']]][r['table']]+=Decimal(r['pnl_bruto'])
assert not d['unmatched'] and not d['duplicate_fill_ids']
expected={'A':Decimal('-400'),'B':Decimal('-16206.579996'),'C':Decimal('-8079.380236')}
assert all(sum(tot[k].values())==v for k,v in expected.items())
blocks=[];exp=[]
def b(t,**kw):blocks.append(dict(type=t,**kw))
b('h',text='4.16. Cierres brutos reconstruidos por cuenta')
b('p',text='La reconstrucción actual agrupa todos los fills guardados del journal por cuenta, contrato y lote FIFO. Se deduplican los ID de fill y las órdenes multileg se contabilizan por sus patas, sin sumar de nuevo el padre. No se encontraron cierres sin apertura registrada dentro del conjunto reconstruido.')
rows=[]
for a in ['A','B','C']:
    rows.append([a,money(tot[a]['ordenes']),money(tot[a]['bf_ordenes']),money(tot[a]['hedge_ordenes']),money(sum(tot[a].values()))])
    for k,label in [('ordenes','individuales'),('bf_ordenes','paquetes'),('hedge_ordenes','acciones')]:
        exp.append(dict(grupo='Journal cuenta '+a,corte='2026-11-26 lectura local',metrica='PnL bruto '+label,valor=str(tot[a][k]),unidad='USD',alcance='Lotes cerrados; no equity final',fuente='L10'))
b('table',headers=['Cuenta','Individuales','Paquetes','Acciones','Total cierres'],rows=rows,weights=[.12,.23,.21,.21,.23])
b('p',text='Las cuentas A, B y C representan etapas distintas y se mantienen separadas. El total de cada fila es el PnL bruto de las cantidades cerradas registradas, antes de cargos; no es la variación patrimonial final ni incluye la marca actual de posiciones abiertas. No se suman las tres filas como rendimiento de una cuenta única.')
b('h',text='Actividad registrada y fills')
b('table',headers=['Cuenta','Órdenes individuales / con fill','Órdenes de paquete / con fill','Respuestas hedge / con fill'],rows=[['A','28 / 16','1 / 0','0 / 0'],['B','80 / 49','159 / 12','81 / 80'],['C','129 / 100','421 / 2','41 / 41']],weights=[.12,.30,.30,.28])
b('p',text='Las órdenes con fill incluyen aperturas y cierres. Por ejemplo, las doce órdenes ejecutadas de paquetes B corresponden a seis aperturas y seis cierres; no son doce ciclos. Los intentos restantes incluyen cancelaciones, vencimientos y rechazos. Una respuesta de hedge B permanece sin estado confirmado.')
b('p',text='La cuenta C es la del corte auditado del 05/11 y de las operaciones Heston posteriores. Las posiciones residuales del FIFO no se presentan como posiciones vigentes: faltan actividades completas de ejercicio, asignación, vencimiento o cierres externos para conciliarlas con el broker.')
b('src',text='08_Paper_trading/paper_ordenes.sqlite3; consolidación local por fills y lotes cerrados. [L10]')

b('page',text='4. Resultados: cierres diarios consolidados')
b('h',text='4.17. Opciones y acciones por fecha de cierre')
b('p',text='USD brutos de cierres registrados. La columna opciones agrupa individuales y patas de paquetes. Los días sin cierres no generan una fila, aunque puedan tener aperturas o variaciones de valuación.')
daily=[]
for r in sorted(d['daily'],key=lambda r:(names[r['account']],r['fecha'])):
    a=names[r['account']]; dt=r['fecha'][8:10]+'/'+r['fecha'][5:7]
    daily.append([a,dt,money(r['pnl_opciones']),money(r['pnl_acciones'])])
    for key,label in [('pnl_opciones','opciones'),('pnl_acciones','acciones')]:
        exp.append(dict(grupo='Journal cuenta '+a,corte=r['fecha'],metrica='PnL bruto diario '+label,valor=r[key],unidad='USD',alcance='Cierres registrados; no variación equity diaria',fuente='L10'))
b('table',headers=['Cuenta','Fecha 2026','Opciones','Acciones'],rows=daily,weights=[.15,.23,.31,.31])
b('p',text='El 05/11 la cuenta C suma -USD 5.689 realizados en el journal posterior. El informe de las 17:00 ART informa correctamente -USD 5.572 hasta ese momento. La diferencia es un cierre COP P135 a las 17:31 ART por -USD 117, posterior al corte. No se agregan a ese cierre diario las marcas abiertas de las 17:00 para inventar un patrimonio final.')
b('src',text='Journal local, consolidado por cuenta y fecha de los fills. Comparación con auditoria_perdida_20261105/20261105T200011Z. [L5, L10]')

b('page',text='4. Resultados: Heston ejecutado y saldos')
b('h',text='4.18. Cierres atribuidos a aperturas Heston')
hs=[r for r in d['closed'] if r['account']=='5f61f0858390fb7f' and r['modelo']=='heston' and r['table']=='ordenes']
assert sum(Decimal(r['pnl_bruto']) for r in hs)==Decimal('-1692')
short={'COP261120P00137000':'COP P137 · 20/11','COP261120P00140000':'COP P140 · 20/11','DVN261204P00043500':'DVN P43,5 · 04/12','DVN261127P00042000':'DVN P42 · 27/11','EQT261218P00055000':'EQT P55 · 18/12'}
hrows=[]
for r in hs:
    hrows.append([r['fecha'][8:10]+'/'+r['fecha'][5:7],short[r['symbol']],r['kind']+' '+r['qty'],money(r['entrada'])+' / '+money(r['salida']),money(r['pnl_bruto'])])
    exp.append(dict(grupo='Heston cuenta C',corte=r['fecha'],metrica='PnL bruto '+r['symbol'],valor=r['pnl_bruto'],unidad='USD',alcance='Lote '+r['kind']+' '+r['qty']+' cerrado',fuente='L10'))
hrows.append(['Total','','','','-1.692,00'])
b('table',headers=['Cierre','Serie y vencimiento','Posición','Entrada / salida','PnL bruto'],rows=hrows,weights=[.12,.29,.16,.23,.20])
b('p',text='La cuenta C registra -USD 6.124 de cierres individuales originados en BS y -USD 1.692 en Heston: suman los -USD 7.816 individuales. Los cierres de puts EQT del 19 y 24/11 procedían de aperturas BS anteriores; no se atribuyen a Heston por la fecha del cierre.')
b('p',text='El 25/11 se compraron 31 puts EQT P55 a 4,95 y se vendieron por stop a 4,55: (4,55 - 4,95) × 100 × 31 = -USD 1.240 brutos. Con la comisión supuesta del código serían -USD 1.280,30, sin afirmar que ese cargo se cobró. La tenencia fue de 29 min 35,6 s; la señal llegó al fill en 16,68 s y la quote al decidir tenía 22,69 s de edad.')
b('h',text='4.19. Últimos saldos observados')
b('table',headers=['Instante / lectura','Patrimonio USD','Variación diaria USD'],rows=[['18/11 · 12:59 ART, snapshot completo','94.049,06','-425,00'],['25/11 · 13:28 ART, control previo a compra','89.454,94','-2.393,02']],weights=[.54,.24,.22])
b('p',text='Después de la segunda lectura, el mismo ciclo registró freno diario con caída de USD 3.168,80. No es un cierre de jornada. No se dispone de un snapshot completo final del 25/11 ni del 26/11; por tanto no se calcula una rentabilidad final actual con estas lecturas parciales.')
b('src',text='Journal y atribución de aperturas; perfil_riesgo_20261118/cuenta_solo_lectura.json; corridas_api/20261125T162828_180234Z/detalle/resultado.json. [L7, L10]')

out=dict(blocks=blocks,export=exp,inventory_text='Inventario de esta revisión: 5.556 capturas canónicas, 9.405.203 filas y 18 fechas entre 09/09 y 25/11. Tres copias idénticas: 5.553 capturas y 9.401.159 filas tras deduplicar. Ningún esquema tiene underlying_bid, underlying_ask y dividendo_intervalo. Las filas son observaciones repetidas, no trades independientes. Incluye también los cuatro benchmarks offline de Resultados/latencia_20261102/.')
(H/'recientes.json').write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8')
print('Verificados totales por cuenta, diario y Heston; preparadas',len(blocks),'secciones de contenido')
