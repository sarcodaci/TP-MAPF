"""Auditoria offline de snapshots y fills del bot. No consulta ni opera Alpaca."""
import argparse
from collections import defaultdict, deque
from datetime import datetime, timezone
import json
import hashlib
import math
from pathlib import Path
import sqlite3

import pandas as pd
from correcciones_modelo import ajustar_spreads

BASE = Path(__file__).resolve().parent


def pnl_fifo(ordenes, multiplicador):
    """P&L bruto realizado por lote de apertura; posiciones abiertas sin valorar.

    Una orden aporta su fill acumulado una sola vez. Comisiones, dividendos,
    prestamos y asignaciones no se infieren de las respuestas de ordenes.
    """
    lotes = defaultdict(deque)
    realizados = []
    vistos = set()
    for cid, orden, respuesta in ordenes:
        if cid in vistos:
            raise ValueError('client_order_id duplicado')
        vistos.add(cid)
        qty = float(respuesta.get('filled_qty') or 0)
        if qty == 0:
            continue
        precio = float(respuesta['filled_avg_price'])
        if not (math.isfinite(qty) and math.isfinite(precio) and qty > 0 and precio > 0):
            raise ValueError('Fill invalido')
        signo = 1 if orden['side'] == 'buy' else -1
        cola = lotes[orden['symbol']]
        while qty > 1e-9 and cola and cola[0]['signo'] != signo:
            lote = cola[0]
            cerrado = min(qty, lote['cantidad'])
            realizados.append(dict(symbol=orden['symbol'], client_order_id_entrada=lote['cid'],
                client_order_id_salida=cid, cantidad=cerrado,
                pnl_bruto_realizado=(precio-lote['precio'])*lote['signo']*cerrado*multiplicador))
            qty -= cerrado
            lote['cantidad'] -= cerrado
            if lote['cantidad'] < 1e-9:
                cola.popleft()
        if qty > 1e-9:
            cola.append(dict(cid=cid, cantidad=qty, precio=precio, signo=signo))
    abiertos = [dict(symbol=s, client_order_id=l['cid'], cantidad_firmada=l['signo']*l['cantidad'],
                     precio_entrada=l['precio'], estado='pendiente_reconciliar_y_valorar')
                for s, cola in lotes.items() for l in cola]
    return pd.DataFrame(realizados, columns=['symbol','client_order_id_entrada','client_order_id_salida',
                                           'cantidad','pnl_bruto_realizado']), pd.DataFrame(abiertos)


def leer_journal(ruta, cuenta=None):
    if not ruta.exists():
        return None, {}
    db = sqlite3.connect(ruta.resolve().as_uri()+'?mode=ro', uri=True)
    try:
        tablas = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        cuentas = {r[0] for tabla in ('ordenes','hedge_ordenes') if tabla in tablas
                   for r in db.execute('SELECT DISTINCT cuenta FROM '+tabla)}
        if cuenta is None:
            if len(cuentas) != 1:
                raise ValueError('Journal con cero o varias cuentas: indicar --cuenta')
            cuenta = next(iter(cuentas))
        if cuenta not in cuentas and cuenta is not None:
            cuenta = hashlib.sha256(cuenta.encode()).hexdigest()[:16]
        if cuenta not in cuentas:
            raise ValueError('Cuenta sin registros locales')
        salida = {}
        for tabla, id_col, mult, pata in [('ordenes','client_id',100,'opcion'),('hedge_ordenes','cid',1,'hedge')]:
            filas = [] if tabla not in tablas else db.execute(
                f'SELECT {id_col},payload,respuesta FROM {tabla} WHERE cuenta=?', (cuenta,)).fetchall()
            ordenes = [(cid,json.loads(p),json.loads(r)) for cid,p,r in filas if cid.startswith('fer-')]
            # Ordenar por ejecucion; nunca por UUID ni fecha de creacion local.
            ordenes.sort(key=lambda o: o[2].get('filled_at') or o[2].get('updated_at') or '')
            realizados, abiertos = pnl_fifo(ordenes, mult)
            salida[pata] = (realizados, abiertos)
        return cuenta, salida
    finally:
        db.close()


