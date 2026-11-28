# -*- coding: utf-8 -*-
"""Parte 2: Black-Scholes, Heston, IBT y operacion PAPER.

Monte Carlo se ejecuta por separado en experimento_monte_carlo.py. Las formulas
compartidas estan en simulaciones/modelos.py; esta entrada no simula caminos.

Ejecutar este archivo junto a ibt_mapf.py. MODO_EJECUCION y ENVIAR_ORDENES
controlan los valores predeterminados. --modo analisis usa datos locales;
--modo paper habilita PAPER y --no-enviar fuerza vista previa. CONFIG
conserva las claves del original; PARTE2 agrega parametros de simulacion.

Bibliografia local: Bibliografia esencial/*.pdf.
* Black y Scholes (1973): valuacion europea y replica; se extiende a carry q.
* Boyle (1977): Monte Carlo neutral al riesgo con variables antiteticas.
* Leland (1985), ec. (13): ajuste de volatilidad para cubrir payoff convexo.
  Nuestro costo es UNIDIRECCIONAL; el k del paper es round trip = 2*costo.
* Kani, Derman y Kamal (nota de 1996): motiva sensibilidad a la superficie.
  La perturbacion paralela de smile implementada NO replica sus volatility
  gadgets ni una cobertura completa por buckets de volatilidad local.

Convenciones: USD por unidad subyacente; multiplicador CONFIG['mult_contrato'];
T en anios ACT/365; r y q continuos; sigma anual. q es carry inferido, no un
calendario observado de dividendos. BS/MC/IBT se comparan como EUROPEOS al
vencimiento final exacto del arbol; el proxy americano se informa por separado.
Se heredan del modelo anterior sus aproximaciones de forward y calibracion.
Las metricas de quotes son in-sample; los escenarios simulados NO son backtest.
"""

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from perfiles_paper import PERFILES,aplicar as aplicar_perfil
from configuracion_alpaca import cuenta_paper
import argparse
import hashlib
import json
import os
import warnings

import numpy as np
import pandas as pd

# El modulo anterior suprime warnings al importarse. No heredar ese efecto.
with warnings.catch_warnings():
    import ibt_mapf as parte1


_AQUI = Path(__file__).resolve().parent
MODO_EJECUCION = "paper"  # analisis local / conexion / actualizar / paper / monitoreo
ENVIAR_ORDENES = True
# Cuenta centralizada en claves_alpaca.py.
CUENTA_PAPER_ESPERADA = cuenta_paper()
MAX_INVERSION_USD = 1000
MAX_TRADES = 3
CONTRATOS_POR_TRADE = 1
CICLOS = parte1.CICLOS
INTERVALO_SEGUNDOS = 10
FEED_OPCIONES = parte1.FEED_OPCIONES
MODELO_PRECIO = "bs"           # bs/heston europeos; ibt solo analisis; cuenta PAPER
PERFIL_PAPER = 'controlado'
CONFIG = deepcopy(parte1.CONFIG)
CONFIG.update(graficar=False, dir_salida=str(_AQUI / "Parte_2" / "resultados"))
CONFIG.update(venc_objetivo='2026-12-18', vencimiento_minimo=None,
              horizonte_paper_dias=65, exigir_margen_numerico=True,
              cobertura_delta=True, enviar_cobertura=True, stop_fallback=True,
              continuar_si_falla_datos=True)
CONFIG.update(riesgo_por_trade=.0025,riesgo_total_max=.01,max_contratos=1,
              max_nocional_cobertura=5000.)
CONFIG.update(estrategia_paper='mixta', butterfly_habilitada=True, butterfly_arbitraje=True,
              ventas_cubiertas=True, butterfly_modelo_bs=True,
              todos_vencimientos=True, vencimiento_maximo='2026-12-18',
              dias_min_venc=0, minutos_antes_cierre=60,
              seguimiento_segundos=0, bs_rmse_iv_max=.15,
              butterfly_presupuesto_usd=1000., butterfly_max_paquetes=1,
              butterfly_max_abiertas=3)
