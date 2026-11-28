"""Circuito de datos, modelo, compras y seguimiento EXCLUSIVAMENTE PAPER.

Una corrida por defecto. --ciclos N repite con --intervalo segundos.
El presupuesto y el maximo de ordenes son diarios, persistentes y conservadores:
incluyen intentos rechazados/cancelados de apertura. Gestiona compras y cierres
LONG propios por stop/fecha. ventas_garantizadas gestiona shorts con colateral.
"""
import argparse
import csv
import hashlib
import json
import math
import os
import re
import runpy
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError
from uuid import uuid4
from instancia_paper import bloquear_instancia

from comprar_alpaca import Alpaca, BASE, edad, numero, preparar
from salidas_senales import exportar
from riesgo import liquidez, supervisar
from ordenes_abiertas import consultar_ordenes_abiertas,simbolos_abiertos,ids_ordenes
from reentradas import validar_reentrada

TERMINALES = {'filled', 'canceled', 'expired', 'rejected', 'replaced'}
STOP = BASE / 'DETENER_PAPER'

def ahora():
    return datetime.now(timezone.utc)

def guardar_json(path, value):
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False, default=str), encoding='utf-8')
    tmp.replace(path)

def guardar_csv(path, rows, columns):
    with path.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)

@contextmanager
def instancia_unica():
    """Conserva el mismo lock del arranque; BASE sigue siendo configurable."""
    with bloquear_instancia(BASE / '.paper.lock'):
        yield

class Registro:
    def __init__(self, path, account):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.account = account
        self.db.execute('''CREATE TABLE IF NOT EXISTS ordenes (
            cuenta TEXT, client_id TEXT, dia TEXT, costo TEXT, payload TEXT,
            estado TEXT, respuesta TEXT, creado TEXT,
            PRIMARY KEY(cuenta, client_id))''')
        self.db.execute('CREATE TABLE IF NOT EXISTS protecciones (cuenta TEXT, client_id TEXT, stop TEXT, cierre TEXT, PRIMARY KEY(cuenta,client_id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS atribucion_ordenes (cuenta TEXT, client_id TEXT, datos TEXT, PRIMARY KEY(cuenta,client_id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS politicas_salida (cuenta TEXT, client_id TEXT, datos TEXT, PRIMARY KEY(cuenta,client_id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS salidas_detalle (cuenta TEXT, client_id TEXT, datos TEXT, PRIMARY KEY(cuenta,client_id))')
        self.db.commit()

    def atribuir(self, cid, fila):
        """Metadatos locales: no se agregan campos ajenos al payload REST."""
        datos={k: fila.get(k) for k in ('modelo_precio','senal_generada_utc','quote_timestamp',
                'ticker','contrato','delta_ibt','arbol','margen_numerico','quote_ejecucion',
                'quote_ejecucion_consultada_utc','freno_riesgo','modelo_vol','version_modelo',
                'modelo_version','parametros_heston','fuente_precio','convencion_delta',
                'aproximacion_ejercicio','F','heston_carry_q','fuente_forward','fuente_tasa',
                'margen_modelo_precio','grupo_validacion')}
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO atribucion_ordenes VALUES (?,?,?)',
                            (self.account,cid,json.dumps(datos)))

    def atribuciones(self):
        return {r['client_id']:json.loads(r['datos']) for r in self.db.execute(
            'SELECT * FROM atribucion_ordenes WHERE cuenta=?',(self.account,))}

    def proteger(self, cid, stop, cierre):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO protecciones VALUES (?,?,?,?)',
                            (self.account,cid,str(stop),cierre))

    def protecciones(self):
        return {r['client_id']:dict(r) for r in self.db.execute('SELECT * FROM protecciones WHERE cuenta=?',(self.account,))}

    def guardar_politica(self, cid, politica):
        from politica_salida import leer_politica
        politica = leer_politica(politica)
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO politicas_salida VALUES (?,?,?)',
                            (self.account, cid, json.dumps(politica)))

    def politicas(self):
        return {r['client_id']: json.loads(r['datos']) for r in self.db.execute(
            'SELECT * FROM politicas_salida WHERE cuenta=?', (self.account,))}

    def filas(self):
        return [dict(r) for r in self.db.execute('SELECT * FROM ordenes WHERE cuenta=? ORDER BY creado', (self.account,))]

    def consumo(self, dia):
        rows = [r for r in self.filas() if r['dia'] == dia and json.loads(r['payload']).get('position_intent') not in ('sell_to_close','buy_to_close')]
        return sum((Decimal(r['costo']) for r in rows), Decimal(0)), len(rows)

    def reservar(self, orden, costo, presupuesto, maximo):
        dia = ahora().date().isoformat()
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            consumo, cantidad = self.consumo(dia)
            if ((presupuesto is not None and consumo+costo>presupuesto)
                    or (maximo is not None and cantidad>=maximo)):
                raise ValueError('Limite diario de primas/ordenes alcanzado')
            self.db.execute('INSERT INTO ordenes VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                            (self.account, orden['client_order_id'], dia, str(costo), json.dumps(orden),
                             'pendiente_reconciliar', '{}', ahora().isoformat()))

    def reservar_salida(self, orden, detalle=None):
        with self.db:
            self.db.execute('INSERT INTO ordenes VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                            (self.account, orden['client_order_id'], ahora().date().isoformat(), '0',
                             json.dumps(orden), 'pendiente_reconciliar', '{}', ahora().isoformat()))
            if detalle is not None:
                self.db.execute('INSERT INTO salidas_detalle VALUES (?,?,?)',
                    (self.account, orden['client_order_id'], json.dumps(detalle, default=str)))

    def actualizar(self, cid, response):
        with self.db:
            self.db.execute('UPDATE ordenes SET estado=?, respuesta=? WHERE cuenta=? AND client_id=?',
                            (response['status'], json.dumps(response), self.account, cid))

