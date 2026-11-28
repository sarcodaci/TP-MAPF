"""Liquidez de entrada y stop supervisado de posiciones LONG propias en paper."""
import hashlib
import json
import time
from datetime import date, timedelta
from decimal import Decimal, ROUND_FLOOR, InvalidOperation
from urllib.error import HTTPError
from comprar_alpaca import numero, edad
from ordenes_abiertas import consultar_ordenes_abiertas,ids_ordenes
from filtros_salida import validar_quote, confirmar_stop


def referencia_stop(api, symbol, feed, ahora, cfg):
    """Quote -> ultimo trade -> barra cerrada. Trades/barras no son bid firme."""
    q = api.request('/v1beta1/options/quotes/latest', {'symbols':symbol,'feed':feed}, data=True).get('quotes', {}).get(symbol, {})
    try:
        if not 0 <= edad(q['t'], ahora) <= (60 if feed == 'opra' else 1200):
            raise ValueError('Quote antigua')
        bid, ask = numero(q['bp']), numero(q['ap'])
        if ask < bid or numero(q.get('bs',0)) < 1:
            raise ValueError('Quote sin bid ejecutable')
        return bid, 'bid', q['t']
    except (ValueError, KeyError):
        if not cfg.get('stop_fallback'):
            raise ValueError('Quote antigua o invalida: stop no evaluable')
    max_age = cfg.get('max_edad_stop_fallback', 1200 if feed == 'indicative' else 120)
    try:
        trade = api.request('/v1beta1/options/trades/latest', {'symbols':symbol,'feed':feed}, data=True).get('trades', {}).get(symbol, {})
        if 0 <= edad(trade['t'], ahora) <= max_age:
            return numero(trade['p']), 'ultimo_trade_no_bid', trade['t']
    except (KeyError, ValueError, HTTPError):
        pass
    # Sin permiso de tiempo real, el endpoint de barras exige un end demorado.
    fin = ahora - timedelta(minutes=15 if feed == 'indicative' else 0)
    try:
        barras = api.request('/v1beta1/options/bars', dict(symbols=symbol, timeframe='1Min',
            start=(ahora-timedelta(seconds=max_age+60)).isoformat(), end=fin.isoformat(),
            sort='desc', limit=20), data=True).get('bars', {}).get(symbol, [])
        for b in barras:
            # t es inicio de barra; exigir que haya cerrado y conservar edad real.
            if 60 <= edad(b['t'], ahora) <= max_age and float(b.get('v', 0)) > 0:
                return numero(b['c']), 'barra_1min_no_bid', b['t']
    except HTTPError:
        pass
    raise ValueError('Sin quote, trade ni barra reciente: stop no evaluable')

def validar_open_interest(contrato, ahora, minimo, max_edad_dias=4,permitir_desconocido=False):
    """Valida OI; modo opcional devuelve False ante ausencia, nunca inventa datos."""
    if not minimo:return False
    etiqueta=f" ({contrato['symbol']})" if contrato.get('symbol') else ''
    valor=contrato.get('open_interest')
    if valor is None or valor=='':
        if not permitir_desconocido:raise ValueError('Liquidez: open interest desconocido en Alpaca'+etiqueta)
        oi=None
    else:
        try:oi=Decimal(str(valor))
        except (InvalidOperation,ValueError,TypeError) as exc:
            raise ValueError('Liquidez: open interest invalido'+etiqueta) from exc
        if not oi.is_finite() or oi<0:raise ValueError('Liquidez: open interest invalido'+etiqueta)
        if oi<minimo:raise ValueError('Liquidez: open interest insuficiente o desconocido'+etiqueta)
    fecha=contrato.get('open_interest_date')
    if not isinstance(fecha,str) or not fecha.strip():
        if permitir_desconocido and (fecha is None or fecha==''):return False
        raise ValueError('Liquidez: fecha de open interest ausente o invalida'+etiqueta)
    try:
        observacion=date.fromisoformat(fecha.strip())
    except ValueError as exc:
        raise ValueError('Liquidez: fecha de open interest invalida'+etiqueta) from exc
    if not 0<=(ahora.date()-observacion).days<=max_edad_dias:
        raise ValueError('Liquidez: open interest desactualizado o con fecha futura'+etiqueta)
    return oi is not None


