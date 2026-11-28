"""Plan y seguimiento local compatibles con la primera entrega; sin broker."""
import math
import pandas as pd


def proponer(senales, presupuesto, max_trades, contratos, stop_pct):
    if presupuesto < 0 or max_trades < 0 or contratos < 1 or not 0 < stop_pct < 1:
        raise ValueError('Parametros de riesgo invalidos')
    resultado, usados = [], set()
    for senal in senales:
        f = dict(senal, proponer=False, cantidad=0, prima_total_usd=0.)
        ask, bid = float(f['ask']), float(f['bid'])
        if (f['lado'] == 'COMPRAR' and f['contrato'] not in usados and len(usados) < max_trades
                and math.isfinite(ask) and 0 < bid <= ask and bid > ask * (1-stop_pct)):
            qty = min(int(contratos), int(f['profundidad']), int(presupuesto // (100*ask)))
            if qty > 0:
                costo = qty * 100 * ask
                f.update(proponer=True, cantidad=qty, prima_total_usd=costo)
                presupuesto -= costo
                usados.add(f['contrato'])
        resultado.append(f)
    return pd.DataFrame(resultado, columns=list(dict.fromkeys(
        [k for f in resultado for k in f] + ['proponer', 'cantidad', 'prima_total_usd'])))


def disponible(registro, capital, max_trades):
    abiertas = registro[(registro.estado == 'ABIERTA') & (registro.lado == 'COMPRAR')]
    ocupados = set(abiertas.contrato)
    usado = (abiertas.cantidad * abiertas.precio_entrada * 100).sum()
    return max(0, capital-usado), max(0, max_trades-len(ocupados)), ocupados


def monitorear(registro, snapshot, stop_pct, maxage_minutes, ahora):
    ahora = pd.Timestamp(ahora)
    quotes = snapshot.copy()
    quotes['fecha_quote'] = pd.to_datetime(quotes.quote_timestamp, utc=True)
    quotes = quotes.sort_values('fecha_quote').drop_duplicates('contract_symbol', keep='last').set_index('contract_symbol')
    resultado = []
    for _, fila in registro[registro.estado == 'ABIERTA'].iterrows():
        r = dict(contrato=fila.contrato, estado='SIN_COTIZACION', pnl_bruto_usd=float('nan'))
        if fila.contrato in quotes.index:
            q = quotes.loc[fila.contrato]
            if q.fecha_quote.date() != ahora.date():
                r['estado'] = 'FECHAS_INCOMPATIBLES'
            elif not 0 <= (ahora-q.fecha_quote).total_seconds() <= maxage_minutes*60:
                r['estado'] = 'COTIZACION_ANTIGUA_O_FUTURA'
            elif math.isfinite(q.bid) and q.bid > 0 and fila.lado == 'COMPRAR':
                r.update(pnl_bruto_usd=(q.bid-fila.precio_entrada)*fila.cantidad*100,
                         estado='REVISAR_CIERRE_STOP' if q.bid <= fila.precio_entrada*(1-stop_pct) else 'VIGILANDO')
        resultado.append(r)
    return pd.DataFrame(resultado)
