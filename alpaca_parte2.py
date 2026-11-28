"""Adaptador PAPER de parte 2: descarga actual -> modelo -> plan -> ejecutor.

Reutiliza el journal y los stops anteriores. Las claves se resuelven con
descargar_datos.headers_alpaca (entorno Windows o archivo local ya soportado).
Los precios BS/Heston europeos aproximan contratos americanos; se etiquetan.
No ejecuta Monte Carlo para decidir una orden. No usa snapshots viejos como
respaldo cuando falla una descarga. No ofrece endpoint de dinero real.
"""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from functools import lru_cache
import importlib.util
import json

import numpy as np
import pandas as pd
import ibt_mapf_parte2 as p2

_AQUI = Path(__file__).resolve().parent


@lru_cache(maxsize=1)
def cargar_api():
    """Carga el modulo existente desde su ruta real, sin el prefijo viejo TP_MAPF."""
    import descargar_datos as datos
    ruta = _AQUI / '08_Paper_trading' / 'api_alpaca.py'
    spec = importlib.util.spec_from_file_location('api_alpaca_parte2', ruta)
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)

    class ClienteCompartido(api.ClientePaper):
        def __init__(self, enviar=False):
            self.base = 'https://paper-api.alpaca.markets'
            self.enviar = enviar
            self.headers = dict(datos.headers_alpaca(), **{'Content-Type': 'application/json'})

    api.ClientePaper = ClienteCompartido
    return api


def validar_foto(rows, cfg, feed, ahora=None):
    """Toda la superficie debe provenir de quotes actuales de la misma sesion."""
    ahora = pd.Timestamp(ahora if ahora is not None else datetime.now(timezone.utc))
    if ahora.tzinfo is None:
        raise ValueError('ahora debe incluir zona horaria')
    if feed not in ('indicative', 'opra'):
        raise ValueError('Feed desconocido')
    df = pd.DataFrame(rows)
    requeridas = {'contract_symbol', 'underlying', 'expiration_date', 'quote_timestamp',
                  'quote_date', 'underlying_price_date', 'underlying_timestamp', 'source_feed'}
    if df.empty or not requeridas.issubset(df.columns):
        raise ValueError('Descarga vacia o sin columnas de trazabilidad')
    if not set(cfg['tickers']).issubset(set(df.underlying)):
        raise ValueError('La descarga no contiene todos los tickers solicitados')
    ts = pd.to_datetime(df.quote_timestamp, utc=True, errors='raise')
    spot_ts = pd.to_datetime(df.underlying_timestamp, utc=True, errors='raise')
    limite = 1200 if feed == 'indicative' else 60
    edad = (ahora - ts).dt.total_seconds()
    if not edad.between(0, limite).all():
        raise ValueError('Hay quotes antiguas o futuras en la descarga')
    if not (ahora - spot_ts).dt.total_seconds().between(0, limite).all():
        raise ValueError('Hay precios del subyacente antiguos o futuros')
    if not (ts - spot_ts).dt.total_seconds().abs().le(limite).all():
        raise ValueError('Desfase excesivo entre quotes y subyacente')
    hoy = ahora.tz_convert('America/New_York').date().isoformat()
    for fechas in (df.quote_date, df.underlying_price_date, ts.dt.tz_convert('America/New_York'),
                   spot_ts.dt.tz_convert('America/New_York')):
        if not (pd.to_datetime(fechas).dt.strftime('%Y-%m-%d') == hoy).all():
            raise ValueError('Quotes y subyacentes deben corresponder a la sesion actual')
    if not (df.source_feed == 'Alpaca ' + feed).all():
        raise ValueError('Feed de descarga no coincide con el solicitado')
    if df.duplicated(['underlying', 'contract_symbol']).any():
        raise ValueError('Contratos duplicados en la descarga')
    return df, hoy