def liquidez(contrato, quote, ahora, cantidad, cfg, paper):
    bid, ask = numero(quote['bp']), numero(quote['ap'])
    if bid > ask or (ask-bid)/((ask+bid)/2) > Decimal(str(cfg['liq_spread_exec'])):
        raise ValueError('Liquidez: spread cruzado o demasiado ancho')
    if min(numero(quote.get('bs', 0)), numero(quote.get('as', 0))) < max(cantidad, cfg['liq_prof_exec']):
        raise ValueError('Liquidez: profundidad insuficiente en bid/ask')
    return validar_open_interest(contrato,ahora,paper['min_open_interest'],paper.get('max_edad_oi_dias',4),
                                 permitir_desconocido=not cfg.get('oi_obligatorio',True))

def _supervisar_legacy(api, registro, cfg, feed, ahora, enviar=False):
    """Salidas sell_to_close. Journal antes del POST y reconciliacion sin reenvio.

    Solo administra cantidad neta ejecutada por este bot. No abre posiciones.
    El stop se evalua contra BID y precio promedio de entrada; no es garantia
    de precio. Una salida usa limit DAY y puede quedar pendiente.
    """
    inicio_revision=time.monotonic()
    from paper_bot import TERMINALES
    resultados = []
    if not api.request('/v2/clock')['is_open']:
        return [{'estado':'mercado_cerrado'}]
    filas = registro.filas()
    if any(r['estado'] == 'pendiente_reconciliar' for r in filas):
        return [{'estado':'bloqueado', 'motivo':'intento pendiente de reconciliar'}]
    posiciones = {p['symbol']:p for p in api.request('/v2/positions')}
    netos = {}
    protecciones = registro.protecciones()
    for row in filas:
        order, response = json.loads(row['payload']), json.loads(row['respuesta'])
        qty = Decimal(str(response.get('filled_qty') or 0))
        symbol = order['symbol']
        item = netos.setdefault(symbol, {'qty':Decimal(0), 'cost':Decimal(0), 'stop':None, 'cierre':None, 'generacion':''})
        if order.get('position_intent') == 'buy_to_open' and qty > 0:
            if item['qty'] == 0:
                item['stop'] = item['cierre'] = None
                item['generacion'] = row['client_id']
            protection = protecciones.get(row['client_id'])
            if protection:
                value=numero(protection['stop'])
                item['stop']=max(item['stop'] or value,value)
                cierre=protection.get('cierre')
                if cierre:item['cierre']=min(item['cierre'] or cierre,cierre)
            item['qty'] += qty
            item['cost'] += qty * numero(response['filled_avg_price'])
        elif order.get('position_intent') == 'sell_to_close' and qty > 0:
            # Registro ordenado cronologicamente; costo promedio del remanente.
            if item['qty'] > 0:
                item['cost'] *= max(Decimal(0), item['qty']-qty)/item['qty']
            item['qty'] = max(Decimal(0), item['qty']-qty)
    for symbol, owned in netos.items():
        if owned['qty'] <= 0 or symbol not in posiciones:
            continue
        position = posiciones[symbol]
        if position.get('side') != 'long':
            continue
        try:
            qty = min(owned['qty'], numero(position['qty']))
            if qty != int(qty):
                raise ValueError('Cantidad no entera')
            # No cerrar mientras una compra o salida siga abierta (incluye parciales).
            coincidencias=consultar_ordenes_abiertas(api,symbol)
            if coincidencias:
                resultados.append({'contrato':symbol,'estado':'orden_abierta', 'motivo':f'esperando orden del mismo contrato (id: {ids_ordenes(coincidencias)}) antes del stop'})
                continue
            entry = owned['cost']/owned['qty']
            stop = entry * (1-Decimal(str(cfg['stop_pct_long'])))
            if owned['stop'] is not None:stop=max(stop,owned['stop'])
            contract = api.request('/v2/options/contracts/'+symbol)
            dias = (date.fromisoformat(contract['expiration_date'])-ahora.date()).days
            from plazos_opciones import debe_cerrar
            temporal = debe_cerrar(contract['expiration_date'],cfg,ahora) or (not cfg.get('todos_vencimientos') and owned['cierre'] and ahora.date() >= date.fromisoformat(owned['cierre']))
            if cfg.get('filtros_salida'):
                quote = api.request('/v1beta1/options/quotes/latest', {'symbols':symbol,'feed':feed}, data=True).get('quotes', {}).get(symbol, {})
                instante_quote=ahora+timedelta(seconds=max(0,time.monotonic()-inicio_revision))
                bid, _, fecha_stop = validar_quote(quote, instante_quote, cfg, qty, temporal=temporal)
                fuente_stop = 'bid'
            else:
                bid, fuente_stop, fecha_stop = referencia_stop(api, symbol, feed, ahora, cfg)
            stop_activo=cfg.get('cerrar_por_perdida',True)
            reason = 'stop_loss' if stop_activo and bid <= stop else ('cierre_temporal' if temporal else '')
            if cfg.get('filtros_salida') and temporal:
                reason = 'cierre_temporal'
            generacion = f"{owned['generacion']}|{owned['qty']}|{entry}|{stop}"
            confirmado, cuenta_confirmaciones = confirmar_stop(registro, 'long:'+symbol, generacion, fecha_stop,
                                                               cfg, activo=reason=='stop_loss')
            result = {'contrato':symbol, 'bid':str(bid) if fuente_stop == 'bid' else None,
                      'precio_control':str(bid), 'fuente_control':fuente_stop, 'fecha_control':fecha_stop,
                      'entrada':str(entry), 'stop_loss':str(stop) if stop_activo else None,
                      'cierre_por_perdida_activo':stop_activo, 'estado':reason or 'vigilando'}
            resultados.append(result)
            if reason == 'stop_loss' and not confirmado:
                result.update(estado='stop_pendiente_confirmacion', confirmaciones=cuenta_confirmaciones,
                              confirmaciones_necesarias=cfg.get('confirmaciones_stop',1))
                continue
            if not reason and not cfg.get('tomar_ganancia_long'):
                continue
            tick = Decimal('.05') if bid < 3 else Decimal('.10')
            referencia_limite = bid
            if fuente_stop != 'bid':
                descuento = Decimal(str(cfg.get('descuento_limite_stop_fallback', '.05')))
                if not 0 <= descuento < 1:
                    raise ValueError('Descuento limite fallback invalido')
                referencia_limite *= 1-descuento
            limit = (referencia_limite/tick).to_integral_value(rounding=ROUND_FLOOR)*tick
            numero(limit)
            if cfg.get('tomar_ganancia_long') and fuente_stop == 'bid':
                comision = Decimal(str(cfg.get('comision_opcion_contrato', '.65')))
                ganancia_usd = Decimal(str(cfg.get('ganancia_min_long_usd', 2)))
                ganancia_pct = Decimal(str(cfg.get('ganancia_min_long_pct', '.05')))
                if any(not x.is_finite() or x < 0 for x in (comision, ganancia_usd, ganancia_pct)):
                    raise ValueError('Costos y umbrales de ganancia deben ser no negativos y finitos')
                pnl = (limit-entry)*100*qty - comision*2*qty
                minimo = max(ganancia_usd*qty, ganancia_pct*entry*100*qty)
                result.update(pnl_limite_usd=str(pnl),ganancia_minima_usd=str(minimo))
                if not reason and pnl > 0 and pnl >= minimo:
                    reason = 'beneficio_neto'
                    result['estado'] = reason
            if not reason:
                continue
            cid = 'fer-exit-'+hashlib.sha256((symbol+str(len(filas))).encode()).hexdigest()[:32]
            order = {'symbol':symbol,'qty':str(int(qty)), 'side':'sell','type':'limit',
                     'limit_price':str(limit),'time_in_force':'day','position_intent':'sell_to_close','client_order_id':cid}
            result['orden'] = order
            result['enviado'] = False
            if enviar:
                # Comprueba el identificador remoto antes de reservar una nueva salida.
                try:
                    api.request('/v2/orders:by_client_order_id', {'client_order_id':cid})
                except HTTPError as exc:
                    if exc.code != 404:
                        raise
                else:
                    raise ValueError('Salida ya existente en broker; requiere reconciliacion')
                registro.reservar_salida(order)
                try:
                    response = api.request('/v2/orders', payload=order)
                except HTTPError as exc:
                    if exc.code in (400,401,403,422):
                        registro.actualizar(cid, {'status':'rejected','http_code':exc.code})
                    raise
                except (ValueError, KeyError) as exc:
                    raise RuntimeError('Respuesta de salida ilegible; reconciliar antes de continuar') from exc
                # Respuesta incierta: queda reservada y bloquea nuevos envios.
                if not isinstance(response,dict) or not response.get('id') or not response.get('status'):
                    raise RuntimeError('Salida incierta; reconciliar antes de continuar')
                registro.actualizar(cid, response)
                result.update(enviado=True, estado=response['status'])
                filas = registro.filas()
        except (ValueError, KeyError, ArithmeticError) as exc:
            confirmar_stop(registro, 'long:'+symbol, '', '', cfg, activo=False)
            resultados.append({'contrato':symbol,'estado':'stop_no_evaluable','motivo':str(exc)})
    return resultados