CONFIG.update(descargar_todos_strikes=True, hilos_datos=4)
CONFIG.update(ventas_garantizadas=False, stop_pct_short=.50, take_profit_short=.50)
CONFIG.update(cerrar_paquetes_por_perdida=True, paquetes_sin_minimo=False)
CONFIG.update(limite_ejecutable=True, verticales_por_paquete=True,
              butterfly_desfase_indicative_segundos=30,
              reevaluar_pendientes_segundos=30, cerrar_por_perdida=True)
CONFIG.update(verticales_arbitraje=True,politica_salida_unificada=True,
              bs_modelo_vol='smile_cruzada',bs_margen_modelo_factor=1.,
              bs_margen_modelo_min=.01,bs_min_puntos_validacion=4,
              bs_exigir_forward_observado=True,
              paquete_holgura_stop_usd=5.,paquete_holgura_stop_frac=.10,
              paquete_tick_precio=.01,holgura_stop_ticks=1,
              salida_riesgo_parcial=True,stop_emergencia_pct=.10,
              reevaluar_cierres_segundos=30,intervalo_supervision_analisis=5,
              max_espera_paquete_segundos=120)
CONFIG.update(freno_riesgo_activo=True,limite_perdida_diaria_pct=.01,
              riesgo_max_entrada_pct=.0025,riesgo_total_max_pct=.01,
              riesgo_max_ticker_pct=.005,p_be_max_riesgo=.65,
              permitir_entradas_indicative=True,permitir_entradas_modelo=True,
              bs_base_error_modelo='mid')
CONFIG.update(heston_min_puntos=8, heston_max_nfev=150,
              heston_rmse_precio_max=.50, heston_margen_modelo_factor=1.,
              heston_margen_modelo_min=.01, heston_min_puntos_validacion=4,
              heston_exigir_forward_observado=True)
CONFIG=aplicar_perfil(CONFIG,PERFIL_PAPER)

PARTE2 = {
    "n_simulaciones": 20000,       # numero PAR de trayectorias para precio MC
    "n_simulaciones_cobertura": 5000,
    "semilla": 2026,
    "pasos_cobertura": [6, 18, 36], # intervalos iguales dentro de T ACT/365
    "costo_proporcional": 0.001,   # 10 bps por lado del nocional negociado
    "bump_vol": 0.005,             # 0.5 puntos porcentuales absolutos de IV
    "escenarios": {
        "base_Q": {"factor_vol": 1.0, "shock_spot": 0.0},
        "volatilidad_x1_5": {"factor_vol": 1.5, "shock_spot": 0.0},
        "caida_inicial_10pct": {"factor_vol": 1.0, "shock_spot": -0.10},
    },
}


# Se conservan los nombres publicos anteriores para compatibilidad con pruebas.
from simulaciones.modelos import (
    _entero, precio_bs, griegas_bs, precio_mc, volatilidad_leland,
    simular_cobertura, evaluar_coberturas,
)


def resolver_snapshot(cfg):
    """Usa csv_snapshot; si falta el nombre por defecto, ultima captura completa.

    Una ruta explicita inexistente produce error, no cambia de dataset en silencio.
    'Completa' significa que contiene los tickers pedidos, no calidad certificada.
    """
    p = Path(cfg["csv_snapshot"])
    candidatos = [p] if p.is_absolute() else [_AQUI / "datos" / p, _AQUI / p]
    for candidato in candidatos:
        if candidato.is_file():
            return candidato.resolve()
    if str(p) != str(parte1.CONFIG["csv_snapshot"]):
        raise FileNotFoundError(f"No existe el snapshot configurado: {p}")
    base = _AQUI / "08_Paper_trading" / "corridas_api"
    fotos = list(base.glob("*/snapshot_modelo.csv")) + list(base.glob("*/detalle/snapshot_modelo.csv"))
    for candidato in sorted(fotos, reverse=True):
        tickers = set(pd.read_csv(candidato, usecols=["underlying"])["underlying"].dropna())
        if set(cfg["tickers"]).issubset(tickers):
            return candidato.resolve()
    raise FileNotFoundError("Falta snapshot con los tickers pedidos. Configurar CONFIG['csv_snapshot'].")