def elegir_vencimiento(df, cfg, fecha_ref):
    """Vencimiento comun observado, cercano a 40 dias; no inventa una fecha."""
    fecha = pd.Timestamp(fecha_ref)
    comunes = None
    for ticker in cfg['tickers']:
        fechas = pd.to_datetime(df.loc[df.underlying == ticker, 'expiration_date'], errors='raise')
        dias = (fechas - fecha).dt.days
        candidatas = set(fechas[(dias > cfg['dias_min_venc']) & (dias <= cfg['T_max'] * 365)])
        if cfg.get('vencimiento_minimo'):
            candidatas = {f for f in candidatas if f >= pd.Timestamp(cfg['vencimiento_minimo'])}
        comunes = candidatas if comunes is None else comunes & candidatas
    if not comunes:
        raise ValueError('No hay vencimiento comun con vida y datos suficientes')
    if cfg.get('vencimiento_paper_fijo'):
        venc = pd.Timestamp(cfg['vencimiento_paper_fijo'])
        if venc not in comunes:
            raise ValueError('Vencimiento solicitado ausente o dentro del stop temporal')
    else:
        objetivo = fecha + pd.Timedelta(days=cfg.get('horizonte_paper_dias', 40))
        venc = min(comunes, key=lambda f: (abs((f - objetivo).days), f))
    return venc.date().isoformat()


def descargar_actual(api, cfg, feed, destino, revisar=None):
    import descargar_datos as datos
    if revisar is None:
        rows = datos.descargar_para_paper(api, cfg, feed, destino)
    else:
        rows = datos.descargar_para_paper(api, cfg, feed, destino,revisar=revisar)
    df, hoy = validar_foto(rows, cfg, feed)
    if not cfg.get('todos_vencimientos'):
        cfg['venc_objetivo'] = elegir_vencimiento(df, cfg, hoy)
    # Se conserva la tasa del dia en la corrida. Nunca se acepta placeholder ni
    # una observacion futura o demasiado antigua para habilitar el circuito.
    tasa = Path(datos.CARPETA) / 'tasa_libre_riesgo.csv'
    t = pd.read_csv(tasa)
    fechas = pd.to_datetime(t['fecha'], errors='raise')
    validas = t.loc[(fechas <= pd.Timestamp(hoy)) & t.r_continua.notna()].copy()
    if validas.empty:
        raise ValueError('No hay tasa observada a la fecha de descarga')
    validas['fecha'] = pd.to_datetime(validas.fecha)
    ultima = validas.sort_values('fecha').iloc[-1]
    if (pd.Timestamp(hoy) - ultima.fecha).days > 7 or not np.isfinite(float(ultima.r_continua)):
        raise ValueError('Tasa ausente/invalida o con mas de 7 dias; actualizar antes de operar')
    validas.to_csv(destino / 'tasa_libre_riesgo.csv', index=False)
    cfg['csv_tasa'] = str(destino / 'tasa_libre_riesgo.csv')
    cfg['usar_tasa_real'] = True
    cfg['csv_snapshot'] = str(destino / 'snapshot_modelo.csv')
    (destino / 'datos_actuales.json').write_text(json.dumps(dict(
        fecha_ref=hoy, captura_utc=datetime.now(timezone.utc).isoformat(), feed=feed,
        venc_objetivo=cfg['venc_objetivo'], filas=len(df),
        fuente_tasa=str(ultima.fecha.date()), r=float(ultima.r_continua)), indent=2), encoding='utf-8')
    print(f"Datos nuevos: {hoy} | {len(df)} filas | vencimiento maximo {cfg.get('vencimiento_maximo',cfg['venc_objetivo'])}", flush=True)
    return rows