def validar_cuenta(api):
    c = api.request('/v2/account')
    if c.get('status') != 'ACTIVE' or any(c.get(k) for k in ('trading_blocked', 'account_blocked', 'trade_suspended_by_user')):
        raise ValueError('Cuenta paper inactiva o bloqueada')
    if int(c.get('options_trading_level') or 0) < 2:
        raise ValueError('Se requiere nivel de opciones >= 2')
    return c

def seguimiento(api, registro, cancelar=False, caducidad=None, permitir_cancelar=True):
    """Conserva pendientes sin caducidad local; cancela solo por pedido explicito.

    caducidad se acepta por compatibilidad y no dispara cancelaciones.
    """
    for row in registro.filas():
        if row['estado'] in TERMINALES:
            continue
        try:
            response = api.request('/v2/orders:by_client_order_id', {'client_order_id': row['client_id']})
        except HTTPError as exc:
            if exc.code == 404:
                # Puede ser un POST incierto. Se mantiene reservado y no se reenvia.
                continue
            raise
        registro.actualizar(row['client_id'], response)
        if permitir_cancelar and cancelar and response['status'] not in TERMINALES:
            try:
                api.request('/v2/orders/' + response['id'], method='DELETE')
            except HTTPError as exc:
                if exc.code != 422:  # puede haberse ejecutado justo antes de cancelar
                    raise
            response = api.request('/v2/orders:by_client_order_id', {'client_order_id': row['client_id']})
            registro.actualizar(row['client_id'], response)
    rows = []
    for row in registro.filas():
        order, response = json.loads(row['payload']), json.loads(row['respuesta'])
        rows.append({'client_order_id': row['client_id'], 'contrato': order['symbol'],
                     'estado': row['estado'], 'cantidad': order['qty'], 'limite': order['limit_price'],
                     'filled_qty': response.get('filled_qty', '0'),
                     'filled_avg_price': response.get('filled_avg_price'), 'creado': row['creado']})
    guardar_csv(BASE / 'seguimiento_paper.csv', rows,
                ['client_order_id', 'contrato', 'estado', 'cantidad', 'limite', 'filled_qty', 'filled_avg_price', 'creado'])
    return rows