def _gestionar_abiertas(api, registro, abiertas, filas, cfg, ahora, limite, motivo, enviar):
    """Cancela una orden propia y difiere SIEMPRE la sustitución a otra revisión.

    Ninguna cancelación habilita un POST inmediato: primero se reconstruyen
    fills y posición del broker en el siguiente ciclo. Una respuesta incierta
    conserva pending_cancel y bloquea otra venta. No toca órdenes manuales/mleg.
    """
    from paper_bot import TERMINALES
    plazo = float(cfg.get('reevaluar_cierres_segundos', 30))
    if not plazo >= 0 or not plazo < float('inf'):
        raise ValueError('Plazo de reevaluación de cierres inválido')
    locales = {r['client_id']: r for r in filas}
    for remote in abiertas:
        cid = remote.get('client_order_id')
        row = locales.get(cid)
        if not row or remote.get('order_class') == 'mleg':
            return dict(estado='orden_abierta', motivo='Orden ajena o multileg; no se cancela automáticamente')
        payload = json.loads(row['payload'])
        intent = payload.get('position_intent')
        if intent not in ('buy_to_open', 'sell_to_close') or remote.get('symbol') != payload.get('symbol'):
            return dict(estado='orden_abierta', motivo='Orden no atribuible a la protección de esta posición')
        if remote.get('status') in ('pending_cancel', 'pending_replace'):
            return dict(estado='cancelacion_o_fill_pendiente', motivo='Esperando estado terminal confirmado')
        reciente = edad(remote.get('created_at') or remote.get('submitted_at') or row['creado'], ahora)
        es_riesgo = motivo in ('stop_loss', 'cierre_temporal')
        obsoleta = intent == 'sell_to_close' and limite < numero(payload['limit_price'])
        if not plazo or reciente < plazo or not (es_riesgo and (obsoleta or intent == 'buy_to_open')):
            return dict(estado='orden_abierta', motivo='Orden propia vigente; esperando fills o plazo de revisión')
        result = dict(estado='propuesta_cancelar_para_reducir_riesgo', client_order_id=cid,
                      motivo=motivo, limite_anterior=payload['limit_price'], limite_actual=str(limite), enviado=False)
        if not enviar:
            return result
        actual = api.request('/v2/orders:by_client_order_id', {'client_order_id': cid})
        registro.actualizar(cid, actual)
        if actual.get('status') in TERMINALES:
            result['estado'] = 'terminal_conciliado_revisar_posicion'
            return result
        if not actual.get('id') or actual.get('status') in ('pending_cancel', 'pending_replace'):
            result['estado'] = 'cancelacion_o_fill_pendiente'
            return result
        registro.actualizar(cid, dict(actual, status='pending_cancel'))
        try:
            api.request('/v2/orders/' + actual['id'], method='DELETE')
        except HTTPError as exc:
            if exc.code != 422:
                raise
        confirmado = api.request('/v2/orders:by_client_order_id', {'client_order_id': cid})
        registro.actualizar(cid, confirmado)
        result.update(enviado=True, estado='cancelada_revisar_posicion' if confirmado.get('status') == 'canceled'
                      else 'terminal_conciliado_revisar_posicion' if confirmado.get('status') in TERMINALES
                      else 'cancelacion_o_fill_pendiente', estado_broker=confirmado.get('status'))
        return result
    return dict(estado='orden_abierta', motivo='Esperando conciliación de orden')