def filas_modelo(res, cfg):
    """Refresca delta aun sin entrada (MANTENER); solo abre al plazo objetivo.

    arbol/delta_ibt/B_ibt son nombres del protocolo legado: modelo_precio
    identifica su origen real. El plan siempre conserva liquidez y calidad.
    """
    modelo = cfg.get('modelo_precio', 'bs')
    if modelo not in ('bs', 'ibt'):
        raise ValueError('modelo_precio debe ser bs o ibt')
    tiempos = np.array(sorted(res['coefs']))
    if not len(tiempos):
        raise ValueError('No hay superficie calibrada')
    filas = []
    for f in res['df'].to_dict('records'):
        K, T, tipo = float(f['strike']), float(f['T']), f['option_type']
        if T <= 0:
            continue
        S0, F, r = res['S0_eff'], float(res['F_curva'](T)), res['r']
        if modelo == 'bs':
            sigma = float(res['vol'](F, T))
            g = p2.griegas_bs(S0, F, K, r, sigma, T, tipo)
            precio, delta = g['precio'], g['delta']
            B, ejercicio = precio - delta * S0, False
        else:
            # No redondear vencimientos ajenos a la grilla para cobertura.
            n = round(T / res['ibt']['dt'])
            if n < 1 or n > res['N'] or not np.isclose(n * res['ibt']['dt'], T, atol=1e-10, rtol=0):
                continue
            root = p2.parte1.replicar_ibt(res['ibt'], K, T, tipo, americana=True).iloc[0]
            precio, delta, B, ejercicio = float(root['valor']), float(root['delta']), float(root['B']), bool(root['ejercicio'])
        tcal = tiempos[np.argmin(abs(tiempos - T))]
        c = res['coefs'][tcal]
        x = np.log(K / F)
        valido = c['x_min'] <= x <= c['x_max']
        fiable = bool(res['confiable'] and valido)
        control = {}
        if cfg.get('exigir_margen_numerico') and np.isclose(T, res['T_obj']):
            from correcciones_modelo import referencia_numerica
            try:
                control = referencia_numerica(S0, F, K, r,
                    float(res['vol'](F if modelo == 'bs' else K, T)), T,
                    res['N'], precio, tipo, modelo == 'ibt')
            except ValueError:
                fiable = False
        lado, edge = 'MANTENER', 0.
        if precio > 0 and fiable and bool(f.get('liq_exec', False)) and not bool(f.get('viol_alguna', True)) and np.isclose(T, res['T_obj']):
            if precio / f['ask'] - 1 >= cfg['umbral_senal']:
                lado, edge = 'COMPRAR', precio / f['ask'] - 1
            elif f['bid'] / precio - 1 >= cfg['umbral_senal']:
                lado, edge = 'VENDER', f['bid'] / precio - 1
            if f['spread_rel'] > cfg['spread_senal'] or ejercicio:
                lado = 'MANTENER'
            margen = control.get('margen_numerico', 0.)
            if ((lado == 'COMPRAR' and precio - f['ask'] <= margen + cfg['umbral_senal'] * f['ask']) or
                (lado == 'VENDER' and f['bid'] - precio <= margen + cfg['umbral_senal'] * f['bid'])):
                lado = 'MANTENER'
        # Diagnostico de la decision ya tomada; no modifica los filtros.
        objetivo = bool(np.isclose(T, res['T_obj']))
        evaluable = bool(precio > 0 and fiable and f.get('liq_exec', False)
                         and not f.get('viol_alguna', True) and objetivo
                         and f['spread_rel'] <= cfg['spread_senal'] and not ejercicio)
        edge_compra = precio / f['ask'] - 1 if f['ask'] > 0 else None
        edge_venta = f['bid'] / precio - 1 if precio > 0 else None
        if lado != 'MANTENER':
            motivo_senal = 'ventaja suficiente; pasa a evaluacion del plan'
        elif not res['confiable']:
            motivo_senal = 'modelo no confiable: ' + str(res.get('motivo_calidad') or 'calidad insuficiente')
        elif not objetivo:
            motivo_senal = 'fuera del vencimiento objetivo'
        elif not valido:
            motivo_senal = 'strike fuera del rango calibrado'
        elif not fiable:
            motivo_senal = 'referencia numerica no disponible'
        elif not bool(f.get('liq_exec', False)):
            if f.get('profundidad', 0) < cfg.get('liq_prof_exec', 5):
                motivo_senal = 'profundidad insuficiente'
            elif f['spread_rel'] > cfg.get('liq_spread_exec', .2):
                motivo_senal = 'spread excesivo'
            elif cfg.get('liq_exigir_vol', True) and f.get('volumen_dia', 0) < cfg.get('liq_vol_exec', 1):
                motivo_senal = 'volumen del dia insuficiente'
            else:
                motivo_senal = 'liquidez o antiguedad de cotizacion no aprobada'
        elif bool(f.get('viol_alguna', True)):
            motivo_senal = 'violacion de arbitraje estatico'
        elif precio <= 0:
            motivo_senal = 'precio del modelo no positivo'
        elif ejercicio:
            motivo_senal = 'ejercicio inmediato segun el modelo'
        elif f['spread_rel'] > cfg['spread_senal']:
            motivo_senal = 'spread excesivo'
        elif max((e for e in (edge_compra, edge_venta) if e is not None), default=-np.inf) >= cfg['umbral_senal']:
            motivo_senal = 'ventaja insuficiente al incluir el margen numerico'
        else:
            motivo_senal = f"sin ventaja minima de {cfg['umbral_senal']:.1%}"
        filas.append(dict(contrato=f['contract_symbol'], ticker=res['ticker'], tipo=tipo,
            strike=K, venc=str(f['expiration_date']), T=T, bid=f['bid'], ask=f['ask'], arbol=precio,
            lado=lado, edge=edge, motivo_senal=motivo_senal, evaluable_entrada=evaluable,
            edge_compra=edge_compra, edge_venta=edge_venta,
            spread_rel=f['spread_rel'], moneyness=K/F,
            viol_estatica=bool(f.get('viol_alguna', True)), profundidad=f.get('profundidad', 0),
            volumen_dia=f.get('volumen_dia', 0), x=x, x_min_cal=c['x_min'], x_max_cal=c['x_max'], F=F,
            quote_timestamp=str(f['quote_timestamp']), source_feed=f['source_feed'],
            modelo_fecha=str(f['fecha_ref']), modelo_precio=modelo, modelo_confiable=fiable,
            delta_ibt=delta, B_ibt=B, replica_ejercicio=ejercicio, spot_arbol=S0,
            aproximacion_ejercicio='europea_BS' if modelo == 'bs' else 'americana_IBT', **control))
    return filas


