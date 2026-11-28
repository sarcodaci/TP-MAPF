"""Ventas PAPER individuales: puts con efectivo y calls con acciones existentes.

Usa el journal de ordenes compartido: persiste antes de enviar, nunca reintenta
un POST incierto y solo recompra cantidades propias confirmadas por el broker.
"""
import json
import re
from datetime import date, datetime
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING
from urllib.error import HTTPError
from uuid import uuid4

from comprar_alpaca import numero, edad
from ordenes_abiertas import consultar_ordenes_abiertas, simbolos_abiertos
from plazos_opciones import permite_entrada, debe_cerrar
from politica_salida import tick_opcion
from riesgo import liquidez

OCC = re.compile(r'([A-Z.]+)(\d{6})([CP])(\d{8})')
ZERO = Decimal(0)


def decimal(valor):
    n = Decimal(str(valor))
    if not n.is_finite():
        raise ValueError('Cantidad o saldo no finito')
    return n


def propias(registro):
    """Cantidad neta de ventas garantizadas, sin atribuirse posiciones manuales."""
    out = {}
    for r in registro.filas():
        o, resp = json.loads(r['payload']), json.loads(r['respuesta'])
        if not o.get('client_order_id', '').startswith('fer-garant-'):
            continue
        s = o['symbol']
        qty = decimal(resp.get('filled_qty') or 0)
        if o.get('position_intent') == 'sell_to_open':
            out[s] = out.get(s, ZERO) + qty
        elif o.get('position_intent') == 'buy_to_close':
            out[s] = out.get(s, ZERO) - qty
    return {s: q for s, q in out.items() if q > 0}


def prima_propia(registro, symbol):
    qty = costo = ZERO
    for r in registro.filas():
        o, resp = json.loads(r['payload']), json.loads(r['respuesta'])
        if o.get('symbol') != symbol or not o.get('client_order_id','').startswith('fer-garant-'):
            continue
        fills = decimal(resp.get('filled_qty') or 0)
        if not fills:
            continue
        if o.get('position_intent') == 'sell_to_open':
            costo += fills * numero(resp['filled_avg_price'])
            qty += fills
        elif o.get('position_intent') == 'buy_to_close' and qty > 0:
            restante = max(ZERO, qty-fills)
            costo *= restante / qty
            qty = restante
    if qty <= 0:
        raise ValueError('Sin prima propia conciliada')
    return costo / qty


def garantias(cuenta, posiciones, ordenes):
    """Reserva conservadora de TODAS las ventas, incluso patas de paquetes.

No netea patas compradas ni descuenta la prima recibida del colateral. Una
orden MLeg abierta bloquea nuevas ventas: no suponemos su cantidad de patas.
"""
    cash = max(ZERO, decimal(cuenta.get('cash', 0)))
    acciones = {}
    cortas = {}
    for p in posiciones:
        s = p['symbol']; m = OCC.fullmatch(s)
        q = abs(decimal(p['qty']))
        if m and p.get('side') == 'short':
            cortas[s] = cortas.get(s, ZERO) + q
        elif p.get('asset_class') == 'us_equity' and p.get('side') == 'long':
            acciones[s] = q
    for o in ordenes:
        if o.get('legs') or o.get('order_class') == 'mleg':
            raise ValueError('Esperar la conciliacion de las ordenes de paquetes abiertas')
        s = o['symbol']; m = OCC.fullmatch(s)
        pendiente = max(ZERO, decimal(o['qty']) - decimal(o.get('filled_qty') or 0))
        if m and o.get('side') == 'sell' and o.get('position_intent') != 'sell_to_close':
            cortas[s] = cortas.get(s, ZERO) + pendiente
        elif o.get('side') == 'buy':
            # Las compras en curso tambien comprometen efectivo.
            cash -= pendiente * numero(o['limit_price']) * (100 if m else 1)
        elif not m and o.get('side') == 'sell':
            acciones[s] = acciones.get(s, ZERO) - pendiente
    for s, q in cortas.items():
        m = OCC.fullmatch(s)
        if m[3] == 'P':
            cash -= decimal(m[4]) / 1000 * 100 * q
        else:
            acciones[m[1]] = acciones.get(m[1], ZERO) - 100 * q
    return max(ZERO, cash), acciones


