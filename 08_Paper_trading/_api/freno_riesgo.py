"""Freno de aperturas PAPER: solo lecturas, nunca cancela ni cierra posiciones.

La pérdida máxima se calcula al payoff terminal, no al disparador del stop.
El wrapper debe invocarse inmediatamente antes de cada reserva/POST de apertura.
Las salidas y el rebalanceo de coberturas no pasan por este módulo.
"""
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo


PAUSA = Path(__file__).resolve().parents[1] / 'PAUSAR_ENTRADAS'
OCC = re.compile(r'([A-Z.]+)(\d{6})([CP])(\d{8})')
TERMINALES = {'filled', 'canceled', 'expired', 'rejected', 'replaced'}
ZERO = Decimal(0)


def _error(motivo):
    return ValueError('Freno de riesgo: ' + motivo)


def _numero(valor, nombre, *, positivo=False, firmado=False):
    if isinstance(valor, bool):
        raise _error(nombre + ' inválido')
    try:
        n = Decimal(str(valor))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise _error(nombre + ' ausente o inválido') from exc
    if not n.is_finite() or (not firmado and n < 0) or (positivo and n <= 0):
        raise _error(nombre + ' fuera de rango')
    return n


def _fraccion(cfg, nombre, defecto):
    if (cfg.get('usar_presupuesto_completo') is True and cfg.get(nombre, defecto) is None
            and nombre in ('riesgo_max_entrada_pct','riesgo_total_max_pct','riesgo_max_ticker_pct')):
        return Decimal('Infinity')
    n = _numero(cfg.get(nombre, defecto), nombre, positivo=True)
    if n >= 1:
        raise _error(nombre + ' debe estar entre cero y uno')
    return n


def _contrato(symbol):
    m = OCC.fullmatch(symbol) if isinstance(symbol, str) else None
    if not m:
        raise _error('contrato estándar no verificable')
    try:
        datetime.strptime(m[2], '%y%m%d')
    except ValueError as exc:
        raise _error('vencimiento OCC inválido') from exc
    strike = _numero(m[4], 'strike', positivo=True) / 1000
    return m[1], m[2], 'call' if m[3] == 'C' else 'put', strike


def _cantidad(valor):
    n = _numero(valor, 'cantidad', positivo=True)
    if n != n.to_integral_value():
        raise _error('cantidad de opciones no entera')
    return n


def _piso_payoff(strikes, signos, tipo):
    if tipo not in ('call', 'put') or not strikes or len(strikes) != len(signos):
        raise _error('patas del paquete inválidas')
    ks = [_numero(k, 'strike', positivo=True) for k in strikes]
    ns = [_numero(n, 'ratio', firmado=True) for n in signos]
    if any(n == 0 or n != n.to_integral_value() for n in ns):
        raise _error('ratios del paquete inválidos')
    if tipo == 'call' and sum(ns) < 0:
        raise _error('call short sin protección suficiente: pérdida no acotada')
    def payoff(spot):
        return sum((max(spot-k, ZERO) if tipo == 'call' else max(k-spot, ZERO))*n
                   for k, n in zip(ks, ns))
    return min(payoff(s) for s in [ZERO, *ks])


def perdida_maxima_long(precio, cantidad, comision='.65'):
    """Prima íntegra y comisión de ambos lados; no descuenta el stop."""
    p = _numero(precio, 'precio', positivo=True)
    q = _cantidad(cantidad)
    fee = _numero(comision, 'comisión')
    return q * (p * 100 + 2 * fee)


def perdida_maxima_paquete(strikes, signos, tipo, limite, cantidad, comision='.65'):
    """Límite firmado: débito positivo, crédito negativo; incluye dos comisiones."""
    piso = _piso_payoff(strikes, signos, tipo)
    limite = _numero(limite, 'límite del paquete', firmado=True)
    q = _cantidad(cantidad)
    fee = _numero(comision, 'comisión')
    contratos = sum(abs(_numero(n, 'ratio', firmado=True)) for n in signos)
    return q * (max(ZERO, (limite-piso)*100) + 2*fee*contratos)