def descargar(api, tickers, feed, destino, con_volumen=False, config=None):
    """Descarga cadena completa del rango; excluye quotes viejas de toda la superficie."""
    config = config or {}
    ref = ahora()
    trades = api.request('/v2/stocks/trades/latest', {'symbols': ','.join(tickers), 'feed': 'iex'}, data=True)['trades']
    rows, resumen = [], {}
    for ticker in tickers:
        stock = trades[ticker]
        if not 0 <= edad(stock['t'], ahora()) <= 1200:
            raise ValueError(f'{ticker}: precio del subyacente antiguo')
        spot = numero(stock['p'])
        params = {'feed': feed, 'limit': 1000, 'expiration_date_gte': (ref + timedelta(days=2)).date().isoformat(),
                  'expiration_date_lte': (ref + timedelta(days=int(365 * config.get('T_max', 90/365)))).date().isoformat(),
                  'strike_price_gte': str(spot * Decimal(str(config.get('moneyness_min', '.70')))), 'strike_price_lte': str(spot * Decimal(str(config.get('moneyness_max', '1.35'))))}
        chain, tokens = {}, set()
        while True:
            result = api.request('/v1beta1/options/snapshots/' + ticker, params, data=True)
            chain.update(result.get('snapshots', {}))
            token = result.get('next_page_token')
            if not token:
                break
            if token in tokens:
                raise ValueError('Token repetido al paginar la cadena')
            tokens.add(token)
            params['page_token'] = token
        guardar_json(destino / f'cadena_{ticker}.json', {'feed': feed, 'descargado': ahora(), 'snapshots': chain})
        validas = 0
        for symbol, snap in chain.items():
            m = re.fullmatch(re.escape(ticker) + r'(\d{6})([CP])(\d{8})', symbol)
            q = snap.get('latestQuote') or {}
            try:
                if not m or not 0 <= edad(q['t'], ahora()) <= (1200 if feed == 'indicative' else 900):
                    continue
                bid, ask = numero(q['bp']), numero(q['ap'])
                if bid > ask or numero(q['bs']) < 1 or numero(q['as']) < 1:
                    continue
                expiry = datetime.strptime(m[1], '%y%m%d').date().isoformat()
                if not params['expiration_date_gte'] <= expiry <= params['expiration_date_lte']:
                    continue
                rows.append({'contract_symbol': symbol, 'underlying': ticker, 'expiration_date': expiry,
                             'option_type': 'call' if m[2] == 'C' else 'put', 'strike': int(m[3]) / 1000,
                             'quote_timestamp': q['t'], 'bid': str(bid), 'ask': str(ask),
                             'bid_size': q['bs'], 'ask_size': q['as'], 'underlying_close': str(spot),
                             'underlying_timestamp': stock['t'], 'quote_date': ref.date().isoformat(), 'quote_age_days': 0,
                             'daily_volume': None,
                             'valuation_date': ref.date().isoformat(), 'source_feed': 'Alpaca ' + feed})
                validas += 1
            except (ValueError, KeyError, ArithmeticError):
                continue
        resumen[ticker] = {'descargadas': len(chain), 'frescas_validas': validas}
        print(f'{ticker}: {len(chain)} contratos descargados; {validas} quotes frescas validas.', flush=True)
    if not rows:
        raise ValueError('No hay datos recientes para calibrar')
    if con_volumen:
        symbols = [r['contract_symbol'] for r in rows]
        volumes = {}
        for start in range(0, len(symbols), 100):
            params = {'symbols': ','.join(symbols[start:start+100]), 'timeframe':'1Day',
                      'start':ref.date().isoformat(), 'limit':10000}
            tokens = set()
            while True:
                try:
                    result = api.request('/v1beta1/options/bars', params, data=True)
                except HTTPError as exc:
                    if exc.code != 403:
                        raise
                    print('Volumen no disponible por permisos; se excluye de ejecucion cuando es obligatorio.', flush=True)
                    break
                for symbol, bars in result.get('bars', {}).items():
                    current = [b for b in bars if b['t'][:10] == ref.date().isoformat()]
                    if current:
                        volumes[symbol] = sum(float(b['v']) for b in current)
                token = result.get('next_page_token')
                if not token:
                    break
                if token in tokens:
                    raise ValueError('Token repetido en barras de volumen')
                tokens.add(token)
                params['page_token'] = token
        for row in rows:
            row['daily_volume'] = volumes.get(row['contract_symbol'])
    guardar_csv(destino / 'snapshot_modelo.csv', rows, list(rows[0]))
    guardar_json(destino / 'datos_resumen.json', resumen)
    return rows