def _revisar_snapshot(path, cfg):
    df = pd.read_csv(path)
    requeridas = {"contract_symbol", "underlying", "expiration_date", "option_type", "strike",
                  "bid", "ask", "bid_size", "ask_size", "underlying_close", "quote_date", "valuation_date"}
    faltantes = requeridas - set(df.columns)
    if faltantes:
        raise ValueError(f"Columnas ausentes: {sorted(faltantes)}")
    foto = df[df.underlying.isin(cfg["tickers"])]
    if not set(cfg["tickers"]).issubset(set(foto.underlying)):
        raise ValueError("Faltan tickers solicitados en el snapshot")
    fecha_col = "quote_date" if cfg["usar_quote_date"] else "valuation_date"
    fechas = pd.to_datetime(foto[fecha_col], errors="raise")
    if fechas.isna().any() or fechas.nunique() != 1:
        raise ValueError("Se requiere una unica fecha de valuacion para comparar tickers")
    if foto.duplicated(["underlying", "contract_symbol"]).any():
        raise ValueError("Contratos duplicados dentro del snapshot")
    if pd.Timestamp(cfg["venc_objetivo"]) <= fechas.iloc[0]:
        raise ValueError("venc_objetivo debe ser posterior a la fecha del snapshot")
    return dict(filas=len(df), fecha_ref=str(fechas.iloc[0].date()),
                feeds=sorted(foto.source_feed.dropna().astype(str).unique()) if "source_feed" in foto else ["no informado"])


def comparar_modelos(res, cfg=CONFIG, opciones=PARTE2):
    """Mismo plazo final, forward y carry. Sigma BS unica ATM por vencimiento.

    La IV ATM proviene de la superficie ajustada previa: benchmark condicionado
    al mismo snapshot, no estimacion independiente ni validacion fuera de muestra.
    """
    S0, T, r = res["S0_eff"], res["T_obj"], res["r"]
    F = res["F_curva"](T)
    sigma = float(res["vol"](F, T))
    df = res["df"]
    objetivo = df[np.isclose(df["T"], T, rtol=0, atol=1e-12)]
    if objetivo.empty:
        raise ValueError(f"{res['ticker']}: no hay contratos en venc_objetivo")
    # Recalibrar con N fijo para no mezclar sensibilidad y cambio de grilla.
    h = float(opciones["bump_vol"])
    if not np.isfinite(h) or h <= 0 or h >= cfg["iv_min"]:
        raise ValueError("bump_vol debe ser positivo y menor que iv_min")
    arboles, calidades, motivos = {}, {}, []
    for nombre, signo in (("mas", 1), ("menos", -1)):
        try:
            vol_bump = lambda k, t, signo=signo: res["vol"](k, t) + signo * h
            ibt = parte1.construir_ibt(S0, res["F_curva"], r, T, res["N"], vol_bump, cfg)
            dg = parte1.diagnosticos(ibt, res["coefs"], cfg)
            arboles[nombre] = ibt
            calidades[nombre], motivo = parte1.evaluar_calidad(dg, cfg)
            if motivo:
                motivos.append(f"{nombre}: {motivo}")
        except (ValueError, FloatingPointError, ArithmeticError) as exc:
            calidades[nombre] = False
            motivos.append(f"{nombre}: {exc}")
    sensibilidad_valida = bool(res["confiable"]) and all(calidades.values())
    if not res["confiable"]:
        motivos.append(f"base: {res['motivo_calidad']}")
    filas = []
    for fila in objetivo.sort_values(["option_type", "strike"]).to_dict("records"):
        K, tipo = float(fila["strike"]), fila["option_type"]
        g = griegas_bs(S0, F, K, r, sigma, T, tipo)
        ibt_eur = parte1.valuar_ibt(res["ibt"], K, T, tipo, americana=False)
        ibt_am = parte1.valuar_ibt(res["ibt"], K, T, tipo, americana=True)
        from correcciones_modelo import referencia_numerica
        numerica = referencia_numerica(S0, F, K, r, float(res['vol'](K, T)),
                                      T, res['N'], ibt_eur, tipo, False)
        replica = parte1.replicar_ibt(res["ibt"], K, T, tipo, americana=False).iloc[0]
        vega_ibt = ((parte1.valuar_ibt(arboles["mas"], K, T, tipo)
                     - parte1.valuar_ibt(arboles["menos"], K, T, tipo)) / (2 * h)
                    if sensibilidad_valida else np.nan)
        fila_out = dict(ticker=res["ticker"], contrato=fila["contract_symbol"], tipo=tipo, K=K,
                        fecha_ref=fila["fecha_ref"], vencimiento=cfg["venc_objetivo"], T=T,
                        S0=S0, F=F, r=r, q=g["q"], sigma=sigma, bid=fila["bid"], ask=fila["ask"],
                        mid=fila["mid"], liq_exec=bool(fila["liq_exec"]),
                        precio_bs=g["precio"], precio_ibt_europeo=ibt_eur,
                        precio_ibt_americano_proxy=ibt_am, prima_ejercicio_proxy=ibt_am - ibt_eur,
                        delta_bs=g["delta"], gamma_bs=g["gamma"], vega_bs_1pp=g["vega"] / 100,
                        theta_bs_dia=g["theta"] / 365, rho_bs_1pp=g["rho"] / 100,
                        delta_ibt=float(replica["delta"]), vega_ibt_paralela_1pp=vega_ibt / 100,
                        arbol_confiable=bool(res["confiable"]),
                        bump_confiable=sensibilidad_valida, motivo_bump="; ".join(motivos),
                        diferencia_ibt_bs=ibt_eur - g["precio"])
        for modelo, precio in (("bs", g["precio"]), ("ibt_europeo", ibt_eur)):
            fila_out[f"distancia_spread_{modelo}"] = max(fila["bid"] - precio, precio - fila["ask"], 0)
            fila_out[f"dentro_spread_{modelo}"] = bool(fila["bid"] <= precio <= fila["ask"])
        fila_out.update(numerica)
        filas.append(fila_out)
    return pd.DataFrame(filas)


