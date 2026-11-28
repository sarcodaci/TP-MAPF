"""Heston europeo calibrado por strikes retenidos para el protocolo PAPER.

El carry se infiere de pares call-put del conjunto de entrenamiento. Ni ese
carry ni el ajuste contemporaneo representan dividendos observados, ejercicio
americano o evidencia de rentabilidad fuera de muestra.
"""
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import brentq

from heston import calibrate_heston, heston_prices, heston_deltas
from operativa_bs import _forward
from plazos_opciones import cierre_vencimiento, permite_entrada
from simulaciones.modelos import precio_bs
from supervision_ciclo import ErrorSupervision


def _opcion(cfg, nombre, defecto):
    """Hereda la politica vigente de incertidumbre si no hay override Heston."""
    return cfg.get('heston_' + nombre, cfg.get('bs_' + nombre, defecto))


def _frescura_modelo(g, cfg, ahora):
    """Misma edad maxima del ejecutor, al reloj explicito del calculo/replay."""
    instante = pd.Timestamp(ahora)
    if instante.tzinfo is None:
        raise ValueError('ahora Heston debe incluir zona horaria')
    limite = float(cfg.get('max_edad_modelo_segundos', 1200))
    if not np.isfinite(limite) or limite < 0:
        raise ValueError('max_edad_modelo_segundos debe ser finito y no negativo')
    fresca = pd.Series(True, index=g.index)
    for columna in ('quote_timestamp', 'underlying_timestamp'):
        tiempos = pd.to_datetime(g[columna], utc=True, errors='coerce')
        fresca &= (instante - tiempos).dt.total_seconds().between(0, limite)
    return fresca


def _ajustar(g, spot, r, T, cfg, revisar=None, ahora=None):
    """Calibra OTM liquidas y forward con fuentes frescas ajenas al strike."""
    ahora = ahora if ahora is not None else datetime.now(timezone.utc)
    frescas = _frescura_modelo(g, cfg, ahora)
    descartadas_frescura = int((~frescas).sum())
    g = g.loc[frescas].copy()
    F, fuente = _forward(g, spot, r, T, cfg)
    m = dict(confiable=False, F=F, fuente_forward=fuente, q=None, params=None,
             x_min=None, x_max=None, puntos=0, rmse_precio=None, timestamp=None,
             motivo='datos insuficientes para calibrar Heston',
             cotizaciones_frescas=len(g), cotizaciones_descartadas_frescura=descartadas_frescura)
    if not np.isfinite([spot, F, r, T]).all() or spot <= 0 or F <= 0 or T <= 0:
        return m
    m['q'] = float(r - np.log(F / spot) / T)
    if _opcion(cfg, 'exigir_forward_observado', True) and fuente != 'paridad_call_put_mediana_entrenamiento':
        m['motivo'] = 'sin pares call-put suficientes para forward cruzado observado'
        return m
    rango = g.strike.between(spot * cfg.get('moneyness_min', .7), spot * cfg.get('moneyness_max', 1.35))
    otm = ((g.option_type == 'call') & (g.strike >= F)) | ((g.option_type == 'put') & (g.strike <= F))
    profundidad = g[['bid_size', 'ask_size']].min(axis=1)
    spread = (g.ask - g.bid) / g.mid
    ajuste = g.loc[rango & otm & (profundidad >= cfg.get('liq_prof_calib', 2)) &
                   ((spread <= cfg.get('spread_max', .25)) |
                    ((g.ask - g.bid) / spot <= cfg.get('spread_abs_max', .004)))].copy()
    # No usar cotizaciones incompatibles con los limites europeos como targets.
    if not ajuste.empty:
        descuento = np.exp(-r * T)
        intrinseco = np.where(ajuste.option_type == 'call', F - ajuste.strike, ajuste.strike - F)
        superior = np.where(ajuste.option_type == 'call', F, ajuste.strike) * descuento
        ajuste = ajuste[(ajuste.mid > np.maximum(intrinseco, 0) * descuento) & (ajuste.mid < superior)]
    m['puntos'] = len(ajuste)
    minimo = max(6, int(cfg.get('heston_min_puntos', 6)))
    if len(ajuste) < minimo:
        return m
    ajuste = ajuste.sort_values(['strike', 'option_type'])
    ajuste['x'] = np.log(ajuste.strike / F)
    if ajuste.x.max() - ajuste.x.min() < cfg.get('rango_x_min', .06):
        m['motivo'] = 'rango de strikes insuficiente para Heston'
        return m
    # Limitar el trabajo preservando cobertura uniforme y extremos del soporte.
    max_puntos = max(minimo, int(cfg.get('heston_max_puntos', 40)))
    muestra = ajuste.iloc[np.unique(np.linspace(0, len(ajuste) - 1, min(len(ajuste), max_puntos)).astype(int))]
    datos = [(float(f.strike), T, float(f.mid), f.option_type) for f in muestra.itertuples()]
    try:
        params = calibrate_heston(datos, spot, 0., r, q=m['q'],
                                  max_nfev=int(cfg.get('heston_max_nfev', 100)), revisar=revisar)
        pred = heston_prices(spot, ajuste.strike.to_numpy(), T, r, params,
                             ajuste.option_type.to_numpy(), q=m['q'])
    except ErrorSupervision:
        raise
    except (ValueError, RuntimeError, ArithmeticError) as exc:
        m['motivo'] = 'calibracion Heston rechazada: ' + str(exc)
        return m
    rmse = float(np.sqrt(np.mean(np.square(pred - ajuste.mid.to_numpy()))))
    # El forward usa los pares completos dentro del rango; el ajuste y su
    # control de RMSE usan todas las OTM elegibles. Una fila ajena a ambos
    # no debe envejecer artificialmente la referencia publicada.
    calls = set(g.loc[rango & g.option_type.eq('call'), 'strike'])
    puts = set(g.loc[rango & g.option_type.eq('put'), 'strike'])
    pares = calls & puts if fuente == 'paridad_call_put_mediana_entrenamiento' else set()
    usados = g.index.isin(ajuste.index) | (rango & g.strike.isin(pares))
    timestamps = [pd.Timestamp(v) for col in ('quote_timestamp', 'underlying_timestamp') for v in g.loc[usados, col]]
    m.update(params={k: float(v) for k, v in params.items()}, rmse_precio=rmse,
             x_min=float(ajuste.x.min()), x_max=float(ajuste.x.max()),
             timestamp=min(timestamps).isoformat(),
             confiable=bool(np.isfinite(rmse) and rmse <= cfg.get('heston_rmse_precio_max', .25)),
             motivo='' if rmse <= cfg.get('heston_rmse_precio_max', .25) else 'RMSE de calibracion Heston excesivo')
    return m