def perdida_terminal_cartera(posiciones, comision='.65'):
    """Cota conservadora por ticker, vencimiento y tipo, sin netear vencimientos.

    Reconoce protección entre opciones estándar del mismo vencimiento/tipo.
    No atribuye valor protector a acciones contra calls ni a otros vencimientos.
    Reserva el mayor entre costo y valor de mercado: ganancias abiertas no
    reducen artificialmente el riesgo desde el equity actual. Si la fuente no
    proporciona market_value se usa el costo como fallback conservador histórico.
    Las acciones SHORT bloquean aperturas.
    """
    if not isinstance(posiciones, list):
        raise _error('posiciones ausentes o ilegibles')
    fee = _numero(comision, 'comisión')
    grupos = defaultdict(list)
    por_ticker = defaultdict(lambda: ZERO)
    vistos = set()
    for p in posiciones:
        if not isinstance(p, dict) or not isinstance(p.get('symbol'), str):
            raise _error('posición ilegible')
        s = p['symbol']
        if s in vistos:
            raise _error('posición duplicada en el broker')
        vistos.add(s)
        qty = _numero(p.get('qty'), 'cantidad de posición', firmado=True)
        if qty == 0:
            continue
        side = p.get('side')
        if side not in ('long', 'short') or (side == 'long' and qty < 0):
            raise _error('lado/cantidad de posición inconsistente')
        qty = abs(qty) * (1 if side == 'long' else -1)
        precio = _numero(p.get('avg_entry_price'), 'precio de posición')
        mercado = qty * precio * (100 if p.get('asset_class') == 'us_option' else 1)
        if p.get('market_value') is not None:
            mercado = _numero(p['market_value'], 'valor de mercado de posición', firmado=True)
            if (qty > 0 and mercado < 0) or (qty < 0 and mercado > 0):
                raise _error('valor de mercado y lado de posición inconsistentes')
        if p.get('asset_class') == 'us_option':
            _cantidad(abs(qty))
            ticker, venc, tipo, strike = _contrato(s)
            if p.get('multiplier') is not None and _numero(p['multiplier'], 'multiplicador') != 100:
                raise _error('opción no estándar')
            grupos[(ticker, venc, tipo)].append((strike, qty, precio, mercado))
        elif p.get('asset_class') == 'us_equity':
            if qty < 0:
                raise _error('acciones short sin pérdida máxima verificable')
            costo = max(precio * qty, mercado)
            if p.get('cost_basis') is not None:
                costo = max(costo, _numero(p['cost_basis'], 'costo de acciones'))
            por_ticker[s] += costo
        else:
            raise _error('clase de activo sin pérdida máxima verificable')
    for (ticker, _, tipo), patas in grupos.items():
        piso = _piso_payoff([p[0] for p in patas], [p[1] for p in patas], tipo)
        costo = sum(q*precio*100 for _, q, precio, _ in patas)
        mercado = sum(m for _, _, _, m in patas)
        contratos = sum(abs(q) for _, q, _, _ in patas)
        por_ticker[ticker] += max(ZERO, max(costo, mercado)-piso*100) + 2*fee*contratos
    return dict(total_usd=sum(por_ticker.values(), ZERO), por_ticker=dict(por_ticker))