def ventas_hipoteticas(senales, fotos):
    """Escenario short de una opcion, entrada posterior y recompra >=24 horas.

    Solo comparacion direccional; no supone habilitacion short, hedge ni margen.
    Ventana entrada 20 minutos, salida 24-72 horas. No usa payoff inventado.
    """
    columnas = ['contrato','fecha_senal','estado','fecha_entrada','fecha_salida','entrada_bid','salida_ask','pnl_opcion_hipotetico_usd']
    if senales.empty:
        return pd.DataFrame(columns=columnas)
    fotos = fotos.copy()
    fotos['fecha'] = pd.to_datetime(fotos.quote_timestamp, utc=True, format='ISO8601')
    fotos = fotos[(fotos.bid > 0) & (fotos.ask >= fotos.bid)].sort_values('fecha')
    grupos = {c:g for c,g in fotos.groupby('contract_symbol')}
    s = senales[senales.lado == 'VENDER'].copy()
    s['fecha'] = pd.to_datetime(s.quote_timestamp, utc=True, format='ISO8601')
    if 'disponible_desde' not in s:
        raise ValueError('Falta timestamp de disponibilidad de la senal')
    disponible = pd.to_datetime(s.disponible_desde, utc=True, format='ISO8601')
    s['fecha'] = pd.concat([s.fecha, disponible], axis=1).max(axis=1)
    s['dia'] = s.fecha.dt.date
    # Una senal por contrato/dia, sin elegir retrospectivamente el mejor precio.
    s = s.sort_values('fecha').drop_duplicates(['contrato','dia'])
    out = []
    for f in s.itertuples():
        r = dict(contrato=f.contrato,fecha_senal=f.fecha.isoformat(),estado='sin_entrada_posterior')
        g = grupos.get(f.contrato)
        if g is not None:
            entrada = g[(g.fecha > f.fecha) & (g.fecha <= f.fecha+pd.Timedelta(minutes=20))]
            if not entrada.empty:
                e = entrada.iloc[0]
                r.update(entrada_bid=e.bid, fecha_entrada=e.fecha.isoformat(), estado='sin_salida_observada')
                salida = g[(g.fecha >= e.fecha+pd.Timedelta(hours=24)) & (g.fecha <= e.fecha+pd.Timedelta(hours=72))]
                if not salida.empty:
                    a = salida.iloc[0]
                    r.update(estado='escenario_observado',salida_ask=a.ask,fecha_salida=a.fecha.isoformat(),
                             pnl_opcion_hipotetico_usd=100*(e.bid-a.ask)-2*.65)
        out.append(r)
    return pd.DataFrame(out, columns=columnas)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--cuenta', help='ID de cuenta Alpaca o hash de 16 caracteres del journal')
    p.add_argument('--corte', default=datetime.now(timezone.utc).date().isoformat())
    args = p.parse_args(argv)
    destino = BASE/'Parte_2'/'revision_profesor'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    detalle = destino/'detalle'
    detalle.mkdir(parents=True)
    archivos = sorted((BASE/'08_Paper_trading').rglob('snapshot_modelo.csv'))
    fotos, fuentes, errores = [], [], []
    for ruta in archivos:
        try:
            f = pd.read_csv(ruta)
            requeridas = {'contract_symbol','quote_timestamp','quote_date','bid','ask','strike','underlying_close','expiration_date','option_type'}
            if not requeridas.issubset(f.columns):
                raise ValueError('Faltan columnas de snapshot')
            fotos.append(f)
            fuentes.append(dict(archivo=str(ruta.relative_to(BASE)),filas=len(f)))
        except (ValueError, pd.errors.EmptyDataError) as exc:
            errores.append(dict(archivo=str(ruta), error=str(exc)))
    if not fotos:
        raise ValueError('No hay snapshots compatibles')
    fotos = pd.concat(fotos, ignore_index=True).drop_duplicates(['contract_symbol','quote_timestamp'])
    tabla = ajustar_spreads(fotos,args.corte)
    tabla.to_csv(detalle/'spreads_historicos.csv',index=False)
    pd.DataFrame(fuentes).to_csv(detalle/'fuentes.csv',index=False)
    senales = []
    for ruta in sorted((BASE/'08_Paper_trading').rglob('senales.csv')):
        try:
            s = pd.read_csv(ruta)
            if {'contrato','lado','quote_timestamp'}.issubset(s.columns):
                # Sin timestamp persistido, mtime es una cota conservadora:
                # copiar/modificar un archivo puede retrasar su disponibilidad.
                # Nunca usar la quote vieja como fecha de generacion del modelo.
                limite = pd.Timestamp(ruta.stat().st_mtime, unit='s', tz='UTC').isoformat()
                s['disponible_desde'] = s['senal_generada_utc'].fillna(limite) if 'senal_generada_utc' in s else limite
                senales.append(s)
        except pd.errors.EmptyDataError:
            pass
    hipoteticas = ventas_hipoteticas(pd.concat(senales, ignore_index=True) if senales else pd.DataFrame(), fotos)
    hipoteticas.to_csv(detalle/'ventas_hipoteticas.csv',index=False)
    cuenta, patas = leer_journal(BASE/'08_Paper_trading'/'paper_ordenes.sqlite3', args.cuenta)
    lineas = ['REVISION DEL MODELO', f'Snapshots: {len(fuentes)} | Fechas disponibles: {fotos.quote_date.nunique()}',
              f'Spreads: {len(tabla)} grupos; calibracion estrictamente anterior a {args.corte}.',
              f'Ventas hipoteticas: {len(hipoteticas)} senales; {(hipoteticas.estado == "escenario_observado").sum()} con entrada y salida observadas.',
              f'Cuenta del journal: {cuenta or "sin journal"}. Solo identificadores fer-.']
    for pata, (realizados, abiertos) in patas.items():
        realizados.to_csv(detalle/f'pnl_{pata}_realizado.csv',index=False)
        abiertos.to_csv(detalle/f'{pata}_pendiente.csv',index=False)
        lineas.append(f'{pata}: {len(realizados)} cierres registrados, P&L bruto USD {realizados.pnl_bruto_realizado.sum():.2f}; {len(abiertos)} lotes sin reconciliar/valorar.')
    lineas += ['P&L local incompleto: no incluye asignaciones, dividendos, intereses ni comisiones reales.',
               'Senales antiguas sin fecha de generacion: disponibilidad conservadora segun mtime del archivo.',
               'FIFO por orden acumulada; fills parciales intercalados requieren historial de actividades.',
               'Hedge agregado por ticker; no atribuirlo a una senal individual sin registro de asignacion.',
               'IS/OOS: requiere al menos 10 fechas y bid/ask de acciones para cobertura; no se inventa una nueva grilla.',
               f'Detalle: {detalle}']
    (detalle/'errores_lectura.json').write_text(json.dumps(errores,indent=2),encoding='utf-8')
    texto = '\n'.join(lineas)+'\n'
    (destino/'RESUMEN.txt').write_text(texto,encoding='utf-8')
    (BASE/'Resultados').mkdir(exist_ok=True)
    (BASE/'Resultados'/'correcciones_profesor.txt').write_text(texto,encoding='utf-8')
    print(texto)
    return destino


if __name__ == '__main__':
    main()