def _evaluar_grupo(registros, m, spot, r, T, cfg, revisar=None):
    """Precios y deltas Heston con parametros y carry fijos al mover el spot."""
    vacias = [dict(precio=0., delta=0., sigma=None, x=0., soporte=False, error_numerico=0.) for _ in registros]
    if not registros or not m['confiable']:
        return vacias
    if revisar:
        revisar()
    ks_todos = np.array([float(f['strike']) for f in registros])
    x_todos = np.log(ks_todos / m['F'])
    indices = np.flatnonzero((x_todos >= m['x_min']) & (x_todos <= m['x_max']))
    for i, x in enumerate(x_todos):
        vacias[i]['x'] = float(x)
    if not len(indices):
        return vacias
    # La descarga de Alpaca puede incluir strikes muy lejanos. No permitir que
    # una integral fuera del soporte invalide contratos centrales bien calibrados.
    ks = ks_todos[indices]
    tipos = np.array([registros[i]['option_type'] for i in indices])
    try:
        precios = heston_prices(spot, ks, T, r, m['params'], tipos, q=m['q'])
        # La segunda cuadratura detecta integrales que no convergen con la malla
        # operativa; el margen no se confunde con el error empirico del modelo.
        referencia = heston_prices(spot, ks, T, r, m['params'], tipos, q=m['q'],
                                    integration_order=256, integration_limit=400.)
        deltas = heston_deltas(spot, ks, T, r, m['params'], tipos, q=m['q'])
    except (ValueError, RuntimeError, ArithmeticError):
        return vacias
    for i, K, tipo, precio, delta, ref in zip(indices, ks, tipos, precios, deltas, referencia):
        if revisar:
            revisar()
        x = float(np.log(K / m['F']))
        err = float(abs(precio - ref))
        sigma = None
        try:
            sigma = float(brentq(lambda vol: precio_bs(spot, m['F'], K, r, vol, T, tipo) - precio,
                                  cfg.get('iv_min', .01), cfg.get('iv_max', 3.), xtol=1e-7))
        except (ValueError, OverflowError):
            pass
        fiable = bool(np.isfinite([precio, delta, err]).all() and precio >= 0 and
                      err <= cfg.get('heston_error_numerico_max', .005))
        vacias[i] = dict(precio=float(precio), delta=float(delta), sigma=sigma, x=x,
                         error_numerico=err, soporte=fiable)
    return vacias


