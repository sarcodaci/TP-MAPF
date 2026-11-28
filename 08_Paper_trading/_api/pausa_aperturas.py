"""Retira pendientes propios de entrada sin tocar fills, coberturas ni cierres.

Solo utiliza GET y DELETE. Una cancelacion incierta no origina otra orden; las
posiciones ejecutadas siguen bajo los monitores habituales. El llamador decide
si hay una pausa activa y si esta autorizado el envio de cancelaciones.
"""
from decimal import Decimal
from urllib.parse import quote

PREFIJOS_APERTURA = ('fer-bs-', 'fer-ibt-', 'fer-garant-', 'fer-bfo-')
INTENTS_APERTURA = {'buy_to_open', 'sell_to_open'}
TERMINALES = {'filled', 'canceled', 'expired', 'rejected', 'replaced'}


def _es_apertura(orden):
    if not isinstance(orden, dict):
        return False
    cid = orden.get('client_order_id')
    if not isinstance(cid, str) or not cid.startswith(PREFIJOS_APERTURA):
        return False
    if orden.get('position_intent') is not None and orden['position_intent'] not in INTENTS_APERTURA:
        return False
    patas = orden.get('legs')
    if cid.startswith('fer-bfo-') or orden.get('order_class') == 'mleg' or patas:
        # No cancelar padres incompletos ni un paquete con una pata de cierre.
        return (isinstance(patas, list) and bool(patas) and
                all(isinstance(p, dict) and not p.get('legs') and
                    p.get('position_intent') in INTENTS_APERTURA for p in patas))
    return orden.get('position_intent') in INTENTS_APERTURA


def _respuesta_valida(orden, oid, cid):
    if (not isinstance(orden, dict) or orden.get('id') != oid or
            orden.get('client_order_id') != cid or not isinstance(orden.get('status'), str) or
            not orden['status']):
        raise ValueError('Identidad o estado de orden no confirmados')
    for fila in [orden, *(orden.get('legs') or [])]:
        cantidad = Decimal(str(fila.get('filled_qty') or 0))
        if not cantidad.is_finite() or cantidad < 0:
            raise ValueError('Cantidad ejecutada no verificable')
    return orden


def _sincronizar(registro, cid, respuesta):
    if registro is None:
        return
    if not cid.startswith('fer-bfo-'):
        registro.actualizar(cid, respuesta)
        return
    # Libro.actualizar conserva la politica y las marcas locales del paquete.
    if registro.db.execute("SELECT 1 FROM sqlite_master WHERE name='bf_ordenes'").fetchone():
        fila = registro.db.execute('SELECT 1 FROM bf_ordenes WHERE cuenta=? AND cid=?',
                                  (registro.account, cid)).fetchone()
        if fila:
            from butterfly import Libro
            Libro(registro).actualizar(cid, respuesta)


def _error(exc):
    # No copiar respuestas HTTP o texto de excepciones que pueda incluir datos privados.
    return dict(tipo=type(exc).__name__, codigo_http=getattr(exc, 'code', None))


def retirar_aperturas_propias(api, registro=None):
    """Cancela solo remanentes de aperturas propias confirmadas por el broker.

    Devuelve una lista de decisiones, incluidos errores e incertidumbre. Un
    listado de 500 filas puede estar truncado y se rechaza antes de cancelar.
    Cada id se procesa una sola vez por llamada; pending_cancel/pending_replace
    se concilian sin repetir DELETE. Nunca vende fills ni reabre posiciones.
    """
    try:
        abiertas = api.request('/v2/orders', {'status': 'open', 'limit': 500, 'nested': 'true'})
        if not isinstance(abiertas, list) or len(abiertas) >= 500:
            raise ValueError('Listado abierto incompleto o ilegible')
    except Exception as exc:
        return [dict(estado='error_consultar_aperturas_pausadas', error=_error(exc))]
    resultados = []
    vistos = set()
    for candidata in abiertas:
        if not _es_apertura(candidata):
            continue
        oid, cid = candidata.get('id'), candidata.get('client_order_id')
        if not isinstance(oid, str) or not oid or oid in vistos:
            if not oid:
                resultados.append(dict(estado='error_identificar_apertura_pausada', client_order_id=cid))
            continue
        vistos.add(oid)
        ruta = '/v2/orders/' + quote(oid, safe='')
        item = dict(client_order_id=cid, id=oid, cancelacion_solicitada=False)
        errores_journal = []

        def sincronizar(respuesta):
            try:
                _sincronizar(registro, cid, respuesta)
            except Exception as exc:
                errores_journal.append(_error(exc))

        try:
            actual = _respuesta_valida(api.request(ruta, {'nested': 'true'}), oid, cid)
            sincronizar(actual)
            if actual['status'] in TERMINALES:
                item['estado'] = 'apertura_terminal_antes_de_pausa'
            elif not _es_apertura(actual):
                item['estado'] = 'apertura_no_confirmada_para_retirar'
            elif actual['status'] in ('pending_cancel', 'pending_replace'):
                item['estado'] = 'cancelacion_apertura_pendiente'
            else:
                item['cancelacion_solicitada'] = True
                try:
                    api.request(ruta, method='DELETE')
                except Exception as exc:
                    item['error_cancelacion'] = _error(exc)
                # Consultar incluso si DELETE fallo: un fill o una cancelacion
                # pueden haberse procesado antes de perderse la respuesta.
                actual = _respuesta_valida(api.request(ruta, {'nested': 'true'}), oid, cid)
                sincronizar(actual)
                item['estado'] = ('apertura_retirada_por_pausa' if actual['status'] == 'canceled' else
                                  'apertura_terminal_tras_pausa' if actual['status'] in TERMINALES else
                                  'cancelacion_apertura_pendiente' if actual['status'] == 'pending_cancel' else
                                  'cancelacion_apertura_incierta')
            item.update(estado_broker=actual['status'], filled_qty=actual.get('filled_qty', '0'),
                        fills_conservados=any(Decimal(str(p.get('filled_qty') or 0)) > 0
                                             for p in [actual, *(actual.get('legs') or [])]))
        except Exception as exc:
            item.update(estado='cancelacion_apertura_incierta' if item['cancelacion_solicitada'] else
                               'error_confirmar_apertura_pausada', error=_error(exc))
        if errores_journal:
            item['errores_journal'] = errores_journal
        resultados.append(item)
    return resultados