def evaluar_limites(cuenta, posiciones, cfg, perdida_maxima_usd, *, ticker, feed, p_breakeven=None):
    """Decisión pura: datos incompletos o límites alcanzados impiden abrir."""
    if not isinstance(cuenta, dict):
        raise _error('cuenta ausente')
    if feed != 'opra' and not (feed == 'indicative' and cfg.get('permitir_entradas_indicative') is True):
        raise _error('nuevas entradas requieren feed OPRA')
    equity = _numero(cuenta.get('equity'), 'equity', positivo=True)
    anterior = _numero(cuenta.get('last_equity'), 'last_equity', positivo=True)
    diario = anterior * _fraccion(cfg, 'limite_perdida_diaria_pct', '.01')
    pnl = equity - anterior
    if -pnl >= diario:
        raise _error(f'pérdida diaria USD {-pnl} alcanza límite USD {diario}')
    entrada = _numero(perdida_maxima_usd, 'pérdida máxima de entrada')
    tope_entrada = equity * _fraccion(cfg, 'riesgo_max_entrada_pct', '.0025')
    tope_total = equity * _fraccion(cfg, 'riesgo_total_max_pct', '.01')
    tope_ticker = equity * _fraccion(cfg, 'riesgo_max_ticker_pct', '.005')
    if not isinstance(ticker, str) or not re.fullmatch(r'[A-Z.]+', ticker):
        raise _error('ticker de apertura ausente o inválido')
    if p_breakeven is not None:
        pbe = _numero(p_breakeven, 'pBE')
        if pbe > _fraccion(cfg, 'p_be_max_riesgo', '.65'):
            raise _error('pBE de la entrada supera el máximo de riesgo')
    cartera = perdida_terminal_cartera(posiciones, cfg.get('comision_opcion_contrato', '.65'))
    reserva = _numero(cfg.get('riesgo_reservado_preview_usd', 0), 'reserva virtual')
    reservas_ticker = cfg.get('riesgo_reservado_ticker_preview_usd', {})
    if not isinstance(reservas_ticker, dict):
        raise _error('reservas virtuales por ticker inválidas')
    reservas_ticker = {t: _numero(v, 'reserva virtual por ticker') for t, v in reservas_ticker.items()}
    # Una discrepancia no debe reducir la reserva global.
    reserva = max(reserva, sum(reservas_ticker.values(), ZERO))
    total = cartera['total_usd'] + reserva + entrada
    por_ticker = cartera['por_ticker'].get(ticker, ZERO) + reservas_ticker.get(ticker, ZERO) + entrada
    if entrada > tope_entrada:
        raise _error(f'pérdida máxima de entrada USD {entrada} excede USD {tope_entrada}')
    if total > tope_total:
        raise _error(f'pérdida máxima agregada USD {total} excede USD {tope_total}')
    if por_ticker > tope_ticker:
        raise _error(f'pérdida máxima de {ticker} USD {por_ticker} excede USD {tope_ticker}')
    return dict(equity=str(equity), pnl_diario_usd=str(pnl), limite_diario_usd=str(diario),
                perdida_maxima_entrada_usd=str(entrada), limite_entrada_usd=str(tope_entrada),
                perdida_maxima_cartera_usd=str(cartera['total_usd']),
                riesgo_total_proyectado_usd=str(total), limite_total_usd=str(tope_total),
                riesgo_ticker_proyectado_usd=str(por_ticker), limite_ticker_usd=str(tope_ticker))


def _fecha(valor):
    try:
        d = datetime.fromisoformat(str(valor).replace('Z', '+00:00'))
        if d.tzinfo is None:
            raise ValueError('fecha sin zona')
        return d
    except (ValueError, TypeError) as exc:
        raise _error('fecha de cierre ejecutado no verificable') from exc