def preparar(f, contrato, quote, now, cfg, feed, cantidad):
    if (f.get('lado') != 'VENDER' or f.get('modelo_precio') not in ('bs', 'heston')
            or not f.get('modelo_confiable') or not f.get('evaluable_entrada')
            or str(f.get('viol_estatica', '')).lower() != 'false'):
        raise ValueError('Venta sin senal BS/Heston fiable y evaluable')
    if f.get('source_feed') != 'Alpaca ' + feed or f.get('modelo_fecha') != now.date().isoformat():
        raise ValueError('Feed o fecha del modelo incorrectos')
    for campo in ('quote_timestamp', 'modelo_cotizacion_mas_antigua'):
        if not 0 <= edad(f[campo], now) <= cfg.get('max_edad_modelo_segundos', 1200):
            raise ValueError('Modelo antiguo o futuro')
    if not 0 <= edad(quote['t'], now) <= cfg.get('max_edad_quote_entrada', 60):
        raise ValueError('Quote antigua o futura')
    m = OCC.fullmatch(f['contrato'])
    if (not m or m[1] != f['ticker'] or ('call' if m[3] == 'C' else 'put') != f['tipo']
            or decimal(m[4]) / 1000 != numero(f['strike'])
            or date.fromisoformat(f['venc']).strftime('%y%m%d') != m[2]):
        raise ValueError('Identidad OCC distinta al modelo')
    if (contrato.get('symbol') != f['contrato'] or not contrato.get('tradable')
            or contrato.get('status') != 'active' or numero(contrato['size']) != 100
            or contrato.get('type') != f['tipo']
            or numero(contrato['strike_price']) != numero(f['strike'])
            or contrato.get('expiration_date') != f['venc']
            or not permite_entrada(f['venc'], cfg, now)):
        raise ValueError('Contrato o vencimiento no operable')
    if cantidad < 1 or cantidad != int(cantidad):
        raise ValueError('Cantidad no entera positiva')
    liquidez(contrato, quote, now, cantidad, cfg,
             dict(min_open_interest=cfg.get('min_open_interest', 100), max_edad_oi_dias=4))
    bid = numero(quote['bp'])
    tick = tick_opcion(bid, contrato.get('ppind') if cfg.get('usar_ticks_contrato') else None)
    limite = (bid / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
    numero(limite)
    teorico = numero(f['arbol'])
    margen = decimal(f.get('margen_modelo_precio', 'NaN'))
    numerico = decimal(f.get('margen_numerico', 'NaN')) if cfg.get('exigir_margen_numerico') else ZERO
    comision = decimal(cfg.get('comision_opcion_contrato', .65))
    umbral = decimal(cfg.get('umbral_senal', .02))
    minimo = decimal(cfg.get('ganancia_min_entrada_usd') or 0)
    if min(margen, numerico, comision, umbral, minimo) < 0:
        raise ValueError('Margenes o costos invalidos')
    if limite - teorico <= margen + numerico + umbral * teorico:
        raise ValueError('Venta sin ventaja suficiente al recotizar')
    if (limite - teorico - margen - numerico) * 100 - 2 * comision < minimo:
        raise ValueError('Ventaja neta insuficiente despues de costos')
    return dict(symbol=f['contrato'], qty=str(int(cantidad)), side='sell', type='limit',
                limit_price=str(limite), time_in_force='day', position_intent='sell_to_open',
                client_order_id='fer-garant-' + uuid4().hex)


def confirmar_respuesta(resp):
    if not isinstance(resp, dict) or not resp.get('id') or not resp.get('status'):
        raise ValueError('Respuesta incompleta; intento conservado para reconciliar')


def enviar(api, registro, senales, args):
    import paper_bot as bot
    import freno_riesgo
    from butterfly import reserva_y_contratos
    cfg = args.configuracion['modelo']
    if not cfg.get('ventas_garantizadas'):
        return []
    resultados = []
    # Reservas virtuales compartidas por todas las propuestas de esta vista previa.
    virtuales = []
    gasto_virtual = ZERO
    for f in sorted((f for f in senales if f.get('lado') == 'VENDER'),
                    key=lambda f: float(f.get('edge', 0)), reverse=True):
        symbol = f['contrato']
        try:
            if bot.STOP.exists():
                break
            if cfg.get('permitir_entradas_modelo', True) is False:
                raise ValueError('Entradas del modelo pausadas hasta validar señales y ejecución')
            if cfg.get('freno_riesgo_activo', False) and freno_riesgo.PAUSA.exists():
                raise ValueError('Aperturas pausadas por PAUSAR_ENTRADAS')
            if any(r['estado'] == 'pendiente_reconciliar' for r in registro.filas()):
                raise ValueError('Intento pendiente de reconciliar; no se abren ventas')
            cuenta = bot.validar_cuenta(api)
            posiciones = api.request('/v2/positions')
            abiertas = consultar_ordenes_abiertas(api)
            reserva, ocupados, n_paquetes = reserva_y_contratos(registro)
            if symbol in ocupados or any(p['symbol'] == symbol for p in posiciones):
                raise ValueError('Contrato ya ocupado')
            if any(symbol in simbolos_abiertos(o) for o in abiertas + virtuales):
                raise ValueError('Contrato con orden pendiente')
            if any(r['estado'] not in bot.TERMINALES and json.loads(r['payload']).get('symbol')==symbol
                   for r in registro.filas()):
                raise ValueError('Orden propia del contrato pendiente de finalizar')
            if symbol in propias(registro):
                raise ValueError('Venta propia previa pendiente de cierre o asignacion')
            from reentradas import validar_reentrada
            validar_reentrada(registro, [symbol], cfg, bot.ahora())
            # Nunca prestar acciones administradas por el hedge automatico.
            if f['tipo'] == 'call' and registro.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hedge_ordenes'").fetchone():
                if registro.db.execute('SELECT 1 FROM hedge_ordenes WHERE cuenta=? AND json_extract(payload,\'$.symbol\')=?',
                                       (registro.account, f['ticker'])).fetchone():
                    raise ValueError('Acciones del ticker administradas por cobertura automatica')
            efectivo, acciones = garantias(cuenta, posiciones, abiertas + virtuales)
            colateral = numero(f['strike']) * 100
            capacidad = (efectivo / colateral if f['tipo'] == 'put'
                         else acciones.get(f['ticker'], ZERO) / 100)
            cantidad = min(int(capacidad), int(args.cantidad) if args.cantidad is not None else 1)
            if cfg.get('max_contratos') is not None:
                cantidad = min(cantidad, int(cfg['max_contratos']))
            consumo, n = registro.consumo(bot.ahora().date().isoformat())
            if args.max_ordenes is not None and n + n_paquetes + len(virtuales) >= args.max_ordenes:
                raise ValueError('Maximo compartido de operaciones alcanzado')
            if args.presupuesto is not None:
                cantidad = min(cantidad, int(max(ZERO, args.presupuesto - consumo - reserva - gasto_virtual) / colateral))
            if cantidad < 1:
                raise ValueError('Sin efectivo o acciones libres para garantizar un contrato')
            contrato = api.request('/v2/options/contracts/' + symbol)
            quote = api.request('/v1beta1/options/quotes/latest', {'symbols':symbol, 'feed':args.feed}, data=True)['quotes'][symbol]
            quote_ejecucion = dict(quote)
            quote_consultada = bot.ahora().isoformat()
            cantidad = min(cantidad, int(numero(quote['bs'])))
            orden = preparar(f, contrato, quote, bot.ahora(), cfg, args.feed, cantidad)
            if not api.request('/v2/clock')['is_open']:
                raise ValueError('Mercado cerrado')
            costo = colateral * cantidad
            guard = None
            perdida_maxima = None
            if cfg.get('freno_riesgo_activo', False):
                perdida_maxima = freno_riesgo.perdida_maxima_paquete([f['strike']], [-1], f['tipo'],
                    -Decimal(orden['limit_price']), cantidad, cfg.get('comision_opcion_contrato', '.65'))
                cfg_guard = dict(cfg,
                    riesgo_reservado_preview_usd=getattr(args, 'riesgo_reservado_preview_usd', 0),
                    riesgo_reservado_ticker_preview_usd=getattr(args, 'riesgo_reservado_ticker_preview_usd', {}))
                guard = freno_riesgo.validar_apertura(api, registro, cfg_guard, args.feed, perdida_maxima,
                    simbolos=[symbol], ticker=f['ticker'], ahora=bot.ahora())
                if not 0 <= edad(quote['t'], bot.ahora()) <= cfg.get('max_edad_quote_entrada', 60):
                    raise ValueError('Quote de entrada antigua después de verificar el freno de riesgo')
            item = dict(contrato=symbol, orden=orden, garantia_reservada_usd=str(costo),
                        estrategia='put_con_efectivo' if f['tipo']=='put' else 'call_con_acciones',
                        estado='vista_previa', quote_ejecucion=quote_ejecucion,
                        quote_ejecucion_consultada_utc=quote_consultada, freno_riesgo=guard,
                        perdida_maxima_usd=str(perdida_maxima) if perdida_maxima is not None else None)
            if args.enviar:
                if bot.STOP.exists() or (cfg.get('freno_riesgo_activo', False) and freno_riesgo.PAUSA.exists()):
                    break
                registro.reservar(orden, costo, None if args.presupuesto is None else max(ZERO,args.presupuesto-reserva),
                                  None if args.max_ordenes is None else max(0,args.max_ordenes-n_paquetes))
                registro.atribuir(orden['client_order_id'], dict(f, quote_ejecucion=quote_ejecucion,
                    quote_ejecucion_consultada_utc=quote_consultada, freno_riesgo=guard))
                try:
                    if bot.STOP.exists() or (cfg.get('freno_riesgo_activo', False) and freno_riesgo.PAUSA.exists()):
                        registro.actualizar(orden['client_order_id'], dict(status='rejected', filled_qty='0',
                            motivo='No enviada: pausa detectada antes del POST'))
                        raise ValueError('Aperturas pausadas antes del POST')
                    if cfg.get('freno_riesgo_activo', False) and not 0 <= edad(quote['t'], bot.ahora()) <= cfg.get('max_edad_quote_entrada', 60):
                        registro.actualizar(orden['client_order_id'], dict(status='rejected', filled_qty='0',
                            motivo='No enviada: quote vencida antes del POST'))
                        raise ValueError('Quote de entrada antigua antes del POST')
                    resp = api.request('/v2/orders', payload=orden)
                except HTTPError as exc:
                    if exc.code in (400,401,403,422):
                        registro.actualizar(orden['client_order_id'], dict(status='rejected', motivo=str(exc)))
                    raise
                confirmar_respuesta(resp)
                registro.actualizar(orden['client_order_id'], resp)
                item.update(estado='enviada', respuesta=resp)
            else:
                virtuales.append(orden)
                gasto_virtual += costo
                if cfg.get('freno_riesgo_activo', False):
                    args.riesgo_reservado_preview_usd = decimal(getattr(args, 'riesgo_reservado_preview_usd', 0)) + perdida_maxima
                    reservas = dict(getattr(args, 'riesgo_reservado_ticker_preview_usd', {}))
                    reservas[f['ticker']] = str(decimal(reservas.get(f['ticker'], 0)) + perdida_maxima)
                    args.riesgo_reservado_ticker_preview_usd = reservas
            resultados.append(item)
        except (ValueError, KeyError, ArithmeticError, OSError) as exc:
            resultados.append(dict(contrato=symbol, estado='omitida', motivo=str(exc)))
    return resultados


def supervisar(api, registro, cfg, feed, enviar=False):
    """Recompra solo ventas propias; stops supervisados con limite DAY."""
    import paper_bot as bot
    owned = propias(registro)
    if not owned:
        return []
    if not api.request('/v2/clock')['is_open']:
        return [dict(estado='mercado_cerrado')]
    if any(r['estado']=='pendiente_reconciliar' for r in registro.filas()):
        return [dict(estado='bloqueado', motivo='intento pendiente de reconciliar')]
    posiciones = {p['symbol']:p for p in api.request('/v2/positions')}
    abiertas = consultar_ordenes_abiertas(api)
    pendientes=set().union(*(simbolos_abiertos(o) for o in abiertas)) if abiertas else set()
    a_cotizar=[s for s in owned if posiciones.get(s,{}).get('side')=='short' and s not in pendientes]
    quotes={}
    if a_cotizar:
        try:
            quotes=api.request('/v1beta1/options/quotes/latest',
                               {'symbols':','.join(a_cotizar),'feed':feed},data=True)['quotes']
        except (ValueError,KeyError,ArithmeticError,OSError) as exc:
            return [dict(contrato=s,estado='cierre_bloqueado',motivo=str(exc)) for s in a_cotizar]
    out = []
    for symbol, qty in owned.items():
        try:
            p = posiciones.get(symbol)
            if not p or p.get('side') != 'short':
                out.append(dict(contrato=symbol, estado='revisar_asignacion_o_cierre_externo'))
                continue
            if symbol in pendientes:
                out.append(dict(contrato=symbol, estado='orden_abierta'))
                continue
            qty = min(qty, abs(decimal(p['qty'])))
            if qty != int(qty):
                raise ValueError('Cantidad short no entera')
            # La identidad OCC se verifico al abrir: su vencimiento no cambia.
            identidad=OCC.fullmatch(symbol)
            if identidad is None:raise ValueError('Contrato propio sin identidad OCC valida')
            vencimiento=datetime.strptime(identidad[2],'%y%m%d').date().isoformat()
            q = quotes[symbol]
            now = bot.ahora()
            if not 0 <= edad(q['t'],now) <= cfg.get('max_edad_quote_salida',60):
                raise ValueError('Quote de cierre antigua o futura')
            ask = numero(q['ap']); bid = decimal(q['bp'])
            if not ZERO <= bid <= ask or numero(q['as']) < qty:
                raise ValueError('Quote de cierre cruzada o sin profundidad')
            entry = prima_propia(registro, symbol)
            motivo = 'vencimiento' if debe_cerrar(vencimiento,cfg,now) else None
            if cfg.get('cerrar_por_perdida',True) and ask >= entry * (1 + decimal(cfg.get('stop_pct_short',.5))):
                motivo = motivo or 'stop_short'
            fees=2*decimal(cfg.get('comision_opcion_contrato',.65))
            if (ask <= entry * (1 - decimal(cfg.get('take_profit_short',.5)))
                    and (entry-ask)*100-fees >= decimal(cfg.get('ganancia_min_entrada_usd') or 0)):
                motivo = motivo or 'beneficio_short'
            if motivo is None:
                out.append(dict(contrato=symbol,estado='mantener_venta_garantizada'))
                continue
            # La metadata solo hace falta si se va a proponer una recompra.
            contrato=api.request('/v2/options/contracts/'+symbol)
            if not 0<=edad(q['t'],bot.ahora())<=cfg.get('max_edad_quote_salida',60):
                raise ValueError('Quote de cierre antigua despues de consultar el contrato')
            tick = tick_opcion(ask,contrato.get('ppind') if cfg.get('usar_ticks_contrato') else None)
            limite = (ask/tick).to_integral_value(rounding=ROUND_CEILING)*tick
            o = dict(symbol=symbol, qty=str(int(qty)), side='buy', type='limit', limit_price=str(limite),
                     time_in_force='day', position_intent='buy_to_close', client_order_id='fer-garant-'+uuid4().hex)
            item = dict(contrato=symbol, estado='propuesta_cierre', motivo=motivo, orden=o)
            if enviar and not bot.STOP.exists():
                registro.reservar_salida(o, item)
                try:
                    resp = api.request('/v2/orders',payload=o)
                except HTTPError as exc:
                    if exc.code in (400,401,403,422):
                        registro.actualizar(o['client_order_id'],dict(status='rejected',motivo=str(exc)))
                    raise
                confirmar_respuesta(resp)
                registro.actualizar(o['client_order_id'],resp)
                item.update(estado='cierre_enviado',respuesta=resp)
            out.append(item)
        except (ValueError,KeyError,ArithmeticError,OSError) as exc:
            out.append(dict(contrato=symbol,estado='cierre_bloqueado',motivo=str(exc)))
    return out