def supervisar(api, registro, cfg, feed, ahora, enviar=False):
    """V2: TP persistido, stop con quote válida, parciales y reprice sin duplicar.

    Compatibilidad: posiciones sin política persistida conservan su stop y el
    TP histórico; la nueva configuración activa la gestión de riesgo mejorada.
    """
    politicas = registro.politicas() if hasattr(registro, 'politicas') else {}
    if not cfg.get('politica_salida_unificada') and not politicas:
        return _supervisar_legacy(api, registro, cfg, feed, ahora, enviar)
    from politica_salida import evaluar_politica_long, leer_politica
    inicio = time.monotonic()
    if not api.request('/v2/clock')['is_open']:
        return [{'estado': 'mercado_cerrado'}]
    filas = registro.filas()
    if any(r['estado'] == 'pendiente_reconciliar' for r in filas):
        return [{'estado': 'bloqueado', 'motivo': 'intento pendiente de reconciliar'}]
    posiciones = {p['symbol']: p for p in api.request('/v2/positions')}
    protecciones, netos = registro.protecciones(), {}
    for row in filas:
        orden, respuesta = json.loads(row['payload']), json.loads(row['respuesta'])
        q = Decimal(str(respuesta.get('filled_qty') or 0))
        if not q.is_finite() or q < 0:
            raise ValueError('Cantidad ejecutada inválida en journal')
        if not q:
            continue
        symbol = orden['symbol']
        item = netos.setdefault(symbol, dict(qty=Decimal(0), cost=Decimal(0), stop=None,
            cierre=None, generacion='', objetivo=Decimal(0), fee=Decimal(0), v2=True))
        if orden.get('position_intent') == 'buy_to_open':
            if item['qty'] == 0:
                item.update(stop=None, cierre=None, generacion=row['client_id'],
                            objetivo=Decimal(0), fee=Decimal(0), v2=True)
            protection = protecciones.get(row['client_id'])
            if protection:
                stop = numero(protection['stop'])
                item['stop'] = max(item['stop'] or stop, stop)
                if protection.get('cierre'):
                    item['cierre'] = min(item['cierre'] or protection['cierre'], protection['cierre'])
            policy = leer_politica(politicas.get(row['client_id']))
            if policy:
                item['objetivo'] += Decimal(policy['objetivo_neto_usd']) * q
                item['fee'] += Decimal(policy['comision_por_lado']) * q
                stop = Decimal(policy['stop_loss'])
                item['stop'] = max(item['stop'] or stop, stop)
            else:
                item['v2'] = False
            item['qty'] += q
            item['cost'] += q * numero(respuesta['filled_avg_price'])
        elif orden.get('position_intent') == 'sell_to_close' and item['qty'] > 0:
            factor = max(Decimal(0), item['qty'] - q) / item['qty']
            for key in ('cost', 'objetivo', 'fee'):
                item[key] *= factor
            item['qty'] = max(Decimal(0), item['qty'] - q)
    resultados = []
    for symbol, owned in netos.items():
        position = posiciones.get(symbol)
        if owned['qty'] <= 0 or not position or position.get('side') != 'long':
            continue
        try:
            qty = min(owned['qty'], numero(position['qty']))
            if qty != int(qty):
                raise ValueError('Cantidad no entera')
            entry = owned['cost'] / owned['qty']
            stop = entry * (1 - Decimal(str(cfg['stop_pct_long'])))
            if owned['stop'] is not None:
                stop = max(stop, owned['stop'])
            contract = api.request('/v2/options/contracts/' + symbol)
            from plazos_opciones import debe_cerrar
            temporal = bool(debe_cerrar(contract['expiration_date'], cfg, ahora) or (
                not cfg.get('todos_vencimientos') and owned['cierre'] and ahora.date() >= date.fromisoformat(owned['cierre'])))
            quote = api.request('/v1beta1/options/quotes/latest', {'symbols': symbol, 'feed': feed}, data=True).get('quotes', {}).get(symbol, {})
            instante = ahora + timedelta(seconds=max(0, time.monotonic() - inicio))
            # Primero validar datos estructurales y lado ejecutable. El spread
            # no puede impedir siquiera observar un disparador de riesgo.
            bid, _, fecha = validar_quote(quote, instante, cfg, 1, riesgo=True, parcial=True)
            fee = owned['fee'] / owned['qty'] if owned['v2'] else Decimal(str(cfg.get('comision_opcion_contrato', '.65')))
            target = owned['objetivo'] / owned['qty'] if owned['v2'] else max(
                Decimal(str(cfg.get('ganancia_min_long_usd', 2))), Decimal(str(cfg.get('ganancia_min_long_pct', '.05'))) * entry * 100)
            policy = dict(version=2, stop_loss=str(stop), objetivo_neto_usd=str(target),
                comision_por_lado=str(fee), multiplicador='100', tp_habilitado=owned['v2'] or cfg.get('tomar_ganancia_long', False))
            if cfg.get('usar_ticks_contrato') and type(contract.get('ppind')) is bool:
                policy['ppind']=contract['ppind']
            decision = evaluar_politica_long(entry, bid, policy, temporal=temporal,
                cerrar_por_perdida=cfg.get('cerrar_por_perdida', True))
            reason, limite = decision['motivo'], decision['limite']
            if reason not in ('stop_loss', 'cierre_temporal'):
                # Tomar beneficio sigue exigiendo el filtro completo.
                if reason:
                    validar_quote(quote, instante, cfg, qty)
            disponible = int(Decimal(str(quote['bs'])).to_integral_value(rounding=ROUND_FLOOR))
            parcial = reason in ('stop_loss', 'cierre_temporal') and cfg.get('salida_riesgo_parcial', True)
            cantidad = min(qty, Decimal(disponible)) if parcial else qty
            if reason and disponible < cantidad:
                raise ValueError('Salida: profundidad insuficiente del lado ejecutable')
            emergencia_pct = Decimal(str(cfg.get('stop_emergencia_pct', '.10')))
            if not emergencia_pct.is_finite() or not 0 <= emergencia_pct < 1:
                raise ValueError('Umbral de emergencia inválido')
            emergencia = reason == 'stop_loss' and emergencia_pct > 0 and bid <= stop * (1 - emergencia_pct)
            generacion = f"{owned['generacion']}|{owned['qty']}|{entry}|{stop}"
            confirmado, cuenta = confirmar_stop(registro, 'long:' + symbol, generacion, fecha, cfg,
                activo=reason == 'stop_loss', emergencia=emergencia)
            result = dict(contrato=symbol, estado=reason or 'vigilando', bid=str(bid), precio_control=str(bid),
                fuente_control='bid', fecha_control=fecha, entrada=str(entry), stop_loss=str(stop) if cfg.get('cerrar_por_perdida', True) else None,
                cierre_por_perdida_activo=cfg.get('cerrar_por_perdida', True), politica_version=2 if owned['v2'] else 'historica',
                pnl_limite_usd=str(decision['pnl_neto_unidad'] * qty), ganancia_minima_usd=str(target * qty), emergencia=emergencia)
            resultados.append(result)
            if reason == 'stop_loss' and not confirmado:
                result.update(estado='stop_pendiente_confirmacion', confirmaciones=cuenta,
                              confirmaciones_necesarias=cfg.get('confirmaciones_stop', 1))
                continue
            abiertas = consultar_ordenes_abiertas(api, symbol)
            if abiertas:
                result.update(_gestionar_abiertas(api, registro, abiertas, filas, cfg, instante, limite, reason, enviar))
                continue
            if not reason:
                continue
            if cantidad < 1:
                raise ValueError('Salida: sin tamaño ejecutable para reducir riesgo')
            cid = 'fer-exit-' + hashlib.sha256((symbol + str(len(filas))).encode()).hexdigest()[:32]
            orden = dict(symbol=symbol, qty=str(int(cantidad)), side='sell', type='limit', limit_price=str(limite),
                time_in_force='day', position_intent='sell_to_close', client_order_id=cid)
            result.update(orden=orden, enviado=False, cantidad_total=str(qty), cantidad_cierre=str(cantidad),
                          remanente_previsto=str(qty - cantidad), motivo_cierre=reason)
            if not enviar:
                continue
            try:
                api.request('/v2/orders:by_client_order_id', {'client_order_id': cid})
            except HTTPError as exc:
                if exc.code != 404:
                    raise
            else:
                raise ValueError('Salida ya existente en broker; requiere reconciliación')
            registro.reservar_salida(orden, dict(motivo=reason, politica=policy, quote_timestamp=fecha,
                cantidad_total=str(qty), cantidad_cierre=str(cantidad), emergencia=emergencia))
            try:
                response = api.request('/v2/orders', payload=orden)
            except HTTPError as exc:
                if exc.code in (400, 401, 403, 422):
                    registro.actualizar(cid, {'status': 'rejected', 'http_code': exc.code})
                raise
            if not isinstance(response, dict) or not response.get('id') or not response.get('status'):
                raise RuntimeError('Salida incierta; reconciliar antes de continuar')
            registro.actualizar(cid, response)
            result.update(enviado=True, estado=response['status'])
            filas = registro.filas()
        except (ValueError, KeyError, ArithmeticError) as exc:
            confirmar_stop(registro, 'long:' + symbol, '', '', cfg, activo=False)
            resultados.append(dict(contrato=symbol, estado='stop_no_evaluable', motivo=str(exc)))
    return resultados
