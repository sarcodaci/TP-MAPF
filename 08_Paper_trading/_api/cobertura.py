"""Cobertura delta de opciones LONG propias; acciones paper, journal separado.

B se representa como saldo de caja, no como orden de compra de un bono/ETF.
Las ordenes de acciones se proponen por defecto. ENVIAR_COBERTURA habilita POST.
No abre opciones short ni cancela limit. Requiere delta recalibrada fresca.
"""
import json
import math
import re
import uuid
from datetime import datetime, timezone
from urllib.error import HTTPError
from ordenes_abiertas import consultar_ordenes_abiertas,simbolos_abiertos,ids_ordenes
from politica_cobertura import requiere_cobertura, tipo_opcion, tipos_cobertura

TERMINALES={'filled','canceled','expired','rejected','replaced'}


def validar_permiso_acciones(api, cuenta, objetivo, actual=0):
    """El permiso de la cuenta y el del activo son controles distintos.

    No impide recomprar un short existente: exige permiso solo para abrir o
    aumentar un short. Campos ausentes no habilitan nuevas ventas en corto.
    """
    if objetivo < min(actual,0):
        if cuenta.get('shorting_enabled') is not True:
            raise ValueError('Cobertura: la cuenta no tiene habilitado short de acciones')
        configuracion = api.request('/v2/account/configurations')
        if configuracion.get('no_shorting') is not False:
            raise ValueError('Cobertura: no_shorting activo o permiso de short no verificable')


def inicializar(reg):
    reg.db.execute('CREATE TABLE IF NOT EXISTS modelos_delta (cuenta TEXT, contrato TEXT, datos TEXT, PRIMARY KEY(cuenta,contrato))')
    reg.db.execute('CREATE TABLE IF NOT EXISTS hedge_ordenes (cuenta TEXT, cid TEXT, payload TEXT, respuesta TEXT, PRIMARY KEY(cuenta,cid))')
    reg.db.commit()


def _delta_finita(f,confianza_por_defecto=False):
    if not isinstance(f,dict) or not f.get('modelo_confiable',confianza_por_defecto):return False
    try:return all(math.isfinite(float(f[k])) for k in ('delta_ibt','B_ibt'))
    except (KeyError,ValueError,TypeError,OverflowError):return False


def guardar_modelos(reg, filas):
    """Reemplaza la superficie de la cuenta; una falla no conserva deltas viejas."""
    inicializar(reg)
    with reg.db:
        reg.db.execute('DELETE FROM modelos_delta WHERE cuenta=?', (reg.account,))
        for f in filas:
            if not all(k in f for k in ('contrato','ticker','quote_timestamp')):continue
            alternativas=f.get('modelos_por_precio') or {}
            fiables=(_delta_finita(f,True) or any(_delta_finita(v) for v in alternativas.values()))
            if fiables:
                # La calidad del modelo elegido para nuevas entradas no elimina
                # una delta valida del modelo propietario de un lote anterior.
                # revisar selecciona y valida ese propietario antes de cubrir.
                reg.db.execute('INSERT OR REPLACE INTO modelos_delta VALUES (?,?,?)',
                               (reg.account,f['contrato'],json.dumps(f)))


def posiciones_propias(reg):
    netos={}
    for row in reg.filas():
        order,response=json.loads(row['payload']),json.loads(row['respuesta'])
        qty=float(response.get('filled_qty') or 0)
        intent=order.get('position_intent')
        if intent in ('buy_to_open','sell_to_close'):
            symbol=order['symbol']
            netos[symbol]=netos.get(symbol,0)+(qty if intent=='buy_to_open' else -qty)
    return {s:q for s,q in netos.items() if q>0}


def modelos_propietarios(reg):
    """Modelo de los lotes abiertos, consumiendo cierres por FIFO.

    Las compras antiguas sin metadatos quedan sin atribuir, nunca se convierten
    retrospectivamente en operaciones del modelo seleccionado hoy.
    """
    from collections import defaultdict, deque
    lotes=defaultdict(deque)
    atribuciones=reg.atribuciones()
    for row in reg.filas():
        orden, respuesta=json.loads(row['payload']),json.loads(row['respuesta'])
        q=float(respuesta.get('filled_qty') or 0)
        if q <= 0:
            continue
        symbol=orden['symbol']
        if orden.get('position_intent') == 'buy_to_open':
            lotes[symbol].append([q,atribuciones.get(row['client_id'],{}).get('modelo_precio')])
        elif orden.get('position_intent') == 'sell_to_close':
            while q > 1e-9 and lotes[symbol]:
                usado=min(q,lotes[symbol][0][0]); q-=usado; lotes[symbol][0][0]-=usado
                if lotes[symbol][0][0] < 1e-9: lotes[symbol].popleft()
    return {symbol:{modelo for q,modelo in cola if q>1e-9} for symbol,cola in lotes.items() if cola}


