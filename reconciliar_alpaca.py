"""Conciliación reproducible por fills y eventos. Exclusivamente GET, sin editar el journal.

Una prima ejercida se transfiere al costo de las acciones, sin contar dos veces
la pérdida. Los costos no atribuibles se informan separados. No convierte el
equity global ni posiciones manuales en performance del bot.
"""
from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path
import argparse
import hashlib
import json
import re
import sqlite3
import pandas as pd

BASE=Path(__file__).resolve().parent
OCC=re.compile(r'([A-Z.]+)(\d{6})([CP])(\d{8})')


def decimal(x):
    d=Decimal(str(x))
    if not d.is_finite(): raise ValueError('Cantidad/precio no finito')
    return d


def modelo_cid(cid, atribuciones):
    m=atribuciones.get(cid,{}).get('modelo_precio')
    if m in ('bs','ibt'): return m
    if cid.startswith('fer-bs-'): return 'bs'
    if cid.startswith('fer-ibt-'): return 'ibt'
    return 'legado_sin_modelo' if cid.startswith('fer-') else 'manual'


def indexar_ordenes(ordenes):
    """Indexa padres y patas sin convertir el fill agregado en otra operacion.

    Alpaca asigna a cada pata un order_id/client_order_id propio. Los FILL
    referencian ese order_id, pero la propiedad y el modelo son del client id
    del paquete enviado. Se conservan los datos originales de cada pata para
    verificar cantidades ejecutadas y simbolos, tambien con fills parciales.
    """
    por_id={}; origenes={}
    def agregar(orden, origen):
        oid=orden['id']
        if oid in por_id: raise ValueError('Ordenes duplicadas: '+str(oid))
        por_id[oid]=orden; origenes[oid]=origen
        for pata in orden.get('legs') or []:
            agregar(pata,origen)
    for orden in ordenes:
        agregar(orden,orden.get('client_order_id',''))
    return por_id,origenes