def _resumen(comparacion):
    filas = []
    for ticker, g in comparacion.groupby("ticker", sort=True):
        for modelo in ("bs", "ibt_europeo"):
            error = g[f"precio_{modelo}"] - g.mid
            filas.append(dict(ticker=ticker, modelo=modelo, contratos=len(g),
                rmse_mid=float(np.sqrt(np.mean(error ** 2))), mae_mid=float(np.abs(error).mean()),
                porcentaje_dentro_spread=100 * g[f"dentro_spread_{modelo}"].mean(),
                distancia_media_spread=g[f"distancia_spread_{modelo}"].mean(),
                arbol_confiable=bool(g.arbol_confiable.all()), evaluacion="in_sample_europeo_vs_quotes_americanas"))
    return pd.DataFrame(filas)


def _hash_archivo(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main(cfg=None, opciones=None):
    """Analisis offline reproducible con registro de entrada, configuracion y errores."""
    cfg = deepcopy(CONFIG if cfg is None else cfg)
    if cfg.get('modelo_precio') == 'heston':
        from alpaca_parte2 import analizar_heston
        return analizar_heston(cfg)
    opciones = deepcopy(PARTE2 if opciones is None else opciones)
    snapshot = resolver_snapshot(cfg)
    datos = _revisar_snapshot(snapshot, cfg)
    cfg.update(csv_snapshot=str(snapshot), graficar=False)
    tasa = Path(cfg["csv_tasa"])
    if not tasa.is_absolute():
        tasa = _AQUI / "datos" / tasa
    cfg["csv_tasa"] = str(tasa)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    out = Path(cfg["dir_salida"])
    if not out.is_absolute():
        out = _AQUI / out
    carpeta = out / stamp
    out = carpeta / 'detalle'
    out.mkdir(parents=True, exist_ok=False)
    advertencias = [
        "Un solo snapshot: comparacion in-sample, no backtest ni IS/OOS.",
        "Quotes indicativas y opciones americanas: BS europeo es benchmark, no precio ejecutable.",
        "Forward por paridad europea y puts de calibracion americanas: aproximaciones heredadas de parte 1.",
        "Sigma BS ATM por vencimiento tomada de la misma superficie; no es IV individual ni pronostico independiente.",
        "Carry q inferido y reinvertido; no reproduce dividendos discretos ni borrowing real.",
        "Vega IBT paralela recalibra la smile; no implementa gadgets/buckets locales Kani-Derman-Kamal.",
    ]
    meta = dict(fecha_ejecucion_utc=stamp, snapshot=str(snapshot), sha256_snapshot=_hash_archivo(snapshot),
                sha256_codigo_base=_hash_archivo(_AQUI / "ibt_mapf.py"),
                sha256_codigo_parte2=_hash_archivo(__file__),
                sha256_formulas=_hash_archivo(_AQUI / 'simulaciones' / 'modelos.py'),
                tasa=str(tasa), sha256_tasa=_hash_archivo(tasa) if tasa.is_file() else None,
                datos=datos, CONFIG=cfg, PARTE2=opciones, advertencias=advertencias,
                bibliografia=[dict(archivo=p.name, sha256=_hash_archivo(p)) for p in sorted((_AQUI / "Bibliografia esencial").glob("*.pdf"))])
    (out / "configuracion.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Analisis de {datos['fecha_ref']} | Sin simulaciones Monte Carlo", flush=True)
    comparaciones, diagnosticos, errores = [], [], {}
    for ticker in cfg["tickers"]:
        print(f"Calibrando y comparando {ticker}...", flush=True)
        try:
            res = parte1.procesar(ticker, cfg, verbose=False)
            cmp = comparar_modelos(res, cfg, opciones)
            comparaciones.append(cmp)
            res["tabla_N"].to_csv(out / f"calidad_arbol_{ticker}.csv", index=False)
            diagnosticos.append(dict(ticker=ticker, N=res["N"], S0=res["S0_eff"], r=res["r"],
                fuente_r=res["fuente_r"], arbol_confiable=bool(res["confiable"]),
                motivo=res["motivo_calidad"], contratos=len(cmp),
                bump_confiable=bool(cmp.bump_confiable.all()), motivo_bump=cmp.motivo_bump.iloc[0],
                pct_override=res["ibt"]["pct_override"], err_forward_max=res["diag"]["err_forward_max"]))
        except (ValueError, KeyError, FileNotFoundError, FloatingPointError, ArithmeticError) as exc:
            errores[ticker] = f"{type(exc).__name__}: {exc}"
            print(f"  {ticker}: {errores[ticker]}", flush=True)
    if comparaciones:
        comparacion = pd.concat(comparaciones, ignore_index=True)
        comparacion.to_csv(out / "comparacion_modelos.csv", index=False)
        _resumen(comparacion).to_csv(out / "resumen_modelos.csv", index=False)
        pd.DataFrame(diagnosticos).to_csv(out / "diagnosticos.csv", index=False)
    estado = dict(estado="completado" if not errores else "parcial" if comparaciones else "sin_resultados",
                  tickers_completados=[d["ticker"] for d in diagnosticos], errores=errores,
                  tickers_no_operables={d['ticker']:d['motivo'] for d in diagnosticos if not d['arbol_confiable']},
                  todos_los_arboles_confiables=bool(diagnosticos) and not errores and all(d['arbol_confiable'] for d in diagnosticos),
                  sensibilidades_no_disponibles={d["ticker"]: d["motivo_bump"] for d in diagnosticos if not d["bump_confiable"]},
                  alcance="comparacion_BS_IBT_sin_simulaciones", ordenes_enviadas=0)
    (out / "estado.json").write_text(json.dumps(estado, indent=2, ensure_ascii=False), encoding="utf-8")
    from salidas import guardar_resumen
    lineas = [f"ANALISIS - {datos['fecha_ref']} - {estado['estado']}"]
    lineas += [f"{d['ticker']}: {d['contratos']} contratos | modelo " +
               ('confiable' if d['arbol_confiable'] else 'NO confiable') for d in diagnosticos]
    lineas += [f"{t}: ERROR {e}" for t, e in errores.items()]
    lineas += ['Sin ordenes. Comparacion sobre una captura; no es backtest.',
               'Datos y diagnosticos completos: detalle/.']
    guardar_resumen(carpeta, lineas, 'analisis')
    print(f"Estado: {estado['estado']} | Resumen: Resultados/analisis.txt", flush=True)
    if not comparaciones:
        raise RuntimeError(f"No se pudo comparar ningun ticker. Revisar {out / 'estado.json'}")
    return carpeta


def cli(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--modo", choices=["analisis", "conexion", "actualizar", "paper", "monitoreo"],
                        help="Defecto: MODO_EJECUCION; --snapshot implica analisis local")
    parser.add_argument("--enviar", action=argparse.BooleanOptionalAction, default=None,
                        help="Permite ordenes PAPER y coberturas; --no-enviar fuerza vista previa")
    parser.add_argument("--cuenta-esperada", default=cuenta_paper(),
                        help="ID o numero de cuenta obtenido con --modo conexion")
    parser.add_argument("--presupuesto", type=float, help="Presupuesto USD; por defecto el del perfil elegido")
    parser.add_argument("--max-trades", type=int, help="Cupo diario; por defecto el del perfil elegido")
    parser.add_argument("--contratos", type=int, help="Cantidad por propuesta; por defecto la del perfil elegido")
    parser.add_argument("--ciclos", type=int, default=CICLOS)
    parser.add_argument("--continuo", action="store_true", help="Repite paper/monitoreo hasta Ctrl+C o DETENER_PAPER")
    parser.add_argument("--intervalo", type=int, default=INTERVALO_SEGUNDOS, help="Segundos objetivo entre inicios de ciclos")
    parser.add_argument("--feed", choices=["indicative", "opra"], default=FEED_OPCIONES)
    parser.add_argument("--modelo", choices=["bs", "heston", "ibt"], default=MODELO_PRECIO)
    parser.add_argument('--perfil',choices=list(PERFILES),default=PERFIL_PAPER,help='Perfil local PAPER: controlado (defecto) o riesgo con mayor tolerancia y presupuesto')
    parser.add_argument("--vencimiento", help="Fecha MAXIMA de vencimiento inclusive; evalua todos los plazos desde hoy")
    parser.add_argument("--snapshot", help="CSV local; por defecto busca la ultima captura completa")
    parser.add_argument("--tickers", nargs="+", help="Subconjunto de CONFIG['tickers']")
    parser.add_argument("--salida", help="Carpeta base para nuevas corridas")
    args = parser.parse_args(argv)
    modo = args.modo or ("analisis" if args.snapshot else MODO_EJECUCION)
    if args.enviar is None:
        args.enviar = ENVIAR_ORDENES if modo in ('paper','monitoreo') else False
    if args.snapshot and modo != "analisis":
        parser.error("--snapshot solo corresponde a --modo analisis; Alpaca exige descarga nueva")
    if args.enviar and modo not in ("paper", "monitoreo"):
        parser.error("--enviar solo se admite en paper/monitoreo")
    if args.continuo and modo not in ('paper','monitoreo'):
        parser.error('--continuo solo corresponde a paper/monitoreo')
    cfg = aplicar_perfil(deepcopy(CONFIG),args.perfil)
    if args.presupuesto is None:
        args.presupuesto = cfg.get('presupuesto_paper_usd',MAX_INVERSION_USD)
    if args.max_trades is None:
        args.max_trades = cfg.get('max_trades_paper',MAX_TRADES)
    if args.contratos is None:
        args.contratos = cfg.get('contratos_paper',CONTRATOS_POR_TRADE)
    if args.snapshot:
        cfg["csv_snapshot"] = str(Path(args.snapshot).resolve())
    if args.tickers:
        cfg["tickers"] = args.tickers
    if args.salida:
        cfg["dir_salida"] = str(Path(args.salida).resolve())
    if args.vencimiento:
        cfg["venc_objetivo"] = args.vencimiento
        cfg["vencimiento_maximo"] = args.vencimiento
    cfg["modelo_precio"] = args.modelo
    cfg['monitoreo_continuo']=args.continuo
    if modo == "analisis":
        return main(cfg)
    from alpaca_parte2 import ejecutar
    return ejecutar(cfg, modo=modo, enviar=args.enviar, cuenta_esperada=args.cuenta_esperada,
                    feed=args.feed, presupuesto=args.presupuesto, max_trades=args.max_trades,
                    contratos=args.contratos, ciclos=args.ciclos, intervalo=args.intervalo)


if __name__ == "__main__":
    cli()