def _terminal_conciliada(resp, order, cid):
    """Solo reutiliza fills finales completos y ligados a la orden del journal.

    El broker ya confirmó estas respuestas al enviar o conciliar. Los estados
    inciertos/activos y las respuestas incompletas se siguen consultando. Las
    posiciones reales se verifican en cada revisión aunque el fill sea final.
    """
    if not isinstance(resp,dict) or resp.get('status') not in TERMINALES:return False
    if resp.get('client_order_id')!=cid or order.get('client_order_id')!=cid:return False
    if any(resp.get(k)!=order.get(k) for k in ('symbol','side')):return False
    try:
        qty=float(order['qty']);qty_resp=float(resp['qty']);filled=float(resp['filled_qty'])
    except (KeyError,ValueError,TypeError,OverflowError):return False
    if not all(math.isfinite(x) for x in (qty,qty_resp,filled)):return False
    if qty<=0 or qty_resp!=qty or not 0<=filled<=qty:return False
    return resp['status']!='filled' or filled==qty


def revisar(api,reg,cfg,enviar=False):
    tipos_cobertura(cfg)
    inicializar(reg)
    now=datetime.now(timezone.utc)
    result=[]
    if not api.request('/v2/clock')['is_open']:
        return [{'estado':'mercado_cerrado'}]
    modelos={r['contrato']:json.loads(r['datos']) for r in reg.db.execute('SELECT * FROM modelos_delta WHERE cuenta=?',(reg.account,))}
    propias=posiciones_propias(reg)
    propietarios=modelos_propietarios(reg)
    reales={p['symbol']:p for p in api.request('/v2/positions')}
    # Reconcilia por client_order_id. Un POST incierto bloquea; nunca lo duplica.
    owned={}; pendientes=set()
    for row in reg.db.execute('SELECT * FROM hedge_ordenes WHERE cuenta=?',(reg.account,)).fetchall():
        order=json.loads(row['payload']); symbol=order['symbol']
        resp=json.loads(row['respuesta'])
        if not _terminal_conciliada(resp,order,row['cid']):
            try:
                resp=api.request('/v2/orders:by_client_order_id',{'client_order_id':row['cid']})
            except HTTPError as exc:
                if exc.code != 404: raise
                pendientes.add(symbol)
                result.append(dict(ticker=symbol,estado='hedge_pendiente_reconciliar'))
                continue
            with reg.db:
                reg.db.execute('UPDATE hedge_ordenes SET respuesta=? WHERE cuenta=? AND cid=?',(json.dumps(resp),reg.account,row['cid']))
        owned[symbol]=owned.get(symbol,0)+float(resp.get('filled_qty') or 0)*(1 if order['side']=='buy' else -1)
        if resp['status'] not in TERMINALES or resp['status']=='rejected': pendientes.add(symbol)
    targets={}; cash_replica={}; bloqueados=set()
    # Las acciones que garantizan calls vendidas no se pueden liquidar como hedge.
    from ventas_garantizadas import OCC
    for p in reales.values():
        m=OCC.fullmatch(p['symbol'])
        if m and m[3]=='C' and p.get('side')=='short':
            bloqueados.add(m[1])
            result.append(dict(ticker=m[1],estado='acciones_reservadas_para_call'))
    for o in consultar_ordenes_abiertas(api):
        # Las ventas garantizadas son ordenes simples; no reservar acciones
        # por las opciones compradas ni por las patas de spreads protegidos.
        m=OCC.fullmatch(o.get('symbol') or '')
        if (m and m[3]=='C' and not o.get('legs') and o.get('side')=='sell'
                and o.get('position_intent')!='sell_to_close'):
            bloqueados.add(m[1])
    for symbol,qty in propias.items():
        # El journal conserva fills tras el vencimiento. Si el broker ya no
        # tiene la opcion, no exigir una delta imposible de recalibrar. En
        # sesion abierta de acciones US, la fecha UTC coincide con Nueva York.
        occ=re.fullmatch(r'([A-Z.]+)(\d{6})[CP]\d{8}',symbol)
        try:
            vencido=bool(occ and datetime.strptime(occ[2],'%y%m%d').date()<now.date())
        except ValueError:
            vencido=False
        if vencido and symbol not in reales:
            ticker=occ[1]
            # Revisar tambien las acciones de este ticker: una asignacion no
            # debe confundirse con cobertura propia ni quedar oculta.
            targets.setdefault(ticker,0)
            result.append(dict(contrato=symbol,estado='vencido_sin_posicion'))
            continue
        f=modelos.get(symbol)
        try:
            datos_tipo=dict(f or {},contrato=symbol)
            if not requiere_cobertura(datos_tipo,cfg):
                ticker=occ[1] if occ else (f or {}).get('ticker')
                if ticker:targets.setdefault(ticker,0)
                result.append(dict(contrato=symbol,ticker=ticker,estado='sin_cobertura_por_tipo',tipo=tipo_opcion(datos_tipo)))
                continue
        except ValueError as exc:
            ticker=occ[1] if occ else (f or {}).get('ticker')
            if ticker:bloqueados.add(ticker)
            else:bloqueados.update(owned)
            result.append(dict(contrato=symbol,estado='bloqueado_tipo_opcion',motivo=str(exc)))
            continue
        if not f:
            # Sin conocer el ticker no se puede atribuir cobertura existente con seguridad.
            return result+[dict(contrato=symbol,estado='bloqueado_sin_delta')]
        modelos_lote=propietarios.get(symbol,{None})
        if len(modelos_lote) != 1:
            result.append(dict(contrato=symbol,estado='bloqueado_atribucion_modelo'))
            bloqueados.add(f['ticker'])
            continue
        propietario=next(iter(modelos_lote))
        if propietario in ('bs','ibt','heston'):
            candidatos=f.get('modelos_por_precio',{})
            elegido=candidatos.get(propietario)
            if elegido is None and f.get('modelo_precio') == propietario:
                elegido=f
            if not _delta_finita(elegido):
                result.append(dict(contrato=symbol,estado='bloqueado_delta_modelo',modelo=propietario))
                bloqueados.add(f['ticker'])
                continue
            referencia={k:elegido[k] for k in ('delta_ibt','B_ibt','replica_ejercicio',
                'quote_timestamp','modelo_cotizacion_mas_antigua') if k in elegido}
            referencia.setdefault('replica_ejercicio',False)
            f=dict(f,**referencia)
        elif f.get('modelo_precio'):
            result.append(dict(contrato=symbol,estado='bloqueado_modelo_historico_desconocido'))
            bloqueados.add(f['ticker'])
            continue
        ticker=f['ticker']
        try:
            # La delta depende de toda la superficie y del spot, no solo de
            # la quote del contrato que se cubre.
            timestamp=min(datetime.fromisoformat(str(t).replace('Z','+00:00')) for t in
                          (f['quote_timestamp'], f.get('modelo_cotizacion_mas_antigua') or f['quote_timestamp']))
            age=(now-timestamp).total_seconds()
            actual=float(reales.get(symbol,{}).get('qty',0))
            if actual != qty or not 0<=age<=cfg.get('max_edad_delta_segundos',1200) or f.get('replica_ejercicio',False):
                raise ValueError('Delta antigua, ejercicio anticipado o cantidad del broker distinta al journal')
            if tipo_opcion(dict(f,contrato=symbol))=='put' and float(f['delta_ibt'])>1e-8:
                raise ValueError('Delta de put positiva; no se abre un hedge short inconsistente')
            targets[ticker]=targets.get(ticker,0)-qty*100*float(f['delta_ibt'])
            cash_replica[ticker]=cash_replica.get(ticker,0)-qty*100*float(f['B_ibt'])
        except (ValueError,TypeError) as exc:
            bloqueados.add(ticker)
            result.append(dict(ticker=ticker,estado='bloqueado',motivo=str(exc)))
    cuenta=api.request('/v2/account')
    disponible=float(cuenta.get('buying_power') or 0)
    for ticker in sorted(set(targets)|set(owned)):
        if ticker in bloqueados or ticker in pendientes:
            continue
        actual=float(reales.get(ticker,{}).get('qty',0))
        nuestro=owned.get(ticker,0)
        if abs(actual-nuestro)>1e-8:
            result.append(dict(ticker=ticker,estado='bloqueado_acciones_ajenas_o_asignacion'))
            continue
        objetivo=round(targets.get(ticker,0))
        diferencia=objetivo-nuestro
        if abs(diferencia)<1:
            result.append(dict(ticker=ticker,estado='cubierto',acciones=nuestro,
                objetivo=objetivo, objetivo_delta=targets.get(ticker,0), acciones_broker=actual,
                delta_residual=nuestro-targets.get(ticker,0)))
            continue
        try:
            validar_permiso_acciones(api, cuenta, objetivo,nuestro)
        except ValueError as exc:
            result.append(dict(ticker=ticker, estado='bloqueado_permiso_cuenta', motivo=str(exc)))
            continue
        try:coincidencias=consultar_ordenes_abiertas(api,ticker)
        except ValueError as exc:
            result.append(dict(ticker=ticker,estado='bloqueado_verificacion_ordenes',motivo=str(exc)))
            continue
        if coincidencias:
            result.append(dict(ticker=ticker,estado='orden_accion_pendiente',motivo=ids_ordenes(coincidencias)))
            continue
        asset=api.request('/v2/assets/'+ticker)
        if not asset.get('tradable') or (objetivo<0 and not (asset.get('shortable') and asset.get('easy_to_borrow'))):
            result.append(dict(ticker=ticker,estado='activo_no_operable_o_sin_prestamo_ETB'))
            continue
        q=api.request('/v2/stocks/'+ticker+'/quotes/latest',{'feed':'iex'},data=True)['quote']
        qt=datetime.fromisoformat(q['t'].replace('Z','+00:00'))
        bid,ask=float(q['bp']),float(q['ap'])
        # La quote puede haberse generado durante la consulta HTTP.
        if not 0<bid<=ask or not 0<=(datetime.now(timezone.utc)-qt).total_seconds()<=60:
            result.append(dict(ticker=ticker,estado='quote_accion_invalida'));continue
        side='buy' if diferencia>0 else 'sell'
        precio=math.ceil(ask*100)/100 if side=='buy' else math.floor(bid*100)/100
        qty=abs(int(diferencia))
        nocional=precio*qty
        reduce_riesgo=(objetivo*nuestro>=0 and abs(objetivo)<=abs(nuestro))
        tope=cfg.get('max_nocional_cobertura')
        if ((not reduce_riesgo and tope is not None and abs(objetivo)*ask>tope)
                or nocional>disponible):
            result.append(dict(ticker=ticker,estado='limite_capital_cobertura'));continue
        # Conservador: no descuenta garantia liberada de cierres antes de confirmarlos.
        order=dict(symbol=ticker,qty=str(qty),side=side,type='limit',limit_price=f'{precio:.2f}',
                   time_in_force='day',client_order_id='fer-hedge-'+uuid.uuid4().hex[:30])
        item=dict(ticker=ticker,estado='propuesta',objetivo=objetivo,actual=nuestro,
                  objetivo_delta=targets.get(ticker,0),acciones_broker=actual,
                  delta_residual=nuestro-targets.get(ticker,0),
                  caja_replica_teorica=cash_replica.get(ticker,0),orden=order,enviado=False)
        if enviar:
            with reg.db:
                reg.db.execute('INSERT INTO hedge_ordenes VALUES (?,?,?,?)',(reg.account,order['client_order_id'],json.dumps(order),'{}'))
            resp=api.request('/v2/orders',payload=order)
            with reg.db:
                reg.db.execute('UPDATE hedge_ordenes SET respuesta=? WHERE cuenta=? AND cid=?',
                               (json.dumps(resp),reg.account,order['client_order_id']))
            item.update(estado=resp['status'],enviado=True)
        disponible-=nocional
        result.append(item)
    return result