def conciliar(ordenes, actividades, posiciones, atribuciones=None):
    """FIFO de toda la cuenta; atribución por lote originado, incluso cierre manual.

    OPEXC long call estándar requiere OPTRD del mismo group_id con cantidad,
    precio y flujo de caja consistentes. Otros ejercicios/asignaciones se dejan
    pendientes explícitos. No se infiere un vencimiento por ausencia de posición.
    """
    atribuciones=atribuciones or {}
    por_id,origenes=indexar_ordenes(ordenes)
    ids=[a['id'] for a in actividades]
    if len(set(ids))!=len(ids): raise ValueError('Actividades duplicadas')
    lotes=defaultdict(deque); cierres=[]; transferencias=[]; alertas=[]
    fills=defaultdict(Decimal); usados_optrd=set()
    optrd=defaultdict(list)
    for a in actividades:
        if a.get('activity_type')=='OPTRD': optrd[a.get('group_id')].append(a)

    def consumir(symbol, q, precio, cid, fecha, evento, abrir=None):
        """q firmado; resultados de cierres heredan origen, no el dueño de salida."""
        cola=lotes[symbol]
        while q and cola and q*cola[0]['cantidad']<0:
            lote=cola[0]; n=min(abs(q),abs(lote['cantidad']))
            signo=1 if lote['cantidad']>0 else -1
            mult=100 if OCC.fullmatch(symbol) else 1
            if lote['bot']:
                cierres.append(dict(symbol=symbol,client_order_id_entrada=lote['cid'],
                    client_order_id_salida=cid,modelo=lote['modelo'],pata=lote['pata'],
                    fecha_entrada=lote['fecha'],fecha_salida=fecha,cantidad=float(n),
                    evento=evento,cierre_manual=not str(cid).startswith('fer-') and evento=='FILL',
                    pnl_bruto=float((precio-lote['precio'])*n*signo*mult)))
            lote['cantidad']-=n*signo; q+=n*signo
            if not lote['cantidad']: cola.popleft()
        if q:
            if abrir is None:
                alertas.append(f'Evento sin lote suficiente: {symbol} {evento} residual {q}')
            else:
                cola.append(dict(abrir,cantidad=q,precio=precio,cid=cid,fecha=fecha))

    def clave(a):
        # created_at de los NTA es su procesamiento real, posterior a los fills.
        return (a.get('transaction_time') or a.get('created_at') or a.get('date')+'T23:59:59Z',a['id'])

    for a in sorted(actividades,key=clave):
        tipo=a.get('activity_type'); symbol=a.get('symbol')
        fecha=a.get('transaction_time') or a.get('created_at') or a.get('date')
        if tipo=='FILL':
            order=por_id.get(a.get('order_id'))
            if order is None:
                alertas.append('Fill sin orden identificable: '+a['id']); continue
            if order.get('legs'):
                alertas.append('Fill agregado sin identificar la pata: '+a['id']); continue
            if symbol!=order.get('symbol'):
                alertas.append('Fill y orden con simbolos distintos: '+a['id']); continue
            cid=origenes[order['id']]
            if a.get('side') not in ('buy','buy_to_cover','sell','sell_short'):
                alertas.append('Lado no soportado: '+a['id']); continue
            q=decimal(a['qty']); precio=decimal(a['price'])
            if q<=0 or precio<0: raise ValueError('Fill invalido')
            fills[order['id']]+=q
            signo=1 if a['side'] in ('buy','buy_to_cover') else -1
            pata='opcion' if OCC.fullmatch(symbol) else ('hedge' if cid.startswith('fer-hedge-') else 'accion_directa')
            consumir(symbol,q*signo,precio,cid,fecha,'FILL',
                dict(bot=cid.startswith('fer-'),modelo=modelo_cid(cid,atribuciones),pata=pata))
        elif tipo=='OPEXP':
            if a.get('status')!='executed':
                alertas.append('Vencimiento no ejecutado: '+a['id']); continue
            consumir(symbol,decimal(a['qty']),Decimal(0),a['id'],fecha,'OPEXP')
        elif tipo in ('OPEXC','OPASN'):
            match=OCC.fullmatch(symbol or '')
            group=optrd.get(a.get('group_id'),[])
            q=decimal(a.get('qty',0))
            cola=lotes[symbol]
            # Solo long call física estándar. Otras estructuras quedan visibles.
            if (tipo!='OPEXC' or a.get('status')!='executed' or not match or match[3]!='C' or q>=0
                    or len(group)!=1 or not cola or any(l['cantidad']<=0 for l in cola)):
                alertas.append('Ejercicio/asignacion requiere conciliacion especifica: '+a['id']); continue
            trade=group[0]; strike=decimal(match[4])/1000
            n=-q; acciones=n*100
            if (trade.get('symbol')!=match[1] or decimal(trade.get('qty',0))!=acciones
                    or decimal(trade.get('price',0))!=strike
                    or decimal(trade.get('net_amount',0))!=-acciones*strike
                    or trade.get('date')!=a.get('date') or trade.get('status')!='executed'
                    or sum(l['cantidad'] for l in cola)<n):
                alertas.append('OPTRD no coincide con ejercicio: '+a['id']); continue
            usados_optrd.add(trade['id'])
            while n:
                lote=cola[0]; usado=min(n,lote['cantidad']); n-=usado
                lote['cantidad']-=usado
                precio_accion=strike+lote['precio']
                lotes[match[1]].append(dict(lote,cantidad=usado*100,precio=precio_accion,
                    fecha=fecha,pata='acciones_ejercicio'))
                if lote['bot']:
                    transferencias.append(dict(contrato=symbol,ticker=match[1],client_order_id=lote['cid'],
                        modelo=lote['modelo'],evento_id=a['id'],optrd_id=trade['id'],contratos=float(usado),
                        acciones=float(usado*100),strike=float(strike),
                        prima_transferida=float(lote['precio']*usado*100),costo_acciones=float(precio_accion*usado*100)))
                if not lote['cantidad']: cola.popleft()

    for o in por_id.values():
        # filled_qty del padre cuenta paquetes, no contratos de sus patas.
        # Sus ejecuciones ya se verifican por los order_id de cada pata.
        if o.get('legs'): continue
        if fills[o['id']]!=decimal(o.get('filled_qty') or 0):
            alertas.append('Cantidad de fills no coincide con orden '+o['id'])
    for a in actividades:
        if a.get('activity_type')=='OPTRD' and a['id'] not in usados_optrd:
            alertas.append('OPTRD no atribuido: '+a['id'])
    reales={p['symbol']:p for p in posiciones}
    comparacion=[]; abiertos=[]
    for symbol in sorted(set(lotes)|set(reales)):
        qty=sum((l['cantidad'] for l in lotes[symbol]),Decimal(0))
        real=decimal(reales.get(symbol,{}).get('qty',0))
        if qty!=real: alertas.append(f'Posicion no conciliada: {symbol}, libro={qty}, broker={real}')
        costo=sum((l['precio']*l['cantidad']*(100 if OCC.fullmatch(symbol) else 1) for l in lotes[symbol]),Decimal(0))
        costo_broker=reales.get(symbol,{}).get('cost_basis')
        if qty and costo_broker is not None and abs(abs(costo)-abs(decimal(costo_broker)))>Decimal('.02'):
            alertas.append('Costo de posicion no conciliado: '+symbol)
        comparacion.append(dict(symbol=symbol,cantidad_libro=float(qty),cantidad_broker=float(real),
            costo_libro=float(costo),costo_broker=costo_broker,conciliado=qty==real))
        for l in lotes[symbol]:
            if not l['bot']: continue
            marca=reales.get(symbol,{}).get('current_price')
            mult=100 if OCC.fullmatch(symbol) else 1
            abiertos.append(dict(symbol=symbol,client_order_id=l['cid'],modelo=l['modelo'],pata=l['pata'],
                cantidad=float(l['cantidad']),precio_costo=float(l['precio']),marca_broker=marca,
                pnl_no_realizado=None if marca is None else float((decimal(marca)-l['precio'])*l['cantidad']*mult)))
            if marca is None: alertas.append('Lote del bot sin marca: '+symbol)
    cargos=[a for a in actividades if a.get('activity_type') in ('FEE','INT','DIV')]
    resumen=dict(cierres_bot=len(cierres),transferencias_ejercicio_bot=len(transferencias),lotes_bot_abiertos=len(abiertos),
        pnl_realizado_bruto=sum(r['pnl_bruto'] for r in cierres),
        pnl_no_realizado_bruto=sum(r['pnl_no_realizado'] or 0 for r in abiertos),
        hedge_fills=sum(1 for a in actividades if a.get('activity_type')=='FILL' and
            origenes.get(a.get('order_id'),'').startswith('fer-hedge-')),
        cargos_cuenta_sin_atribuir=sum(float(a.get('net_amount',0)) for a in cargos if a['activity_type']=='FEE'),
        alertas=alertas,estado='conciliado_bruto' if not alertas else 'requiere_revision',
        alcance='FIFO por actividades; prima ejercida transferida al costo de acciones; costos no atribuidos separados')
    resumen['pnl_total_bruto']=resumen['pnl_realizado_bruto']+resumen['pnl_no_realizado_bruto']
    return dict(resumen=resumen,cierres=cierres,abiertos=abiertos,transferencias=transferencias,
                posiciones=comparacion,cargos_sin_atribuir=cargos)