def recalibrar(rows, tickers, destino, configuracion=None):
    os.environ.setdefault('MPLBACKEND', 'Agg')
    model = runpy.run_path(str(BASE.parent / '04_Calibracion/modelo_binomial.py'))
    model_config = dict(model['CONFIG'])
    if configuracion:
        model_config.update(configuracion['modelo'])
    if not model['test_unitario'](verbose=False):
        raise ValueError('Fallo del test matematico del arbol')
    senales, informe = [], {}
    for ticker in tickers:
        datos = [r for r in rows if r['underlying'] == ticker]
        try:
            fecha_objetivo = datetime.fromisoformat(model_config['venc_objetivo']).date()
            if fecha_objetivo <= ahora().date():
                fecha_objetivo = (ahora() + timedelta(days=40)).date()
            objetivo = min({r['expiration_date'] for r in datos},
                           key=lambda d: abs((datetime.fromisoformat(d).date() - fecha_objetivo).days))
            cfg = dict(model_config, csv_snapshot=str(destino / 'snapshot_modelo.csv'),
                       dir_salida=str(destino), venc_objetivo=objetivo, graficar=False)
            print(f'Recalibrando {ticker}, vencimiento objetivo {objetivo}...', flush=True)
            result = model['procesar'](ticker, cfg, verbose=False)
            selected = result['tabla_N'].set_index('N').loc[result['N']]
            guardar_csv(destino / f'calidad_arbol_{ticker}.csv', result['tabla_N'].to_dict('records'),
                        list(result['tabla_N'].columns))
            if (not math.isfinite(float(selected['err_fwd'])) or selected['err_fwd'] > cfg['tol_forward']
                    or selected['ovr'] > cfg['max_override']):
                raise ValueError('Arbol fuera de tolerancias de calidad; se excluyen sus senales')
            oldest = min(r['quote_timestamp'] for r in datos)
            found = result['senales'].assign(ticker=ticker, modelo_cotizacion_mas_antigua=oldest).to_dict('records')
            for signal in found:
                signal['riesgo_aprobado'] = True  # Liquidez/modelo ya filtrados; limites basicos se revalidan abajo.
                signal['cantidad_plan'] = int(signal.get('profundidad', 0))
            senales.extend(found)
            informe[ticker] = {'estado': 'ok', 'senales': len(found), 'venc_objetivo': objetivo,
                               'N': result['N'], 'overrides_pct': float(selected['ovr']),
                               'err_forward': float(selected['err_fwd'])}
            print(f'{ticker}: {len(found)} senales; controles del arbol OK.', flush=True)
        except Exception as exc:
            informe[ticker] = {'estado': 'excluido', 'motivo': str(exc)}
            print(f'{ticker} excluido: {exc}', flush=True)
    exportar(senales, destino)
    guardar_json(destino / 'calibracion.json', informe)
    return senales

def reevaluar_pendientes(api,registro,senales,args):
    """Revisa entradas propias sin fills; solo cancela con modelo actual fiable.

    La confirmacion terminal precede cualquier nuevo intento. No toca cierres,
    coberturas, ordenes manuales ni entradas parcialmente ejecutadas.
    """
    cfg=getattr(args,'configuracion',{}).get('modelo',{})
    plazo=cfg.get('reevaluar_pendientes_segundos')
    if not plazo:return []
    filas={f['contrato']:f for f in senales};atribuciones=registro.atribuciones();out=[]
    for r in registro.filas():
        o=json.loads(r['payload']);resp=json.loads(r['respuesta']);f=filas.get(o.get('symbol'))
        if (o.get('position_intent')!='buy_to_open' or r['estado'] in TERMINALES or
            r['estado'] in ('pending_cancel','pending_replace') or
            atribuciones.get(r['client_id'],{}).get('modelo_precio') not in ('bs','heston') or not resp.get('id') or
            float(resp.get('filled_qty') or 0)!=0 or not f or not f.get('modelo_confiable')):continue
        # Un cambio de modelo en el arranque no reinterpreta una orden anterior.
        if f.get('modelo_precio') != atribuciones[r['client_id']]['modelo_precio']:continue
        now=ahora()
        if edad(r['creado'],now)<plazo:continue
        if not all(0<=edad(f.get(k,''),now)<=cfg.get('max_edad_modelo_segundos',1200)
                   for k in ('quote_timestamp','modelo_cotizacion_mas_antigua')):continue
        try:
            nuevo=None
            if f.get('lado')!='COMPRAR' or not f.get('riesgo_aprobado'):
                motivo='la entrada ya no pasa el modelo o el plan actual'
            else:
                contrato=api.request('/v2/options/contracts/'+o['symbol'])
                q=api.request('/v1beta1/options/quotes/latest',{'symbols':o['symbol'],'feed':args.feed},data=True)['quotes'][o['symbol']]
                # La quote puede actualizarse durante las consultas HTTP.
                try:nuevo,_=preparar(f,contrato,q,ahora(),int(o['qty']),args.feed,cfg)
                except ValueError:continue
                if numero(nuevo['limit_price'])<=numero(o['limit_price']):continue
                motivo='limite anterior por debajo del precio ejecutable actual'
            item=dict(contrato=o['symbol'],estado='propuesta_cancelar_entrada',motivo=motivo,
                      limite_anterior=o['limit_price'],limite_nuevo=nuevo.get('limit_price') if nuevo else None)
            out.append(item)
            if not args.enviar or STOP.exists():continue
            actual=api.request('/v2/orders:by_client_order_id',{'client_order_id':r['client_id']})
            registro.actualizar(r['client_id'],actual)
            if actual['status'] in TERMINALES or float(actual.get('filled_qty') or 0)!=0:
                item.update(estado='conservada_por_cambio_de_estado');continue
            registro.actualizar(r['client_id'],dict(actual,status='pending_cancel'))
            try:api.request('/v2/orders/'+actual['id'],method='DELETE')
            except HTTPError as exc:
                if exc.code!=422:raise
            confirmado=api.request('/v2/orders:by_client_order_id',{'client_order_id':r['client_id']})
            registro.actualizar(r['client_id'],confirmado)
            item.update(estado='entrada_ejecutada_durante_cancelacion' if float(confirmado.get('filled_qty') or 0)>0 else
                        'cancelada_para_reevaluar' if confirmado['status']=='canceled' else 'cancelacion_o_fill_pendiente',
                        estado_broker=confirmado['status'])
        except (ValueError,KeyError,HTTPError,TimeoutError,ConnectionError,OSError) as exc:
            out.append(dict(contrato=o['symbol'],estado='revision_pendiente_bloqueada',motivo=str(exc)))
    return out