def _evaluar(f, m, spot, r, T, cfg):
    """Interfaz de referencia de paquetes: mismos parametros para todas las patas."""
    return _evaluar_grupo([f], m, spot, r, T, cfg)[0]


def calibrar(rows, cfg, destino, ahora=None, revisar=None):
    """Genera el mismo plan Alpaca con Heston y dos grupos alternados de strikes.

    Cada contrato y su par call-put quedan fuera de su calibracion y del forward.
    La validacion es contemporanea, nunca OOS temporal. El margen monetario usa
    residuos de otros strikes y conserva filtros, costos y politica de salida.
    """
    import ibt_mapf as base
    from politica_salida import limite_opcion

    ahora = ahora if ahora is not None else datetime.now(timezone.utc)
    destino = Path(destino)
    destino.mkdir(parents=True, exist_ok=True)
    factor = float(_opcion(cfg, 'margen_modelo_factor', 1.))
    piso = float(_opcion(cfg, 'margen_modelo_min', .01))
    minimo_validacion = int(_opcion(cfg, 'min_puntos_validacion', 4))
    base_error = _opcion(cfg, 'base_error_modelo', 'mid')
    if base_error not in ('mid', 'intervalo'):
        raise ValueError('Base de error Heston invalida; usar mid o intervalo')
    if not np.isfinite([factor, piso]).all() or factor < 0 or piso < 0 or minimo_validacion < 2:
        raise ValueError('Parametros de incertidumbre Heston invalidos')
    for nombre, defecto in (('heston_rmse_precio_max', .25), ('heston_error_numerico_max', .005)):
        valor = float(cfg.get(nombre, defecto))
        if not np.isfinite(valor) or valor < 0:
            raise ValueError(nombre + ' debe ser finito y no negativo')
    if int(cfg.get('heston_max_nfev', 100)) < 1:
        raise ValueError('heston_max_nfev debe ser positivo')
    df = pd.DataFrame(rows)
    todas, diagnosticos, planes = [], [], []
    for ticker in cfg['tickers']:
        if revisar:
            revisar()
        d = df[df.underlying == ticker].copy() if 'underlying' in df else pd.DataFrame()
        if d.empty:
            diagnosticos.append(dict(ticker=ticker, confiable=False, motivo='sin cotizaciones', modelo_precio='heston'))
            continue
        fecha = str(d.quote_date.iloc[0])[:10]
        r, fuente_r = base.tasa_libre_riesgo(fecha, cfg)
        frescas_ticker = _frescura_modelo(d, cfg, ahora)
        spot = float(d.loc[frescas_ticker, 'underlying_close'].iloc[0] if frescas_ticker.any() else d.underlying_close.iloc[0])
        if not np.isfinite(spot) or spot <= 0:
            raise ValueError('Spot Heston invalido')
        timestamp = min(pd.Timestamp(v) for col in ('quote_timestamp', 'underlying_timestamp') for v in d[col]).isoformat()
        filas_ticker, calidad = [], []
        for venc, g in d.groupby('expiration_date'):
            if revisar:
                revisar()
            venc = str(venc)[:10]
            T = (cierre_vencimiento(venc, cfg, ahora) - ahora).total_seconds() / (365 * 86400)
            if T <= 0:
                continue
            g = g[np.isfinite(g[['strike', 'bid', 'ask']]).all(axis=1) &
                  (g.strike > 0) & (g.bid > 0) & (g.ask >= g.bid) & g.option_type.isin(['call', 'put'])].copy()
            if g.empty:
                continue
            g['mid'] = (g.bid + g.ask) / 2
            g['cotizacion_modelo_fresca'] = _frescura_modelo(g, cfg, ahora)
            grupos = {k: i % 2 for i, k in enumerate(sorted(g.strike.unique()))}
            g['grupo'] = g.strike.map(grupos)
            modelos = {i: _ajustar(g[g.grupo.ne(i)], spot, r, T, cfg, revisar, ahora) for i in (0, 1)}
            registros = g.to_dict('records')
            por_grupo = {i: [f for f in registros if f['grupo'] == i] for i in (0, 1)}
            evaluaciones = {}
            for grupo, fs in por_grupo.items():
                for f, e in zip(fs, _evaluar_grupo(fs, modelos[grupo], spot, r, T, cfg, revisar)):
                    evaluaciones[f['contract_symbol']] = e
            validacion = [dict(strike=float(f['strike']),
                               timestamp=min(pd.Timestamp(f['quote_timestamp']), pd.Timestamp(f['underlying_timestamp']),
                                             pd.Timestamp(modelos[f['grupo']]['timestamp'])).isoformat(),
                               residuo_mid=evaluaciones[f['contract_symbol']]['precio'] - float(f['mid']),
                               residuo_intervalo=max(evaluaciones[f['contract_symbol']]['precio'] - float(f['ask']),
                                                     float(f['bid']) - evaluaciones[f['contract_symbol']]['precio'], 0.))
                          for f in registros if f['cotizacion_modelo_fresca'] and evaluaciones[f['contract_symbol']]['soporte']]
            rmse_cv = float(np.sqrt(np.mean([v['residuo_mid'] ** 2 for v in validacion]))) if validacion else None
            fiable = bool(any(m['confiable'] for m in modelos.values()) and len(validacion) >= minimo_validacion)
            motivo = '' if fiable else '; '.join(sorted({m['motivo'] for m in modelos.values() if m['motivo']})) or 'validacion Heston insuficiente'
            calidad.append(dict(venc=venc, confiable=fiable, motivo=motivo, modelo_vol='heston_cruzado_por_strike',
                                puntos_validacion=len(validacion), rmse_precio_cruzado=rmse_cv,
                                puntos_grupo_0=modelos[0]['puntos'], puntos_grupo_1=modelos[1]['puntos'],
                                rmse_grupo_0=modelos[0]['rmse_precio'], rmse_grupo_1=modelos[1]['rmse_precio'],
                                parametros_grupo_0=modelos[0]['params'], parametros_grupo_1=modelos[1]['params'],
                                grupos_confiables=sum(bool(m['confiable']) for m in modelos.values()),
                                cotizaciones_frescas=int(g.cotizacion_modelo_fresca.sum()),
                                cotizaciones_descartadas_frescura=int((~g.cotizacion_modelo_fresca).sum()),
                                instante_frescura_modelo=pd.Timestamp(ahora).isoformat(),
                                fuente_validacion='grupos_strikes_intercalados_contemporaneos_no_OOS_temporal'))
            for i, f in enumerate(registros):
                if revisar and i % 32 == 0:
                    revisar()
                e = evaluaciones[f['contract_symbol']]
                K, bid, ask = float(f['strike']), float(f['bid']), float(f['ask'])
                m = modelos[f['grupo']]
                errores = [v for v in validacion if v['strike'] != K]
                campo = 'residuo_mid' if base_error == 'mid' else 'residuo_intervalo'
                error_modelo = float(np.sqrt(np.mean([v[campo] ** 2 for v in errores]))) if errores else None
                margen = max(piso, factor * error_modelo) if error_modelo is not None else piso
                # La incertidumbre tambien depende de observaciones retenidas
                # y sus modelos cruzados: conservar toda esa trazabilidad.
                fuentes_tiempo = [pd.Timestamp(v['timestamp']) for v in errores]
                if m['timestamp']:
                    fuentes_tiempo.append(pd.Timestamp(m['timestamp']))
                timestamp_modelo = min(fuentes_tiempo).isoformat() if fuentes_tiempo else timestamp
                margen_numerico = 2 * e['error_numerico']
                fiable_fila = bool(fiable and m['confiable'])
                valida = bool(f['cotizacion_modelo_fresca'] and fiable_fila and e['soporte'] and len(errores) >= minimo_validacion)
                precio, delta = e['precio'], e['delta']
                spr = (ask - bid) / ((ask + bid) / 2)
                prof = min(float(f['bid_size']), float(f['ask_size']))
                volumen = float(f.get('daily_volume') or 0)
                observado = bool(pd.notna(f.get('daily_volume')) and np.isfinite(volumen))
                if not np.isfinite(volumen):
                    volumen = 0.
                ec, ev = precio / ask - 1, bid / precio - 1 if precio > 0 else -1.
                ppind = f.get('ppind') if type(f.get('ppind')) is bool else None
                tick = {'ppind': ppind} if cfg.get('usar_ticks_contrato') is True else {}
                limite_estimado = float(limite_opcion(ask, comprar=True, **tick))
                margen_total = margen + margen_numerico
                ventaja_ejecutable = (precio - limite_estimado - margen_total) * 100 - 2 * cfg.get('comision_opcion_contrato', .65)
                motivo_senal = ''
                entrada_plazo = permite_entrada(venc, cfg, ahora)
                if not entrada_plazo:
                    motivo_senal = 'fuera del rango de vencimientos o del horario de entrada'
                elif not f['cotizacion_modelo_fresca']:
                    motivo_senal = 'cotizacion o subyacente fuera del limite de frescura del modelo'
                elif not fiable_fila:
                    motivo_senal = motivo or m['motivo'] or 'grupo de calibracion Heston insuficiente'
                elif not valida:
                    motivo_senal = 'strike fuera del rango cruzado, integral imprecisa o validacion insuficiente'
                elif not np.isfinite(prof) or prof < cfg.get('liq_prof_exec', 5):
                    motivo_senal = 'profundidad insuficiente'
                elif spr > min(cfg.get('liq_spread_exec', .2), cfg.get('spread_senal', .2)):
                    motivo_senal = 'spread excesivo'
                elif cfg.get('liq_exigir_vol', True) and not observado and not cfg.get('volumen_desconocido_permitido'):
                    motivo_senal = 'volumen del dia no disponible'
                elif cfg.get('liq_exigir_vol', True) and observado and volumen < cfg.get('liq_vol_exec', 1):
                    motivo_senal = 'volumen del dia insuficiente'
                paquete_evaluable = bool(entrada_plazo and valida and np.isfinite(prof) and prof >= cfg.get('liq_prof_exec', 5) and
                                         spr <= min(cfg.get('liq_spread_exec', .2), cfg.get('spread_senal', .2)))
                lado, evaluable = 'MANTENER', not motivo_senal
                if evaluable:
                    if precio - ask > margen_total + cfg['umbral_senal'] * ask:
                        ventaja_neta = (precio - ask - margen_total) * 100 - 2 * cfg.get('comision_opcion_contrato', .65)
                        minimo = cfg.get('ganancia_min_entrada_usd')
                        if minimo is not None and ventaja_neta < minimo:
                            motivo_senal = 'ventaja Heston insuficiente despues de costos estimados e incertidumbre'
                        else:
                            lado = 'COMPRAR'
                    elif bid - precio > margen_total + cfg['umbral_senal'] * precio:
                        lado = 'VENDER'
                    else:
                        motivo_senal = 'sin ventaja minima despues de incertidumbre del modelo'
                fila = dict(contrato=f['contract_symbol'], ticker=ticker, tipo=f['option_type'], strike=K, venc=venc, T=T,
                            bid=bid, ask=ask, arbol=precio, lado=lado, edge=ec if lado == 'COMPRAR' else ev if lado == 'VENDER' else 0.,
                            motivo_senal=motivo_senal or 'ventaja Heston cruzada supera incertidumbre estimada',
                            evaluable_entrada=evaluable, evaluable_paquete=paquete_evaluable,
                            edge_compra=ec, edge_venta=ev, spread_rel=spr, profundidad=prof,
                            volumen_dia=volumen, volumen_observado=observado, viol_estatica=False,
                            modelo_precio='heston', modelo_confiable=valida, modelo_fecha=fecha,
                            cotizacion_modelo_fresca=bool(f['cotizacion_modelo_fresca']),
                            instante_frescura_modelo=pd.Timestamp(ahora).isoformat(),
                            quote_timestamp=f['quote_timestamp'], source_feed=f['source_feed'], ppind=ppind,
                            ppind_fuente=f.get('ppind_fuente') if isinstance(f.get('ppind_fuente'), str) else None,
                            ppind_fecha=f.get('ppind_fecha') if isinstance(f.get('ppind_fecha'), str) else None,
                            modelo_cotizacion_mas_antigua=timestamp_modelo, delta_ibt=delta,
                            B_ibt=precio - delta * spot, replica_ejercicio=False, spot_arbol=spot,
                            margen_numerico=margen_numerico, sigma_referencia=e['sigma'], sigma_modelo=e['sigma'],
                            sigma_atm_benchmark=None, precio_atm_benchmark=None, forward_atm_benchmark=m['F'],
                            modelo_vol='heston_cruzado_por_strike', version_modelo='Heston_cruzado_v1', modelo_version='Heston_cruzado_v1',
                            parametros_heston=m['params'], heston_carry_q=m['q'], grupo_validacion=int(f['grupo']),
                            fuente_sigma='IV_BS_equivalente_del_precio_Heston_solo_diagnostico',
                            fuente_forward=m['fuente_forward'], fuente_tasa=fuente_r,
                            margen_modelo_precio=margen, margen_incertidumbre_precio=margen,
                            rmse_precio_otros_strikes=error_modelo, margen_modelo_factor=factor, margen_modelo_piso=piso,
                            limite_compra_estimado=limite_estimado, ventaja_compra_ejecutable_usd=ventaja_ejecutable,
                            minimo_ventaja_compra_usd=cfg.get('ganancia_min_entrada_usd'),
                            puntos_validacion_otros_strikes=len(errores), rmse_precio_cruzado=rmse_cv,
                            residuo_precio_cruzado=precio - float(f['mid']),
                            fuente_precio='Heston_europeo_sin_strikes_del_grupo_evaluado',
                            fuente_margen_modelo='RMSE_mid_cruzado_otros_strikes_mas_piso' if base_error == 'mid' else 'RMSE_distancia_bid_ask_cruzada_otros_strikes_mas_piso',
                            base_error_modelo=base_error, convencion_delta='Heston_parametros_Q_y_carry_fijos',
                            aproximacion_ejercicio='europea_Heston', x=e['x'], x_min_cal=m['x_min'] or 0.,
                            x_max_cal=m['x_max'] or 0., F=m['F'], senal_generada_utc=ahora.isoformat())
                fila['modelos_por_precio'] = {'heston': {k: fila[k] for k in ('delta_ibt', 'B_ibt', 'replica_ejercicio', 'modelo_confiable')}}
                filas_ticker.append(fila)
        entradas = pd.DataFrame([f for f in filas_ticker if f['lado'] == 'COMPRAR'])
        plan = base.plan_operativo(entradas, ticker, cfg, fecha_ref=fecha)
        if not plan.empty:
            planes.append(plan)
        todas.extend(filas_ticker)
        pd.DataFrame(calidad).to_csv(destino / f'calidad_heston_{ticker}.csv', index=False)
        ok = sum(bool(c['confiable']) for c in calidad)
        diagnosticos.append(dict(ticker=ticker, confiable=bool(ok), motivo='' if ok else 'ningun vencimiento con Heston cruzado valido', modelo_precio='heston'))
        print(f'Heston {ticker}: {len(calidad)} vencimientos, {ok} calibrados, {len(filas_ticker)} contratos', flush=True)
    plan = base.aplicar_tope_cartera(pd.concat(planes, ignore_index=True), cfg) if planes else pd.DataFrame()
    por_contrato = {f['contrato']: f for f in plan.to_dict('records')}
    for f in todas:
        p = por_contrato.get(f['contrato'], {})
        f.update(riesgo_aprobado=bool(p.get('operar', False)), cantidad_plan=int(p.get('contratos', 0)),
                 motivo_plan=p.get('motivo_no', 'venta mediante spread cubierto' if f['lado'] == 'VENDER' else 'sin entrada aprobada'),
                 stop_loss_plan=p.get('stop_loss'), cerrar_antes_de=p.get('cerrar_antes_de'), politica_salida_plan=p.get('politica_salida'))
    plan.to_csv(destino / 'plan_operativo.csv', index=False)
    pd.DataFrame(diagnosticos).to_csv(destino / 'calibracion.csv', index=False)
    pd.DataFrame(todas).to_csv(destino / 'senales.csv', index=False)
    return todas