def validar_entrada(api,fila,cantidad,prima,cfg,*,registro=None,ajustar_cantidad=False,reserva_previa=0):
    """Preflight de la pata de acciones antes de una nueva compra de opcion."""
    if not requiere_cobertura(fila,cfg):
        return dict(cantidad=cantidad,nocional_incremental=0.,aplica_cobertura=False)
    if not fila.get('modelo_confiable') or fila.get('replica_ejercicio',False):
        raise ValueError('Cobertura: replica no confiable o ejercicio inmediato')
    delta=float(fila.get('delta_ibt',float('nan')))
    if not math.isfinite(delta): raise ValueError('Cobertura: falta delta')
    if tipo_opcion(fila)=='put' and delta>1e-8:raise ValueError('Cobertura: delta de put positiva')
    ticker=fila['ticker']
    cuenta=api.request('/v2/account')
    asset=api.request('/v2/assets/'+ticker)
    # No incorporar acciones de ejercicios/manuales a una nueva cobertura.
    # El monitor reconcilia su propio hedge; la entrada exige ticker limpio.
    posiciones=api.request('/v2/positions')
    actual=sum(float(p.get('qty',0)) for p in posiciones if p.get('symbol')==ticker)
    en_paquetes=set()
    if registro is not None:
        from butterfly import reserva_y_contratos
        _,en_paquetes,_=reserva_y_contratos(registro)
    opciones_ticker=[p for p in posiciones if p.get('symbol') not in en_paquetes and re.fullmatch(re.escape(ticker)+r'\d{6}[CP]\d{8}',p.get('symbol','')) and requiere_cobertura(p,cfg)]
    if actual or opciones_ticker:
        if registro is None:
            raise ValueError('Cobertura: acciones existentes u opcion sin conciliar; ya hay opcion o pendiente del ticker')
        estados=revisar(api,registro,cfg,enviar=False)
        if not any(e.get('ticker')==ticker and e['estado']=='cubierto' for e in estados):
            raise ValueError('Cobertura: acciones existentes u opcion sin conciliar; esperar hedge completo')
    abiertas=consultar_ordenes_abiertas(api)
    if len(abiertas)>=500: raise ValueError('Cobertura: no se puede verificar todas las ordenes abiertas')
    for symbol in {s for o in abiertas for s in simbolos_abiertos(o)}:
        if symbol==ticker:raise ValueError('Cobertura: orden de acciones pendiente del ticker')
        occ=re.fullmatch(r'([A-Z.]+)\d{6}[CP]\d{8}',symbol)
        if occ and occ[1]==ticker and requiere_cobertura({'symbol':symbol},cfg):
            raise ValueError('Cobertura: ya hay opcion o pendiente del ticker; esperar fills antes de agregar')
    objetivo=actual+round(-delta*100*cantidad)
    validar_permiso_acciones(api,cuenta,objetivo,actual)
    if not asset.get('tradable') or (objetivo<min(actual,0) and not (asset.get('shortable') and asset.get('easy_to_borrow'))):
        raise ValueError('Cobertura: accion no operable o short no disponible')
    quote=api.request('/v2/stocks/'+ticker+'/quotes/latest',{'feed':'iex'},data=True)['quote']
    now=datetime.now(timezone.utc)
    age=(now-datetime.fromisoformat(quote['t'].replace('Z','+00:00'))).total_seconds()
    bid,ask=float(quote['bp']),float(quote['ap'])
    if not 0<bid<=ask or not 0<=age<=60: raise ValueError('Cobertura: quote accion antigua/invalida')
    tope=cfg.get('max_nocional_cobertura')
    disponible=max(0,float(cuenta.get('buying_power') or 0)-reserva_previa)
    prima_unidad=float(prima)/cantidad
    def cabe(n):
        dif=round(-delta*100*n)
        return ((tope is None or abs(actual+dif)*ask<=tope)
                and abs(dif)*ask+prima_unidad*n<=disponible)
    if ajustar_cantidad and not cabe(cantidad):
        bajo,alto=0,cantidad
        while bajo<alto:
            medio=(bajo+alto+1)//2
            if cabe(medio):bajo=medio
            else:alto=medio-1
        cantidad=bajo
    if cantidad<1 or not cabe(cantidad):
        raise ValueError('Cobertura: poder de compra insuficiente para ambas patas')
    return dict(cantidad=cantidad,nocional_incremental=abs(round(-delta*100*cantidad))*ask,aplica_cobertura=True)