def enviar_candidatas(api, registro, senales, args):
    from politica_cobertura import requiere_cobertura
    import freno_riesgo
    cfg_apertura = getattr(args, 'configuracion', {}).get('modelo', {})
    cuenta = validar_cuenta(api)
    cartera = api.request('/v2/positions')
    posiciones = {p['symbol'] for p in cartera}
    riesgo_disponible = Decimal('Infinity')
    if hasattr(args, 'configuracion'):
        cfg_riesgo = args.configuracion['modelo']
        # Prima completa de opciones existentes: no suponer que un stop acota
        # una perdida ni que posiciones manuales tienen proteccion.
        from butterfly import reserva_y_contratos
        _, opciones_en_paquetes, _ = reserva_y_contratos(registro)
        opciones = [p for p in cartera if p.get('asset_class') == 'us_option' and p['symbol'] not in opciones_en_paquetes]
        from ventas_garantizadas import propias, OCC, decimal
        ventas_propias=propias(registro)
        if any(p.get('side') != 'long' and (p.get('side')!='short' or
               ventas_propias.get(p['symbol'],0)!=abs(decimal(p['qty']))) for p in opciones):
            raise ValueError('Hay opciones short en la cuenta; revisar riesgo/garantias antes de nuevas compras')
        comprometido = sum(((numero(p['avg_entry_price']) * numero(p['qty']) * 100 if p.get('side')=='long'
                             else decimal(OCC.fullmatch(p['symbol'])[4])/1000*100*abs(decimal(p['qty'])))
                            for p in opciones), Decimal(0))
        abiertas = consultar_ordenes_abiertas(api)
        if len(abiertas) >= 500:
            raise ValueError('Demasiadas ordenes abiertas para verificar exposicion completa')
        simbolos_pendientes = set()
        for order in abiertas:
            simbolos_pendientes.update(s for s in simbolos_abiertos(order) if re.fullmatch(r'[A-Z.]+[0-9]{6}[CP][0-9]{8}',s))
            if not re.fullmatch(r'[A-Z.]+[0-9]{6}[CP][0-9]{8}', order.get('symbol') or ''):
                continue
            simbolos_pendientes.add(order['symbol'])
            if order.get('side') == 'buy':
                pendiente = Decimal(str(order['qty']))-Decimal(str(order.get('filled_qty') or 0))
                if pendiente > 0:
                    comprometido += pendiente * numero(order.get('limit_price')) * 100
        riesgo_disponible = Decimal('Infinity') if args.presupuesto is None else args.presupuesto-comprometido
    restante = max(Decimal(0), Decimal(cuenta['options_buying_power']) - Decimal(str(getattr(args, 'reserva_preview_usd', 0))))
    consumo, cantidad = registro.consumo(ahora().date().isoformat())
    restantes = float('inf') if args.max_ordenes is None else args.max_ordenes-cantidad
    if hasattr(args, 'configuracion') and args.max_ordenes is not None:
        restantes = min(restantes, args.max_ordenes - len({p['symbol'] for p in opciones} | simbolos_pendientes))
    presupuesto = Decimal('Infinity') if args.presupuesto is None else args.presupuesto-consumo
    decisiones = []
    tickers_reservados=set()
    reserva_acciones=0.
    # Un envio incierto bloquea nuevas compras hasta reconciliar, tambien tras reiniciar.
    if any(r['estado'] == 'pendiente_reconciliar' for r in registro.filas()):
        raise ValueError('Existe un intento pendiente de reconciliar; no se enviaran nuevas compras')
    for fila in sorted((f for f in senales if f.get('lado')=='COMPRAR'), key=lambda f: float(f['edge']), reverse=True):
        if fila['lado'] != 'COMPRAR' or restantes <= 0 or STOP.exists():
            continue
        simbolo = fila['contrato']
        reserva_nueva=0.
        oi_verificado=None
        try:
            if cfg_apertura.get('permitir_entradas_modelo', True) is False:
                raise ValueError('Entradas del modelo pausadas hasta validar señales y ejecución')
            if cfg_apertura.get('freno_riesgo_activo', False) and freno_riesgo.PAUSA.exists():
                raise ValueError('Aperturas pausadas por PAUSAR_ENTRADAS')
            validar_reentrada(registro,[simbolo],args.configuracion['modelo'] if hasattr(args,'configuracion') else {},ahora())
            if fila.get('source_feed') != 'Alpaca ' + args.feed or not fila.get('modelo_cotizacion_mas_antigua'):
                raise ValueError('Falta trazabilidad del feed/superficie')
            if simbolo in posiciones:
                raise ValueError('Posicion existente')
            neto_propio=0.
            for r in registro.filas():
                o=json.loads(r['payload'])
                if o.get('symbol')!=simbolo:continue
                signo=1 if o.get('position_intent')=='buy_to_open' else -1 if o.get('position_intent')=='sell_to_close' else 0
                neto_propio+=signo*float(json.loads(r['respuesta']).get('filled_qty') or 0)
            if neto_propio>0:raise ValueError('Posicion propia ejecutada; esperar cierre y conciliacion')
            if any(r['estado'] not in TERMINALES and json.loads(r['payload']).get('symbol')==simbolo for r in registro.filas()):
                raise ValueError('Orden del contrato pendiente de finalizar o reconciliar')
            coincidencias=consultar_ordenes_abiertas(api,simbolo)
            if coincidencias:
                raise ValueError(f'Orden abierta existente para {simbolo} (id: {ids_ordenes(coincidencias)})')
            contrato = api.request('/v2/options/contracts/' + simbolo)
            quotes = api.request('/v1beta1/options/quotes/latest', {'symbols': simbolo, 'feed': args.feed}, data=True)
            qactual=quotes['quotes'][simbolo]
            quote_ejecucion = dict(qactual)
            quote_consultada = ahora().isoformat()
            capacidad_liquida=int(min(numero(qactual['as']),numero(qactual.get('bs',qactual['as']))))
            cantidad_orden = capacidad_liquida if args.cantidad is None else args.cantidad
            if args.cantidad is None:
                capacidad_fondos=int(min(presupuesto,restante,riesgo_disponible)/(numero(qactual['ap'])*100))
                cantidad_orden=min(cantidad_orden,capacidad_liquida,capacidad_fondos)
            if cantidad_orden<1:
                raise ValueError('Sin fondos/liquidez para un contrato completo')
            if hasattr(args, 'configuracion'):
                cfg = args.configuracion
                if not fila.get('riesgo_aprobado'):
                    raise ValueError('Plan de riesgo: ' + str(fila.get('motivo_plan') or 'no aprobado'))
                cantidad_orden = min(cantidad_orden, int(fila.get('cantidad_plan', 0)))
                if cantidad_orden < 1:
                    raise ValueError('Plan de riesgo: no permite un contrato completo')
                oi_verificado=liquidez(contrato, quotes['quotes'][simbolo], ahora(), cantidad_orden, cfg['modelo'], cfg['paper'])
            orden, costo = preparar(fila, contrato, quotes['quotes'][simbolo], ahora(), cantidad_orden, args.feed,
                                   getattr(args, 'configuracion', {}).get('modelo'))
            politica = None
            if hasattr(args, 'configuracion') and cfg_riesgo.get('politica_salida_unificada'):
                from politica_salida import construir_politica_long
                politica = construir_politica_long(orden['limit_price'], qactual['bp'], qactual['ap'],
                    fila['arbol'], dict(cfg_riesgo, margen_modelo_precio=fila.get('margen_modelo_precio', 0),
                                        ppind=contrato.get('ppind')),
                    stop_plan=fila.get('stop_loss_plan'))
                if Decimal(politica['p_breakeven_neto']) > Decimal(str(cfg_riesgo['p_be_max'])):
                    raise ValueError('Plan de riesgo: pBE neto ya supera el máximo tras recotizar')
            if hasattr(args, 'configuracion'):
                riesgo_trade = costo * Decimal(str(cfg_riesgo['stop_pct_long']))
                stop_inicial = Decimal(orden['limit_price']) * (1-Decimal(str(cfg_riesgo['stop_pct_long'])))
                if fila.get('stop_loss_plan') is not None:
                    stop_inicial = max(stop_inicial, numero(fila['stop_loss_plan']))
                if cfg_riesgo.get('cerrar_por_perdida',True) and numero(quotes['quotes'][simbolo]['bp']) <= stop_inicial:
                    raise ValueError('Stop porcentual dentro del spread actual; revisar stop/liquidez')
                if costo > riesgo_disponible:
                    raise ValueError('Excede limite de riesgo por trade o prima global comprometida')
            if costo > min(presupuesto, restante):
                raise ValueError('Excede el presupuesto restante')
            if not api.request('/v2/clock')['is_open']:
                raise ValueError('Mercado cerrado')
            cubrir_entrada=bool(hasattr(args,'configuracion') and args.configuracion['modelo'].get('enviar_cobertura')
                                and requiere_cobertura(fila,args.configuracion['modelo']))
            if cubrir_entrada:
                from cobertura import validar_entrada
                if fila['ticker'] in tickers_reservados:
                    raise ValueError('Cobertura: ticker ya reservado en este ciclo')
                validacion=validar_entrada(api,fila,cantidad_orden,costo,args.configuracion['modelo'],
                    registro=registro,ajustar_cantidad=args.cantidad is None,reserva_previa=reserva_acciones)
                if validacion['cantidad']!=cantidad_orden:
                    cantidad_orden=validacion['cantidad']
                    orden,costo=preparar(fila,contrato,qactual,ahora(),cantidad_orden,args.feed,args.configuracion['modelo'])
                reserva_nueva=validacion['nocional_incremental']
            # Cada evaluacion aprobada es un intento nuevo. El id se fija
            # despues de cualquier ajuste de cantidad y se guarda antes del POST.
            orden=dict(orden,client_order_id='fer-'+str(fila.get('modelo_precio') or 'opt')+'-'+uuid4().hex)
            try:
                api.request('/v2/orders:by_client_order_id', {'client_order_id': orden['client_order_id']})
            except HTTPError as exc:
                if exc.code != 404:raise
            else:
                raise ValueError('Identificador de intento ya existente en Alpaca')
            guard = None
            perdida_maxima = freno_riesgo.perdida_maxima_long(orden['limit_price'], orden['qty'],
                cfg_apertura.get('comision_opcion_contrato', '.65')) + Decimal(str(max(0, reserva_nueva)))
            if cfg_apertura.get('freno_riesgo_activo', False):
                cfg_guard = dict(cfg_apertura,
                    riesgo_reservado_preview_usd=getattr(args, 'riesgo_reservado_preview_usd', 0),
                    riesgo_reservado_ticker_preview_usd=getattr(args, 'riesgo_reservado_ticker_preview_usd', {}))
                guard = freno_riesgo.validar_apertura(api, registro, cfg_guard, args.feed, perdida_maxima,
                    simbolos=[simbolo], ticker=fila.get('ticker'), ahora=ahora(),
                    p_breakeven=politica.get('p_breakeven_neto') if politica else fila.get('p_breakeven_neto'))
                if not 0 <= edad(qactual['t'], ahora()) <= cfg_apertura.get('max_edad_quote_entrada', 60):
                    raise ValueError('Quote de entrada antigua después de verificar el freno de riesgo')
            decision = {'contrato': simbolo, 'prima_maxima': str(costo), 'orden': orden, 'feed': args.feed,'oi_verificado':oi_verificado,
                        'cobertura_acciones_habilitada':cubrir_entrada,'reserva_cobertura_usd':str(reserva_nueva),
                        'quote_ejecucion':quote_ejecucion,'quote_ejecucion_consultada_utc':quote_consultada,
                        'perdida_maxima_usd':str(perdida_maxima),'freno_riesgo':guard}
            if args.enviar:
                if STOP.exists() or (cfg_apertura.get('freno_riesgo_activo', False) and freno_riesgo.PAUSA.exists()):
                    raise ValueError('Detencion solicitada antes de enviar')
                registro.reservar(orden, costo, args.presupuesto, args.max_ordenes)
                registro.atribuir(orden['client_order_id'], dict(fila, quote_ejecucion=quote_ejecucion,
                    quote_ejecucion_consultada_utc=quote_consultada, freno_riesgo=guard))
                if fila.get('stop_loss_plan') is not None:
                    registro.proteger(orden['client_order_id'],fila['stop_loss_plan'],fila.get('cerrar_antes_de'))
                if politica is not None:
                    registro.proteger(orden['client_order_id'], politica['stop_loss'], fila.get('cerrar_antes_de'))
                    registro.guardar_politica(orden['client_order_id'], politica)
                if STOP.exists() or (cfg_apertura.get('freno_riesgo_activo', False) and freno_riesgo.PAUSA.exists()):
                    registro.actualizar(orden['client_order_id'], dict(status='rejected', filled_qty='0',
                        motivo='No enviada: pausa detectada antes del POST'))
                    raise ValueError('Aperturas pausadas antes del POST')
                if cfg_apertura.get('freno_riesgo_activo', False) and not 0 <= edad(qactual['t'], ahora()) <= cfg_apertura.get('max_edad_quote_entrada', 60):
                    registro.actualizar(orden['client_order_id'], dict(status='rejected', filled_qty='0',
                        motivo='No enviada: quote vencida antes del POST'))
                    raise ValueError('Quote de entrada antigua antes del POST')
                try:
                    response = api.request('/v2/orders', payload=orden)
                except HTTPError as exc:
                    if exc.code in (400, 401, 403, 422):
                        registro.actualizar(orden['client_order_id'], {'status': 'rejected', 'http_code': exc.code})
                    if exc.code in (400,422):
                        decision.update(estado='rejected',motivo=f'Alpaca rechazo el intento (HTTP {exc.code}): {exc.reason}')
                        decisiones.append(decision)
                        print(json.dumps(decision),flush=True)
                        presupuesto-=costo
                        restantes-=1
                        continue
                    raise  # nunca repetir POST automaticamente
                except (ValueError, KeyError) as exc:
                    raise RuntimeError('Respuesta del POST ilegible; reconciliar antes de continuar') from exc
                if not isinstance(response, dict) or not response.get('id') or not response.get('status'):
                    raise RuntimeError('Respuesta del POST incompleta; reconciliar antes de continuar')
                registro.actualizar(orden['client_order_id'], response)
                decision.update(estado=response['status'], id=response['id'])
            else:
                decision['estado'] = 'vista_previa'
                if cfg_apertura.get('freno_riesgo_activo', False):
                    args.riesgo_reservado_preview_usd = Decimal(str(getattr(args, 'riesgo_reservado_preview_usd', 0))) + perdida_maxima
                    reservas = dict(getattr(args, 'riesgo_reservado_ticker_preview_usd', {}))
                    ticker = fila.get('ticker') or freno_riesgo._contrato(simbolo)[0]
                    reservas[ticker] = str(Decimal(str(reservas.get(ticker, 0))) + perdida_maxima)
                    args.riesgo_reservado_ticker_preview_usd = reservas
            decisiones.append(decision)
            print(json.dumps(decision), flush=True)
            restante -= costo
            riesgo_disponible -= costo
            presupuesto -= costo
            restantes -= 1
            posiciones.add(simbolo)
            reserva_acciones+=reserva_nueva
            if cubrir_entrada:
                tickers_reservados.add(fila['ticker'])
        except (ValueError, KeyError, ArithmeticError) as exc:
            decisiones.append({'contrato': simbolo, 'estado': 'omitida', 'motivo': str(exc)})
            print(f'OMITIDA {simbolo}: {exc}', flush=True)
    return decisiones

def esperar_seguimiento(api, registro, args):
    fin = time.monotonic() + args.seguimiento_segundos
    while True:
        rows = seguimiento(api, registro, permitir_cancelar=False)
        if hasattr(args, 'configuracion') and not STOP.exists():
            decisiones = supervisar(api, registro, args.configuracion['modelo'], args.feed, ahora(), args.enviar)
            guardar_json(BASE / 'estado_riesgo.json', {'fecha':ahora(), 'enviar':args.enviar, 'posiciones':decisiones})
        if all(r['estado'] in TERMINALES for r in rows) or time.monotonic() >= fin:
            return rows
        time.sleep(min(5, max(0, fin - time.monotonic())))