def validar_reentrada_tras_stop(registro, simbolos=(), *, ticker=None, ahora=None):
    """Lee journal existente; bloquea mismo ticker durante el día bursátil NY.

    Incluye stops LONG, shorts garantizados y paquetes. Nunca crea tablas.
    Un cierre negativo de short garantizado también bloquea: el journal antiguo
    no conservaba sistemáticamente su motivo de stop.
    """
    now = ahora or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise _error('hora actual sin zona')
    dia = now.astimezone(ZoneInfo('America/New_York')).date()
    tickers = {_contrato(s)[0] for s in simbolos}
    if ticker:
        tickers.add(ticker)
    if not tickers:
        raise _error('ticker no verificable para reentrada')
    if registro is None or not hasattr(registro, 'db') or not getattr(registro, 'account', None):
        raise _error('journal no disponible para reentrada')
    try:
        tablas = {r[0] for r in registro.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'ordenes' not in tablas:
            raise _error('journal de órdenes ausente')
        detalles = {}
        if 'salidas_detalle' in tablas:
            detalles = {r[0]: json.loads(r[1]) for r in registro.db.execute(
                'SELECT client_id,datos FROM salidas_detalle WHERE cuenta=?', (registro.account,))}
        primas = defaultdict(list)
        for row in registro.db.execute('SELECT client_id,payload,respuesta FROM ordenes WHERE cuenta=? ORDER BY creado', (registro.account,)):
            cid, o, r = row[0], json.loads(row[1]), json.loads(row[2] or '{}')
            q = _numero(r.get('filled_qty') or 0, 'cantidad ejecutada')
            if not q:
                continue
            symbol = o.get('symbol')
            intent = o.get('position_intent')
            if intent == 'sell_to_open' and cid.startswith('fer-garant-'):
                primas[symbol].append(_numero(r.get('filled_avg_price'), 'prima ejecutada'))
            if intent not in ('sell_to_close', 'buy_to_close') or _contrato(symbol)[0] not in tickers:
                continue
            fecha = _fecha(r.get('filled_at'))
            if fecha > now:
                raise _error('cierre ejecutado con fecha futura')
            if fecha.astimezone(ZoneInfo('America/New_York')).date() != dia:
                continue
            motivo = detalles.get(cid, {}).get('motivo') or r.get('_motivo_cierre')
            if not motivo and not cid.startswith('fer-garant-'):
                raise _error('motivo del cierre de hoy no verificable para reentrada')
            stop = motivo in ('stop_loss', 'stop_short', 'stop_paquete')
            if intent == 'buy_to_close' and cid.startswith('fer-garant-'):
                precio = _numero(r.get('filled_avg_price'), 'precio de cierre')
                stop = stop or not primas[symbol] or precio > min(primas[symbol])
            if stop:
                raise _error('reentrada del ticker bloqueada por stop ejecutado hoy')
        if 'bf_ordenes' in tablas:
            if 'bf_paquetes' not in tablas:
                raise _error('journal de paquetes incompleto')
            for datos, respuesta in registro.db.execute('''SELECT p.datos,o.respuesta FROM bf_ordenes o
                    JOIN bf_paquetes p ON p.cuenta=o.cuenta AND p.id=o.paquete
                    WHERE o.cuenta=? AND o.clase='cierre' ''', (registro.account,)):
                p, r = json.loads(datos), json.loads(respuesta or '{}')
                if not _numero(r.get('filled_qty') or 0, 'cantidad ejecutada de paquete'):
                    continue
                if p.get('ticker') not in tickers or r.get('_motivo_cierre') != 'stop_paquete':
                    continue
                fecha = _fecha(r.get('filled_at'))
                if fecha > now:
                    raise _error('cierre de paquete con fecha futura')
                if fecha.astimezone(ZoneInfo('America/New_York')).date() == dia:
                    raise _error('reentrada del ticker bloqueada por stop de paquete hoy')
    except ValueError:
        raise
    except Exception as exc:
        raise _error('journal no verificable; reentrada bloqueada') from exc


def validar_ordenes_pendientes(ordenes):
    """Solo salidas inequívocas pueden convivir con una nueva apertura."""
    if not isinstance(ordenes, list) or len(ordenes) >= 500:
        raise _error('listado completo de órdenes pendientes no verificable')
    for o in ordenes:
        if not isinstance(o, dict):
            raise _error('orden pendiente ilegible')
        if o.get('status') in TERMINALES:
            continue
        patas = o.get('legs')
        hojas = patas if isinstance(patas, list) and patas else [o]
        if any(not isinstance(p, dict) or p.get('position_intent') not in ('sell_to_close', 'buy_to_close') for p in hojas):
            raise _error('apertura u orden desconocida pendiente; esperar conciliación')


def validar_apertura(api, registro, cfg, feed, perdida_maxima_usd, *, simbolos=(), ticker=None,
                     ahora=None, ruta_pausa=None, p_breakeven=None):
    """GET acotados de cuenta/posiciones/órdenes; ninguna mutación externa/local."""
    try:
        pausa = Path(ruta_pausa) if ruta_pausa is not None else PAUSA
        if pausa.exists():
            raise _error('aperturas pausadas por PAUSAR_ENTRADAS')
        contratos = [_contrato(s)[0] for s in simbolos]
        if ticker is None and len(set(contratos)) == 1:
            ticker = contratos[0]
        if contratos and any(t != ticker for t in contratos):
            raise _error('ticker de apertura inconsistente')
        validar_reentrada_tras_stop(registro, simbolos, ticker=ticker, ahora=ahora)
        # El feed se comprueba antes de cualquier petición de red.
        if feed != 'opra' and not (feed == 'indicative' and cfg.get('permitir_entradas_indicative') is True):
            raise _error('nuevas entradas requieren feed OPRA')
        cuenta = api.request('/v2/account')
        posiciones = api.request('/v2/positions')
        ordenes = api.request('/v2/orders', {'status': 'open', 'limit': 500, 'nested': 'true'})
        validar_ordenes_pendientes(ordenes)
        return evaluar_limites(cuenta, posiciones, cfg, perdida_maxima_usd,
                               ticker=ticker, feed=feed, p_breakeven=p_breakeven)
    except ValueError:
        raise
    except Exception as exc:
        raise _error('lectura de cuenta/riesgo falló; apertura bloqueada') from exc