def recalibrar_para_paper(rows, cfg, destino, revisar=None):
    """Callback del ejecutor: usa exclusivamente la captura recien descargada."""
    validar_foto(rows, cfg, cfg['feed_opciones'])
    if cfg.get('modelo_precio') == 'heston':
        from operativa_heston import calibrar
        from operativa_bs import calibrar as calibrar_bs
        senales = calibrar(rows, cfg, destino, revisar=revisar)
        # Los lotes anteriores conservan su modelo: una migracion a Heston no
        # convierte una delta BS en Heston. Se observa BS en la misma captura.
        respaldo = destino / 'cobertura_bs'
        respaldo.mkdir(exist_ok=True)
        alternativas = calibrar_bs(rows, dict(cfg, modelo_precio='bs'), respaldo, revisar=revisar)
        por_contrato = {f['contrato']: f for f in senales}
        campos = ('arbol', 'delta_ibt', 'B_ibt', 'replica_ejercicio', 'modelo_confiable',
                  'margen_modelo_precio', 'modelo_cotizacion_mas_antigua', 'modelo_vol',
                  'version_modelo', 'grupo_validacion', 'F', 'precio_atm_benchmark',
                  'parametros_heston', 'heston_carry_q', 'margen_numerico', 'quote_timestamp')
        for f in senales:
            f['modelos_por_precio'] = {'heston': {k: f.get(k) for k in campos}}
        for otra in alternativas:
            cobertura_bs = {k: otra.get(k) for k in campos}
            if otra['contrato'] in por_contrato:
                por_contrato[otra['contrato']].setdefault('modelos_por_precio', {})['bs'] = cobertura_bs
            else:
                senales.append(dict(otra, lado='MANTENER', solo_cobertura=True,
                    evaluable_entrada=False, evaluable_paquete=False, riesgo_aprobado=False,
                    motivo_senal='solo cobertura BS de lotes anteriores',
                    modelos_por_precio={'bs': cobertura_bs}))
        pd.DataFrame(senales).to_csv(destino / 'senales.csv', index=False)
        return senales
    if cfg.get('modelo_precio', 'bs') == 'bs':
        from operativa_bs import calibrar
        return calibrar(rows, cfg, destino,revisar=revisar) if revisar is not None else calibrar(rows,cfg,destino)
    cfg = dict(cfg, csv_snapshot=str(destino / 'snapshot_modelo.csv'), graficar=False)
    todas, planes, diagnosticos = [], [], []
    for ticker in cfg['tickers']:
        if revisar is not None:revisar()
        try:
            res = p2.parte1.procesar(ticker, cfg, verbose=False)
            filas = filas_modelo(res, cfg)
            # Ambos modelos se observan en la MISMA captura. El modelo elegido
            # controla nuevas entradas; cada lote conserva su modelo de cobertura.
            otro='ibt' if cfg['modelo_precio']=='bs' else 'bs'
            alternativas=filas_modelo(res,dict(cfg,modelo_precio=otro))
            por_contrato_alternativo={f['contrato']:f for f in alternativas}
            campos=('delta_ibt','B_ibt','replica_ejercicio','modelo_confiable')
            for f in filas:
                f['modelos_por_precio']={cfg['modelo_precio']:{k:f[k] for k in campos}}
                otra=por_contrato_alternativo.get(f['contrato'])
                if otra:
                    f['modelos_por_precio'][otro]={k:otra[k] for k in campos}
            # También conservar contratos que solo tienen delta en el otro modelo.
            presentes={f['contrato'] for f in filas}
            for f in alternativas:
                if f['contrato'] not in presentes:
                    f=dict(f,lado='MANTENER',solo_cobertura=True,evaluable_entrada=False,
                           motivo_senal='solo disponible para cobertura con el otro modelo',
                           modelos_por_precio={otro:{k:f[k] for k in campos}})
                    filas.append(f)
            pd.DataFrame(alternativas).to_csv(destino / f'senales_observadas_{otro}_{ticker}.csv',index=False)
            timestamps = [pd.Timestamp(f[campo]) for f in rows if f['underlying'] == ticker
                          for campo in ('quote_timestamp', 'underlying_timestamp')]
            mas_antigua = min(timestamps).isoformat()
            for f in filas:
                f['modelo_cotizacion_mas_antigua'] = mas_antigua
            entradas = pd.DataFrame([f for f in filas if f['lado'] != 'MANTENER'])
            plan = p2.parte1.plan_operativo(entradas, ticker, cfg, fecha_ref=res['df']['fecha_ref'].iloc[0],
                bloqueo='' if res['confiable'] else res['motivo_calidad'])
            if not plan.empty:
                planes.append(plan)
            todas.extend(filas)
            res['tabla_N'].to_csv(destino / f'calidad_arbol_{ticker}.csv', index=False)
            diagnosticos.append(dict(ticker=ticker, confiable=res['confiable'], motivo=res['motivo_calidad'], modelo_precio=cfg['modelo_precio']))
        except (ValueError, KeyError, ArithmeticError) as exc:
            diagnosticos.append(dict(ticker=ticker, confiable=False, motivo=str(exc)))
            print(f'{ticker} excluido: {exc}', flush=True)
    plan = p2.parte1.aplicar_tope_cartera(pd.concat(planes, ignore_index=True), cfg) if planes else pd.DataFrame()
    por_contrato = {f['contrato']: f for f in plan.to_dict('records')}
    for f in todas:
        p = por_contrato.get(f['contrato'], {})
        f.update(riesgo_aprobado=bool(p.get('operar', False)), cantidad_plan=int(p.get('contratos', 0)),
                 motivo_plan=p.get('motivo_no', 'sin entrada aprobada'), stop_loss_plan=p.get('stop_loss'),
                 cerrar_antes_de=p.get('cerrar_antes_de'))
    plan.to_csv(destino / 'plan_operativo.csv', index=False)
    pd.DataFrame(diagnosticos).to_csv(destino / 'calibracion.csv', index=False)
    generada = datetime.now(timezone.utc).isoformat()
    for f in todas:
        f['senal_generada_utc'] = generada
    pd.DataFrame(todas).to_csv(destino / 'senales.csv', index=False)
    return todas