def descargar(api, out):
    cuenta=api.request('/v2/account')
    ordenes=[]; params=dict(status='all',limit=500,direction='desc',nested='true')
    for _ in range(100):
        pagina=api.request('/v2/orders',params)
        ordenes.extend(pagina)
        if len(pagina)<500: break
        limite=pagina[-1]['submitted_at']
        if limite==params.get('until'): raise ValueError('Paginacion de ordenes sin progreso')
        # Las órdenes con igual submitted_at en el borde requieren otra fuente.
        if sum(o['submitted_at']==limite for o in pagina)>1:
            raise ValueError('Borde ambiguo de ordenes; no aceptar historia truncada')
        params['until']=limite
    else: raise ValueError('Historia de ordenes excede limite de paginas')
    actividades=[]; params=dict(direction='asc',page_size=100)
    for _ in range(1000):
        pagina=api.request('/v2/account/activities',params)
        actividades.extend(pagina)
        if len(pagina)<100: break
        token=pagina[-1]['id']
        if token==params.get('page_token'): raise ValueError('Paginacion de actividades sin progreso')
        params['page_token']=token
    else: raise ValueError('Historia de actividades excede limite de paginas')
    estado=dict(fecha_utc=datetime.now(timezone.utc).isoformat(),
                cuenta_hash=hashlib.sha256(cuenta['id'].encode()).hexdigest()[:16],
                posiciones=api.request('/v2/positions'),cuenta={k:cuenta.get(k) for k in ('status','shorting_enabled')})
    for nombre,valor in [('broker_ordenes_get.json',ordenes),('broker_actividades_get.json',actividades),('estado_broker_get.json',estado)]:
        (out/nombre).write_text(json.dumps(valor,indent=2),encoding='utf-8')
    return estado,ordenes,actividades


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--evidencia',help='Carpeta con tres JSON GET; no requiere red')
    p.add_argument('--actualizar',action='store_true',help='Nueva consulta exclusivamente GET')
    p.add_argument('--salida',default=str(BASE/'Resultados'/'conciliacion'))
    args=p.parse_args(argv)
    if bool(args.evidencia)==bool(args.actualizar): p.error('Elegir --evidencia o --actualizar')
    out=Path(args.salida).resolve()/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    out.mkdir(parents=True,exist_ok=False)
    if args.actualizar:
        from alpaca_parte2 import cargar_api
        estado,ordenes,actividades=descargar(cargar_api().ClientePaper(False),out)
    else:
        origen=Path(args.evidencia)
        estado,ordenes,actividades=[json.loads((origen/n).read_text(encoding='utf-8')) for n in
            ('estado_broker_get.json','broker_ordenes_get.json','broker_actividades_get.json')]
    atribuciones={}; journal=BASE/'08_Paper_trading'/'paper_ordenes.sqlite3'
    if journal.exists():
        with sqlite3.connect(journal.resolve().as_uri()+'?mode=ro',uri=True) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='atribucion_ordenes'").fetchone():
                atribuciones={cid:json.loads(datos) for cid,datos in db.execute(
                    'SELECT client_id,datos FROM atribucion_ordenes WHERE cuenta=?',(estado['cuenta_hash'],))}
    resultado=conciliar(ordenes,actividades,estado['posiciones'],atribuciones)
    resultado['resumen'].update(cuenta_hash=estado['cuenta_hash'],fecha_marca=estado['fecha_utc'],ordenes_enviadas=0)
    for nombre in ('cierres','abiertos','transferencias','posiciones','cargos_sin_atribuir'):
        pd.DataFrame(resultado[nombre]).to_csv(out/(nombre+'.csv'),index=False)
    (out/'resumen.json').write_text(json.dumps(resultado['resumen'],indent=2,ensure_ascii=False),encoding='utf-8')
    lineas=['CONCILIACION PAPER - SOLO LECTURA',json.dumps(resultado['resumen'],indent=2,ensure_ascii=False),
            'El P&L incluye acciones de ejercicio, no una cobertura ejecutada. No es P&L neto ni comparacion BS/IBT.']
    (out/'RESUMEN.txt').write_text('\n'.join(lineas),encoding='utf-8')
    print('\n'.join(lineas)); print('Detalle:',out)
    return out


if __name__=='__main__': main()