def analizar_heston(cfg):
    """Reproduce la captura local con Heston; nunca accede al broker."""
    from operativa_heston import calibrar
    from salidas import guardar_resumen
    cfg = deepcopy(cfg)
    snapshot = p2.resolver_snapshot(cfg)
    datos = p2._revisar_snapshot(snapshot, cfg)
    tasa = Path(cfg['csv_tasa'])
    if not tasa.is_absolute():
        tasa = _AQUI / 'datos' / tasa
    cfg.update(csv_snapshot=str(snapshot), csv_tasa=str(tasa))
    captura = pd.read_csv(snapshot)
    rows = captura[captura.underlying.isin(cfg['tickers'])].to_dict('records')
    instante = pd.to_datetime([f['quote_timestamp'] for f in rows], utc=True).max().to_pydatetime(warn=False)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    carpeta = Path(cfg['dir_salida'])
    if not carpeta.is_absolute():
        carpeta = _AQUI / carpeta
    carpeta = carpeta / stamp
    destino = carpeta / 'detalle'
    destino.mkdir(parents=True, exist_ok=False)
    (destino / 'configuracion.json').write_text(json.dumps(dict(
        modelo_precio='heston', CONFIG=cfg, datos=datos,
        snapshot=str(snapshot), sha256_snapshot=p2._hash_archivo(snapshot),
        sha256_motor=p2._hash_archivo(_AQUI / 'heston.py'),
        sha256_adaptador=p2._hash_archivo(_AQUI / 'operativa_heston.py'),
        instante_modelo_utc=instante.isoformat(), ordenes_enviadas=0,
        alcance='validacion_cruzada_contemporanea_no_backtest_temporal'),
        ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"Heston | captura local {datos['fecha_ref']} | sin ordenes", flush=True)
    senales = calibrar(rows, cfg, destino, ahora=instante)
    confiables = sum(bool(f.get('modelo_confiable')) for f in senales)
    estado = dict(modelo_precio='heston', contratos=len(senales), confiables=confiables,
                  ordenes_enviadas=0, estado='completado' if confiables else 'sin_modelo_confiable')
    (destino / 'estado.json').write_text(json.dumps(estado, indent=2), encoding='utf-8')
    guardar_resumen(carpeta, [f"HESTON - ANALISIS LOCAL - {datos['fecha_ref']}",
        f"Contratos: {len(senales)} | referencias confiables: {confiables}",
        'Sin ordenes. Validacion cruzada por strike; no acredita rentabilidad temporal.',
        'Precios europeos con carry continuo inferido; detalle/ contiene parametros y calidad.'], 'heston')
    print(f'Heston terminado | Resultados: {carpeta}', flush=True)
    return carpeta


def ejecutar(cfg, *, modo, enviar=False, cuenta_esperada='', feed='indicative',
             presupuesto=None, max_trades=None, contratos=None, ciclos=1, intervalo=300):
    if modo not in ('conexion', 'actualizar', 'paper', 'monitoreo'):
        raise ValueError('Modo Alpaca desconocido')
    if type(enviar) is not bool or (enviar and modo not in ('paper', 'monitoreo')):
        raise ValueError('--enviar solo corresponde a paper o monitoreo')
    for nombre, valor in [('max_trades',max_trades), ('contratos',contratos), ('ciclos',ciclos), ('intervalo',intervalo)]:
        if valor is not None or nombre in ('ciclos','intervalo'): p2._entero(valor, nombre)
    if feed not in ('indicative','opra') or (presupuesto is not None and (not np.isfinite(presupuesto) or presupuesto <= 0)):
        raise ValueError('Revisar feed/presupuesto')
    if enviar and not str(cuenta_esperada).strip():
        raise ValueError('Indicar --cuenta-esperada obtenida con --modo conexion')
    cfg = deepcopy(cfg)
    # Ambos puntos de entrada operativos comparten estos frenos. Los perfiles
    # históricos y una configuración heredada sin estas claves no los omiten.
    cfg['freno_riesgo_activo']=True
    for nombre in ('limite_perdida_diaria_pct','riesgo_max_entrada_pct','riesgo_total_max_pct',
                   'riesgo_max_ticker_pct','p_be_max_riesgo','permitir_entradas_modelo'):
        cfg.setdefault(nombre,p2.CONFIG[nombre])
    cfg.setdefault('permitir_entradas_indicative', False)
    cfg.setdefault('estrategia_paper','mixta')
    cfg.update(feed_opciones=feed,
               modelo_precio=cfg.get('modelo_precio','bs'), usar_quote_date=True, salida_simple=True)
    if cfg['modelo_precio'] not in ('bs', 'heston') and modo in ('paper','monitoreo'):
        raise ValueError('El circuito operativo admite --modelo bs o --modelo heston')
    cfg['max_edad_delta_segundos'] = min(cfg.get('max_edad_delta_segundos', 1200),
                                        1200 if feed == 'indicative' else 60)
    cfg['max_edad_modelo_segundos'] = min(cfg.get('max_edad_modelo_segundos',60),60)
    api = cargar_api()
    if modo == 'conexion':
        return api.comprobar_conexion(cuenta_esperada)
    if modo == 'actualizar':
        cliente = api.ClientePaper(False)
        cuenta = api.bot.validar_cuenta(cliente)
        api.verificar_identidad(cuenta, cuenta_esperada, False)
        clock = cliente.request('/v2/clock')
        if not clock['is_open']:
            raise ValueError(f"Mercado cerrado; no se sustituye por datos viejos. Proxima apertura: {clock.get('next_open')}")
        destino = _AQUI / '08_Paper_trading' / 'corridas_api' / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
        destino = destino / 'detalle'
        destino.mkdir(parents=True, exist_ok=False)
        print('Actualizando datos...', flush=True)
        api.paso(cfg, destino, descargar_actual, cliente, cfg, feed, destino)
        return p2.main(cfg)
    if cfg['modelo_precio'] == 'ibt' and not p2.parte1.test_unitario(verbose=False):
        raise ValueError('Fallo la verificacion IBT contra CRR')
    return api.ejecutar(cfg, modo=modo, enviar=enviar, cuenta_esperada=cuenta_esperada, feed=feed,
        presupuesto=presupuesto, max_trades=max_trades, contratos=contratos, ciclos=ciclos,
        intervalo=intervalo, descargar=descargar_actual, recalibrar=recalibrar_para_paper)
