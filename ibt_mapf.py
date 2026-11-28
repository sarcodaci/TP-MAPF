# -*- coding: utf-8 -*-
"""
================================================================================
IMPLIED BINOMIAL TREE - DERMAN & KANI (1994)
Matematica Aplicada a Problemas Financieros - Grupo 4 (Oil & Gas Exploration)

Calibra un arbol binomial implicito sobre la superficie de volatilidad de
COP, DVN, EQT y VLO, y detecta senales de arbitraje contra bid/ask.

DECISIONES DE DISENO (declaradas explicitamente):

  D1. Smile AJUSTADA (no interpolada). El arbol se calibra contra una
      superficie suave. Los residuos respecto de esa superficie son la
      senal de mispricing. Si se interpolara, los residuos serian cero
      por construccion y no habria senal posible.

  D2. Los precios de calibracion se computan con la MISMA grilla que el
      nivel que se esta construyendo (n+1 pasos) y con el mismo centrado
      (S0). La recursion de Derman-Kani es una inversion algebraica EXACTA
      de ese arbol: si el target viene de una grilla distinta, se le pide
      reproducir un precio que ese arbol no puede representar y el error
      se acumula nivel a nivel.
      Verificado: con volatilidad constante, este esquema replica CRR con
      error 1e-15 y CERO overrides; con grilla fija de 300 pasos el error
      llega a 3.45 y aparecen 213 overrides (ver test_unitario()).
      La suavidad de la calibracion la aporta sigma(K,T), no el N.

  D3. FORWARD IMPLICITO en vez de spot + r + dividendos. El forward se
      extrae de paridad put-call, es model-free, y absorbe dividendos
      (incluidos los VROC variables), el desfasaje de fechas del archivo
      y la desactualizacion del spot registrado.

  D4. OVERRIDE de Derman-Kani ante nodos invalidos: se preserva el
      espaciado logaritmico del nivel anterior en lugar de abortar.
      Se cuenta y se reporta como diagnostico de calidad.

  D5. SENALES contra bid/ask, nunca contra el mid. El mid construye la
      smile; el arbitraje se declara solo si el precio del arbol sale
      del spread.

  D6. CONTROL DE CALIDAD CON CONSECUENCIAS. Los diagnosticos del arbol
      no solo se reportan: si un ticker no cumple max_override o
      tol_forward, sus ordenes se bloquean. Un arbol que el propio modelo
      declara no confiable no puede mandar ordenes al mercado.

DATOS DE ENTRADA (los genera descargar_datos.py en la carpeta datos/):
  - opciones_futuras_limpias.csv : cadena del dia con bid/ask (obligatorio)
  - tasa_libre_riesgo.csv        : T-bill 13 semanas (opcional; si falta,
                                   se usa CONFIG["r"] y se avisa)

LIMITACIONES DECLARADAS:
  - Sin costos de transaccion (ausentes tambien en CRR 1979, Rubinstein
    1994, Derman-Kani-Zou 1996 y Jackwerth-Rubinstein 1996).
  - MPC tiene solo 4 vencimientos cortos y sin semanales: se calibra con
    menos niveles y su superficie es menos confiable (ver REPORTE).
  - Quotes indicativas (Alpaca), no book firme.
  - Tasa plana: un solo r (T-bill 13 semanas) para todos los vencimientos.

HISTORIAL DE CAMBIOS:
  v2 (10-sep-2026) - limpieza + correcciones. Con las tres correcciones
  apagadas en CONFIG, los CSV de salida son identicos a la v1.
    C1. Bloqueo de ordenes de tickers con arbol no confiable (D6).
    C2. Tasa libre de riesgo real (T-bill) en lugar del placeholder 0.04.
    C3. No se generan ordenes sobre contratos que vencen antes del stop
        temporal (antes podian nacer con cero dias de vida).
    C4. El tope de riesgo de cartera se aplica sobre los 4 tickers juntos
        (antes se aplicaba por ticker: el total podia llegar a 4 x 6%).
    Limpieza: comentarios duplicados en CONFIG, rutas a la carpeta datos/,
    referencias al backtest corregidas (es Parte 1, no Parte 2).
================================================================================
"""

import os
import warnings
from configuracion_alpaca import cuenta_paper

import json
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt

from scipy.optimize import brentq

warnings.filterwarnings("ignore")


# ==============================================================================
# 0. CONFIGURACION
# ==============================================================================

# Ejecucion como ayer: conexion, analisis de CSV, paper o solo seguimiento.
MODO_EJECUCION = "paper"     # "conexion", "analisis", "paper", "monitoreo", "validacion"
ENVIAR_ORDENES = True          # Envio PAPER solo por activacion explicita.
CUENTA_PAPER_ESPERADA = cuenta_paper()
MAX_INVERSION_USD = None        # Sin tope local de primas; rige el broker.
MAX_TRADES = None               # Sin cupo local diario de aperturas.
CONTRATOS_POR_TRADE = None       # Cantidad automatica por liquidez y fondos.
CICLOS = 3
INTERVALO_SEGUNDOS = 300
FEED_OPCIONES = "indicative"    # OPRA requiere permisos; indicative es solo prueba.

CONFIG = {
    # --- Datos ---
    # Se buscan primero en la carpeta datos/ (ver ruta_dato).
    "csv_snapshot":   "opciones_futuras_limpias.csv",   # cadena con bid/ask
    "csv_tasa":       "tasa_libre_riesgo.csv",          # T-bill 13 semanas (C2)
    "csv_historico":  "opciones_limpias.csv",           # RESERVADO: panel diario
                                                        # para el backtest; este
                                                        # OHLC no reemplaza el panel de quotes de VALIDACION
    "tickers":        ["COP", "DVN", "EQT", "VLO"],
    "estrategia_paper": "mixta",   # "modelo_cubierto", "butterfly", "mixta"
    "butterfly_habilitada": True,
    "butterfly_max_paquetes": 1,
    "butterfly_max_abiertas": 3,
    "butterfly_presupuesto_usd": 1000.0,
    "butterfly_ganancia_min_usd": 5.0,
    "butterfly_comision_contrato": 0.65,
    "butterfly_stop_usd": 50.0,
    "butterfly_edad_quote_segundos": 60,
    "butterfly_desfase_segundos": 2,
    "butterfly_min_open_interest": 100,
    "cobertura_delta": True,        # Calcula/proyecta cobertura de fills propios.
    "tipos_opcion_cobertura": ["put"],  # Calls LONG sin hedge; puts LONG con acciones.
    "enviar_cobertura": True,       # Junto con ENVIAR_ORDENES, cubre fills en PAPER.
    "max_nocional_cobertura": None, # Sin tope local; fondos/permisos del broker.
    "max_edad_delta_segundos": 1200,

    # --- Fechas ---
    # El archivo trae valuation_date = 2026-09-09 pero las quotes son del
    # 2026-09-08. T se recalcula desde la fecha de la QUOTE (D3).
    "usar_quote_date": True,

    # --- Vencimiento objetivo comun a los 4 tickers ---
    "venc_objetivo":  "2026-12-18",

    # --- Tasa libre de riesgo (C2) ---
    # Se toma de csv_tasa, a la fecha de la quote. Este valor es SOLO el
    # respaldo si el archivo no existe (y el script lo avisa en pantalla).
    "usar_tasa_real": True,
    "r":              0.04,

    # --- Filtros de limpieza (capa 1) ---
    "spread_max":     0.25,     # spread relativo maximo
    "spread_abs_max": 0.004,    # o spread absoluto <= 0.4% del spot (ver cargar)
    "T_max":          0.60,     # vencimientos hasta ~7 meses
    "moneyness_min":  0.70,     # ln-moneyness: rango de strikes admisible
    "moneyness_max":  1.35,
    "iv_min":         0.05,
    "iv_max":         1.50,
    "min_size":       1,        # bid_size y ask_size minimos

    # --- Filtro de liquidez (capa 1b). DOS UMBRALES, ver seccion 3b ---
    # Nivel CALIBRACION: laxo. Se necesita ancho de superficie para ajustar
    # la smile; exigir liquidez de ejecucion aca deja la parabola sin alas.
    "liq_prof_calib":   2,      # min(bid_size, ask_size) minimo
    "liq_edad_max":     1,      # quote_age_days maximo (quote rancia = inutil)
    # Nivel EJECUCION: estricto. Solo estos contratos pueden generar orden.
    "liq_prof_exec":    5,      # profundidad minima cotizada de ambos lados
    "liq_spread_exec":  0.20,   # spread relativo maximo para mandar orden
    "liq_vol_exec":     1,      # daily_volume minimo (el contrato opero HOY)
    "liq_exigir_vol":   True,   # si False, se acepta volumen 0 en ejecucion

    # --- Calibracion ---
    "N_IV":           200,      # pasos CRR para invertir IV
    "grado_smile":    2,        # IV = a + b*x + c*x^2  en x = ln(K/F)
    "min_pts_smile":  5,        # puntos minimos por vencimiento
    "rango_x_min":    0.06,     # amplitud minima de moneyness para ajustar la smile

    # --- Arbol ---
    "eps_rel":        1e-9,     # tolerancia de cancelacion (ver seccion 9)
    "N_candidatos":   [8, 10, 12, 15, 18, 20, 25],   # se elige por calidad medida
    "max_override":   20.0,     # % maximo de nodos sobrescritos aceptable
    "tol_forward":    1e-6,     # error maximo del forward reproducido por el arbol
    # C1: si el arbol de un ticker no cumple max_override o tol_forward,
    # sus senales se reportan pero NO se convierten en ordenes (D6).
    "exigir_arbol_confiable": True,

    # --- Senales ---
    "umbral_senal":   0.02,     # 2% de edge minimo sobre el precio del arbol
    "spread_senal":   0.20,     # spread relativo maximo para operar

    # --- Gestion de riesgo / STOP LOSS (ver seccion 12b) ---
    "capital_paper":    100000.0,  # capital nocional de la cuenta paper
    "riesgo_por_trade": None,     # Sin presupuesto local por posicion.
    "riesgo_total_max": None,     # Sin presupuesto local agregado.
    "mult_contrato":    100,       # multiplicador estandar de opciones US
    "k_divergencia":    1.0,       # stop primario: 1x el edge inicial en contra
    "stop_pct_long":    0.50,      # tope: un long nunca arriesga mas del 50% de la prima
    "stop_mult_short":  2.50,      # tope: un short se recompra a lo sumo a 2.5x
    "tp_frac":          0.60,      # se toma ganancia al 60% del recorrido al arbol
    "dias_min_venc":    3,         # stop temporal: cerrar 3 dias antes del venc
    "exigir_vida_min":  True,      # C3: sin ordenes que venzan antes del stop temporal
    "p_be_max":         0.70,      # tasa de acierto de breakeven maxima admisible
    "max_contratos":    None,      # Sin tope local; cantidad por liquidez/fondos.

    # --- Salida ---
    "graficar":       True,
    "dir_salida":     ".",
}


# Los CSV se buscan en la carpeta datos/ y al lado de este archivo, no solo
# en el directorio de trabajo. Spyder suele arrancar con un cwd distinto y el
# script fallaba con FileNotFoundError aunque el CSV estuviera ahi.
_AQUI = os.path.dirname(os.path.abspath(__file__)) if "__file__" in dir() else "."


_AYUDA_PERMISOS = """
    El archivo EXISTE pero macOS no deja abrirlo (errno 1, EPERM).

    Esto NO es un error del script. macOS protege Downloads, Desktop y
    Documents con TCC: el interprete de Python que usa Spyder no tiene
    permiso para leer ahi. os.path.exists() da True porque el stat si
    esta permitido; lo que se bloquea es la apertura del archivo.

    Solucion mas rapida (Terminal):

        mkdir -p ~/mapf
        cp ~/Downloads/ibt_mapf*.py ~/mapf/
        cp ~/Downloads/opciones_futuras_limpias.csv ~/mapf/

    y despues abrir el .py desde ~/mapf y correrlo de ahi. La carpeta
    ~/mapf no esta protegida por TCC.

    Alternativa: System Settings > Privacy & Security > Full Disk Access,
    agregar Spyder, y reiniciar Spyder.

    Si el problema persiste, puede ser el atributo de cuarentena:

        xattr -d com.apple.quarantine ~/mapf/opciones_futuras_limpias.csv
"""


def ruta_dato(nombre, cfg=None):
    """
    Resuelve la ruta de un archivo de datos. Orden de busqueda:
      1. carpeta datos/ junto a este .py (donde escribe descargar_datos.py)
      2. ~/mapf/datos/
      3. directorio de trabajo, junto al .py y ~/mapf (ubicaciones de la v1)

    Verifica que el archivo se pueda ABRIR, no solo que exista. En macOS
    las dos cosas son distintas (ver _AYUDA_PERMISOS) y el fallo aparecia
    recien dentro de read_csv, ticker por ticker, con un mensaje que no
    decia que hacer.
    """
    mapf = os.path.expanduser(os.path.join("~", "mapf"))
    candidatos = [os.path.join(_AQUI, "datos", nombre),
                  os.path.join(mapf, "datos", nombre),
                  nombre, os.path.join(_AQUI, nombre),
                  os.path.join(mapf, nombre)]

    existen = [p for p in candidatos if os.path.exists(p)]
    if not existen:
        raise FileNotFoundError(
            f"No se encontro '{nombre}'. Buscado en:\n  " + "\n  ".join(candidatos))

    for p in existen:
        try:
            with open(p, "rb") as fh:
                fh.read(1)
            return p
        except PermissionError:
            continue
        except OSError as e:
            if e.errno != 1:
                raise
            continue

    raise PermissionError(f"'{existen[0]}' existe pero no se puede leer.\n" + _AYUDA_PERMISOS)


# ==============================================================================
# 0b. TASA LIBRE DE RIESGO (C2)
# ==============================================================================

def tasa_libre_riesgo(fecha_ref, cfg=CONFIG):
    """
    Devuelve (r, fuente): la tasa continua anual vigente a fecha_ref.

    Lee csv_tasa (columnas fecha, r_continua), que genera descargar_datos.py
    a partir del T-bill de 13 semanas. Se toma la ultima observacion con
    fecha <= fecha_ref: nunca una tasa posterior a la quote (lookahead).

    Si el archivo no existe o no tiene datos para esa fecha, se usa
    CONFIG["r"] y se devuelve la fuente "placeholder" para que quede a la
    vista en pantalla y en el reporte.
    """
    if not cfg.get("usar_tasa_real", True):
        return float(cfg["r"]), "placeholder: usar_tasa_real=False"
    try:
        t = pd.read_csv(ruta_dato(cfg["csv_tasa"], cfg), encoding="utf-8-sig")
        t["fecha"] = pd.to_datetime(t["fecha"])
        t = t[t["fecha"] <= pd.to_datetime(fecha_ref)].dropna(subset=["r_continua"])
        if t.empty:
            raise ValueError("sin datos a la fecha de la quote")
        fila = t.sort_values("fecha").iloc[-1]
        return float(fila["r_continua"]), f"T-bill 13s al {fila['fecha'].date()}"
    except FileNotFoundError:
        return float(cfg["r"]), f"placeholder: no se encontro {cfg['csv_tasa']}"
    except (PermissionError, ValueError, KeyError) as e:
        return float(cfg["r"]), f"placeholder: {str(e).splitlines()[0]}"


# ==============================================================================
# 1. UTILIDADES
# ==============================================================================

def anios(desde, hasta):
    """Tiempo en anios entre dos fechas (convencion actual/365)."""
    return (pd.to_datetime(hasta) - pd.to_datetime(desde)).days / 365.0


def log_moneyness(K, F):
    """x = ln(K/F). Centrado en el forward, no en el spot: hace que las
    smiles de distintos vencimientos sean comparables."""
    return np.log(np.asarray(K, dtype=float) / float(F))


# ==============================================================================
# 2. ARBOL CRR EN TERMINOS DEL FORWARD
#
# En lugar de S0 * e^{(r-q)dt} se usa el crecimiento implicito en el
# forward observado:  g = (F/S0)^(1/N).  Esto absorbe dividendos y carry
# sin necesidad de modelarlos (D3).
# ==============================================================================

def precio_crr(S0, F, K, r, sigma, T, N, tipo="call", americana=False):
    """
    Precio binomial CRR con deriva anclada al forward.

    S0        : spot efectivo (implicito, ver forward_curva)
    F         : forward al vencimiento T
    sigma     : volatilidad
    americana : si True, permite ejercicio anticipado
    """
    if T <= 0 or sigma <= 0 or N < 1:
        return np.nan

    dt = T / N
    u = np.exp(sigma * np.sqrt(dt))
    d = 1.0 / u
    g = (F / S0) ** (1.0 / N)          # crecimiento por paso implicito en el forward
    q = (g - d) / (u - d)              # probabilidad neutral al riesgo
    disc = np.exp(-r * dt)

    if not (0.0 < q < 1.0):
        return np.nan                  # el paso viola no-arbitraje para ese sigma

    j = np.arange(N + 1)
    ST = S0 * u ** j * d ** (N - j)    # precios terminales
    V = np.maximum(ST - K, 0.0) if tipo == "call" else np.maximum(K - ST, 0.0)

    if not americana:
        for _ in range(N):
            V = disc * ((1.0 - q) * V[:-1] + q * V[1:])
        return float(V[0])

    # Version americana: se compara continuar contra ejercer en cada nivel
    for n in range(N - 1, -1, -1):
        V = disc * ((1.0 - q) * V[:-1] + q * V[1:])
        j = np.arange(n + 1)
        Sn = S0 * u ** j * d ** (n - j)
        ejercicio = np.maximum(Sn - K, 0.0) if tipo == "call" else np.maximum(K - Sn, 0.0)
        V = np.maximum(V, ejercicio)

    return float(V[0])


def iv_crr(S0, F, K, r, T, precio, tipo="call", N=None, americana=False):
    """
    Volatilidad implicita BINOMIAL (no Black-Scholes).

    Se invierte con Brent. El sigma minimo se elige de modo que el paso
    binomial siga siendo valido: si sigma es demasiado chico, q se sale
    de (0,1) y el precio no esta definido.

    americana=True se usa SOLO para puts: la put americana vale mas que
    la europea, e invertirla con modelo europeo sobreestima sigma en toda
    el ala izquierda de la smile.
    """
    if T <= 0 or precio <= 0:
        return np.nan

    N = int(N or CONFIG["N_IV"])
    dt = T / N
    g = (F / S0) ** (1.0 / N)
    # sigma minimo tal que d < g < u  =>  sigma > |ln(g)| / sqrt(dt)
    s_min = max(1e-4, abs(np.log(g)) / np.sqrt(dt) + 1e-6)
    s_max = 3.0

    def error(s):
        p = precio_crr(S0, F, K, r, s, T, N, tipo, americana)
        return np.nan if not np.isfinite(p) else p - precio

    try:
        e_lo, e_hi = error(s_min), error(s_max)
        if not (np.isfinite(e_lo) and np.isfinite(e_hi)):
            return np.nan
        if e_lo * e_hi > 0:
            return np.nan          # el precio esta fuera del rango alcanzable
        return float(brentq(error, s_min, s_max, xtol=1e-8, maxiter=200))
    except Exception:
        return np.nan


# ==============================================================================
# 3. CARGA Y LIMPIEZA - CAPA 1: HIGIENE MECANICA
#
# Esta capa NO testea no-arbitraje. Solo descarta filas que son
# mecanicamente inutilizables: tipos mal parseados, quotes cruzadas,
# strikes o vencimientos invalidos, spreads impracticables.
# Mezclarla con la capa 2 destruye el analisis.
#
# 3b. LIQUIDEZ: mide profundidad, volumen y frescura de la quote, y define
#     dos umbrales distintos (calibracion vs ejecucion). Ver filtro_liquidez.
# ==============================================================================

def metricas_liquidez(df, cfg=CONFIG):
    """
    Agrega las columnas de liquidez. NO filtra: solo mide.

      profundidad : min(bid_size, ask_size). El lado corto del book es el que
                    manda: de nada sirve un ask de 500 contra un bid de 1.
      volumen_dia : contratos operados hoy. NaN significa que no opero: se
                    imputa 0, no se descarta, porque "no opero" es informacion.
      edad_quote  : dias de antiguedad de la quote.
      liq_score   : puntaje 0-1 para ordenar, no para filtrar.
    """
    df = df.copy()
    for c in ["bid_size", "ask_size", "daily_volume", "quote_age_days"]:
        if c not in df.columns:
            df[c] = np.nan
        df[c] = pd.to_numeric(df[c], errors="coerce")

    df["profundidad"] = df[["bid_size", "ask_size"]].min(axis=1)
    df["volumen_dia"] = df["daily_volume"].fillna(0.0)
    df["edad_quote"]  = df["quote_age_days"].fillna(99)

    # Puntaje compuesto. Cada componente se satura para que un solo eje muy
    # bueno no compense a otro muy malo.
    p_prof = np.clip(df["profundidad"] / 25.0, 0, 1)
    p_vol  = np.clip(np.log1p(df["volumen_dia"]) / np.log1p(500.0), 0, 1)
    p_spr  = np.clip(1.0 - df["spread_rel"] / cfg["spread_max"], 0, 1)
    df["liq_score"] = (0.4 * p_prof + 0.3 * p_vol + 0.3 * p_spr).round(4)

    return df


def filtro_liquidez(df, cfg=CONFIG):
    """
    Marca los DOS niveles de liquidez. Devuelve (df, resumen).

    Por que dos niveles y no uno:

      Un unico umbral obliga a elegir entre dos objetivos incompatibles.
      Para AJUSTAR LA SMILE hace falta ancho de moneyness: si se exige
      liquidez de ejecucion, sobreviven solo los strikes cerca del ATM y
      la parabola se ajusta sobre una ventana donde la curvatura no es
      identificable. Para MANDAR UNA ORDEN hace falta lo contrario: que
      exista contraparte al precio cotizado.

      Solucion: la superficie se calibra con el set laxo (liq_calib) y la
      senal solo se declara sobre el set estricto (liq_exec). Una senal
      sobre un contrato sin book es una senal que no se puede ejecutar, y
      en paper trading se llena igual, lo que produce un backtest
      optimista que no sobrevive a produccion.

      La profundidad ademas ACOTA EL TAMANO: no se pueden operar mas
      contratos que los cotizados del lado contrario (ver seccion 12b).
    """
    df = df.copy()

    df["liq_calib"] = (
        (df["profundidad"] >= cfg["liq_prof_calib"]) &
        (df["edad_quote"]  <= cfg["liq_edad_max"])
    )

    cond_exec = (
        (df["profundidad"]  >= cfg["liq_prof_exec"]) &
        (df["spread_rel"]   <= cfg["liq_spread_exec"]) &
        (df["edad_quote"]   <= cfg["liq_edad_max"])
    )
    if cfg["liq_exigir_vol"]:
        cond_exec &= (df["volumen_dia"] >= cfg["liq_vol_exec"])
    df["liq_exec"] = cond_exec

    resumen = {
        "n":            len(df),
        "calib":        int(df["liq_calib"].sum()),
        "exec":         int(df["liq_exec"].sum()),
        "prof_mediana": float(df["profundidad"].median()),
        "vol_mediano":  float(df["volumen_dia"].median()),
        "pct_sin_vol":  float((df["volumen_dia"] == 0).mean() * 100),
    }
    return df, resumen


# ==============================================================================
# 3c. CARGA
# ==============================================================================

def cargar(ruta, ticker, cfg=CONFIG):
    """Carga el snapshot y aplica higiene mecanica para un ticker."""
    df = pd.read_csv(ruta_dato(ruta, cfg), encoding="utf-8-sig")

    # --- El archivo contiene 4 tickers: filtrar es obligatorio ---
    df = df[df["underlying"] == ticker].copy()
    if df.empty:
        raise ValueError(f"No hay filas para {ticker}")

    log = {"crudo": len(df)}

    df["spot_registrado_tmp"] = pd.to_numeric(df["underlying_close"], errors="coerce").iloc[0]

    # --- Tipado ---
    for c in ["strike", "bid", "ask", "bid_size", "ask_size", "underlying_close"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["option_type"] = df["option_type"].astype(str).str.lower().str.strip()

    # --- Fechas: T se recalcula desde la QUOTE, no desde valuation_date ---
    fecha_ref = df["quote_date"].iloc[0] if cfg["usar_quote_date"] else df["valuation_date"].iloc[0]
    df["T"] = [anios(fecha_ref, e) for e in df["expiration_date"]]

    # --- Filtros mecanicos ---
    df = df.dropna(subset=["strike", "bid", "ask", "T"])
    df = df[df["option_type"].isin(["call", "put"])]
    df = df[(df["strike"] > 0) & (df["T"] > 0)]
    df = df[(df["bid"] > 0) & (df["ask"] > 0) & (df["ask"] >= df["bid"])]   # sin quotes cruzadas
    df = df[(df["bid_size"] >= cfg["min_size"]) & (df["ask_size"] >= cfg["min_size"])]
    log["tras_higiene"] = len(df)

    df["mid"] = (df["bid"] + df["ask"]) / 2.0
    df["spread_rel"] = (df["ask"] - df["bid"]) / df["mid"]
    df["spread_abs"] = (df["ask"] - df["bid"]) / df["spot_registrado_tmp"]

    # Filtro de spread DOBLE. Un filtro puramente relativo borra las alas:
    # una opcion OTM barata tiene spread relativo ancho por construccion
    # (0.05/0.20 = 25%) aunque su spread absoluto sea despreciable. Filtrar
    # solo por spread relativo dejaba la smile de COP ajustada sobre una
    # ventana de +/-3% de moneyness, donde una parabola no significa nada.
    df = df[(df["spread_rel"] <= cfg["spread_max"]) |
            (df["spread_abs"] <= cfg["spread_abs_max"])]
    log["tras_spread"] = len(df)

    df = df[df["T"] <= cfg["T_max"]]
    log["tras_plazo"] = len(df)

    # --- Capa 1b: liquidez (mide siempre, filtra solo al nivel calibracion) ---
    df = metricas_liquidez(df, cfg)
    df, log["liq"] = filtro_liquidez(df, cfg)
    df = df[df["liq_calib"]].copy()
    log["tras_liquidez"] = len(df)
    log["operables"] = int(df["liq_exec"].sum())

    if df.empty:
        raise ValueError(f"{ticker}: el filtro de liquidez dejo 0 contratos")

    df["spot_registrado"] = df["spot_registrado_tmp"]
    df = df.drop(columns=["spot_registrado_tmp"])
    df["fecha_ref"] = fecha_ref

    return df.reset_index(drop=True), log


# ==============================================================================
# 4. FORWARD IMPLICITO (D3)
#
# De paridad put-call:   C - P = e^{-rT} (F - K)
# Para cada strike con call Y put liquidas:  F_K = K + (C-P) e^{rT}
# Se toma la mediana ponderada cerca del ATM, donde el spread es menor.
#
# Esto es MODEL-FREE: no supone volatilidad, ni dividendos, ni proceso.
# ==============================================================================

def forward_implicito(df, r):
    """Forward implicito por vencimiento. Devuelve DataFrame T | F | n | disp."""
    filas = []

    for T, g in df.groupby("T"):
        c = g[g["option_type"] == "call"].groupby("strike")["mid"].mean()
        p = g[g["option_type"] == "put"].groupby("strike")["mid"].mean()
        ks = np.array(sorted(set(c.index) & set(p.index)))
        if len(ks) < 3:
            continue

        Fk = ks + (c.loc[ks].values - p.loc[ks].values) * np.exp(r * T)

        # Ponderar hacia el ATM: los strikes lejanos tienen spreads mas anchos
        S_ref = g["spot_registrado"].iloc[0]
        peso = np.exp(-((np.log(ks / S_ref)) ** 2) / (2 * 0.10 ** 2))
        orden = np.argsort(Fk)
        acum = np.cumsum(peso[orden]) / peso.sum()
        F = float(Fk[orden][np.searchsorted(acum, 0.5)])        # mediana ponderada

        filas.append({"T": float(T), "F": F, "n_strikes": len(ks),
                      "dispersion": float(np.std(Fk))})

    if not filas:
        raise ValueError("No se pudo extraer ningun forward implicito")

    return pd.DataFrame(filas).sort_values("T").reset_index(drop=True)


def forward_curva(fwd):
    """
    Curva F(T) continua por interpolacion lineal en log(F).
    Extrapola con pendiente constante. F(0) define el SPOT EFECTIVO,
    que reemplaza al underlying_close desactualizado del archivo.
    """
    T = fwd["T"].values
    lnF = np.log(fwd["F"].values)

    if len(T) == 1:
        S0_eff = float(np.exp(lnF[0]))
        return (lambda t: S0_eff), S0_eff

    pend_ini = (lnF[1] - lnF[0]) / (T[1] - T[0])
    pend_fin = (lnF[-1] - lnF[-2]) / (T[-1] - T[-2])
    lnF0 = lnF[0] - pend_ini * T[0]
    S0_eff = float(np.exp(lnF0))

    def F(t):
        t = float(t)
        if t <= T[0]:
            return float(np.exp(lnF0 + pend_ini * t))
        if t >= T[-1]:
            return float(np.exp(lnF[-1] + pend_fin * (t - T[-1])))
        return float(np.exp(np.interp(t, T, lnF)))

    return F, S0_eff


# ==============================================================================
# 5. LIMPIEZA - CAPA 2: NO-ARBITRAJE ESTATICO
#
# Distinta de la capa 1. Aca se testean condiciones que DEBEN cumplirse
# en cualquier mercado sin arbitraje, independientemente del modelo:
#
#   (a) Cotas:        max(disc*(F-K), 0) <= C <= disc*F
#   (b) Monotonia:    C decreciente en K,  P creciente en K
#   (c) Convexidad:   C y P convexas en K (mariposa >= 0)
#
# Las violaciones NO se corrigen: se marcan y se reportan. Una violacion
# real es arbitraje; en datos con quotes indicativas suele ser ruido.
# ==============================================================================

def no_arbitraje_estatico(df, F_curva, r):
    """
    Marca violaciones de no-arbitraje estatico.

    IMPORTANTE: los tests se aplican con TOLERANCIA DE SPREAD. Un mid es
    solo el centro de un intervalo [bid, ask]; declarar violacion porque
    dos mids se cruzan por centavos, cuando cualquier punto del spread
    cumple la condicion, produce falsos positivos masivos (en estos datos,
    ~85% de los contratos). Una violacion real exige que NINGUN precio
    dentro del spread satisfaga la condicion.
    """
    df = df.copy()
    for c in ["viol_cota", "viol_monot", "viol_convex"]:
        df[c] = False

    for (T, tipo), g in df.groupby(["T", "option_type"]):
        F = F_curva(T)
        disc = np.exp(-r * T)
        K = g["strike"].values

        # (a) Cotas: el intervalo [bid, ask] debe intersecar [lo, hi]
        if tipo == "call":
            lo = np.maximum(disc * (F - K), 0.0)
            hi = disc * F
        else:
            lo = np.maximum(disc * (K - F), 0.0)
            hi = disc * K
        df.loc[g.index, "viol_cota"] = (g["ask"].values < lo - 1e-8) | (g["bid"].values > hi + 1e-8)

        g2 = g.sort_values("strike")
        k, b, a = g2["strike"].values, g2["bid"].values, g2["ask"].values
        if len(k) < 3:
            continue

        # (b) Monotonia: violacion solo si es imposible dentro del spread.
        #     Call: C(K1) >= C(K2) para K1<K2  =>  viola si bid(K2) > ask(K1)
        if tipo == "call":
            mal = b[1:] > a[:-1] + 1e-8
        else:
            mal = b[:-1] > a[1:] + 1e-8
        marca = np.zeros(len(k), dtype=bool)
        marca[:-1] |= mal
        marca[1:] |= mal
        df.loc[g2.index, "viol_monot"] = marca

        # (c) Mariposa: el precio central mas bajo posible (bid) debe poder
        #     quedar por debajo de la combinacion mas alta posible (ask)
        conv = np.zeros(len(k), dtype=bool)
        for i in range(1, len(k) - 1):
            w = (k[i + 1] - k[i]) / (k[i + 1] - k[i - 1])
            if b[i] > w * a[i - 1] + (1 - w) * a[i + 1] + 1e-8:
                conv[i - 1:i + 2] = True
        df.loc[g2.index, "viol_convex"] = conv

    df["viol_alguna"] = df["viol_cota"] | df["viol_monot"] | df["viol_convex"]
    resumen = {k: int(df["viol_" + k].sum()) for k in ["cota", "monot", "convex"]}
    resumen["total"] = int(df["viol_alguna"].sum())
    return df, resumen


# ==============================================================================
# 6. EXTRACCION DE IV + SELECCION OTM
#
# Convencion Derman-Kani: la smile se arma con PUTS por debajo del forward
# y CALLS por encima, es decir siempre con la opcion OTM, que es la mas
# liquida y la que menos valor intrinseco tiene (y por lo tanto la que
# mejor informacion de volatilidad aporta).
#
# Puts: se invierten con CRR AMERICANO. Son americanas y valen mas que su
# equivalente europea; invertirlas con modelo europeo inflaria sigma en
# toda el ala izquierda.
# ==============================================================================

def extraer_iv(df, F_curva, S0_eff, r, cfg=CONFIG):
    """Agrega columnas iv, x (ln-moneyness), F, y marca los puntos de la smile."""
    df = df.copy()
    df["F"] = [F_curva(t) for t in df["T"]]
    df["x"] = np.log(df["strike"].values / df["F"].values)

    # Rango de moneyness admisible
    df = df[(df["strike"] / df["F"] >= cfg["moneyness_min"]) &
            (df["strike"] / df["F"] <= cfg["moneyness_max"])].copy()

    ivs = []
    for _, f in df.iterrows():
        americana = (f["option_type"] == "put")       # solo las puts
        ivs.append(iv_crr(S0_eff, f["F"], f["strike"], r, f["T"],
                          f["mid"], f["option_type"], cfg["N_IV"], americana))
    df["iv"] = ivs

    df = df.dropna(subset=["iv"])
    df = df[(df["iv"] >= cfg["iv_min"]) & (df["iv"] <= cfg["iv_max"])].copy()

    # Seleccion OTM
    df["en_smile"] = (((df["option_type"] == "put")  & (df["strike"] <= df["F"])) |
                      ((df["option_type"] == "call") & (df["strike"] >= df["F"])))

    return df.reset_index(drop=True)


# ==============================================================================
# 7. AJUSTE DE LA SMILE (D1)
#
# IV = a + b*x + c*x^2   con x = ln(K/F)
#
# Se prueban TRES funciones objetivo (robustez, en el espiritu de
# Rubinstein 1994) y se reporta la dispersion entre ellas:
#
#   - "ols"    : minimos cuadrados sobre IV, sin ponderar
#   - "vega"   : ponderado por vega (da peso a donde el precio es
#                sensible a la volatilidad, no a las alas ruidosas)
#   - "spread" : ponderado por 1/spread_relativo (privilegia las quotes
#                mas firmes)
#
# Si los tres coinciden, la smile es robusta. Si divergen, la calibracion
# depende de la funcion objetivo y hay que declararlo.
# ==============================================================================

def _vega_aprox(S0, F, K, r, sigma, T):
    """Vega por diferencias finitas sobre el CRR (evita usar Black-Scholes)."""
    h = 0.01
    p1 = precio_crr(S0, F, K, r, sigma + h, T, 100, "call")
    p0 = precio_crr(S0, F, K, r, max(sigma - h, 1e-4), T, 100, "call")
    if not (np.isfinite(p1) and np.isfinite(p0)):
        return 0.0
    return max((p1 - p0) / (2 * h), 0.0)


def ajustar_smile(df, S0_eff, r, objetivo="vega", cfg=CONFIG):
    """Ajusta un polinomio de IV vs x para cada vencimiento."""
    base = df[df["en_smile"]]
    coefs, info = {}, []

    for T, g in base.groupby("T"):
        g = g.sort_values("x")
        if len(g) < cfg["min_pts_smile"]:
            continue

        x, y = g["x"].values, g["iv"].values
        if x.max() - x.min() < cfg["rango_x_min"]:
            continue        # ventana demasiado angosta: la curvatura no es informativa

        if objetivo == "ols":
            w = np.ones(len(x))
        elif objetivo == "spread":
            w = 1.0 / np.maximum(g["spread_rel"].values, 1e-3)
        else:  # vega
            w = np.array([_vega_aprox(S0_eff, f["F"], f["strike"], r, f["iv"], f["T"])
                          for _, f in g.iterrows()])
            if w.sum() <= 0:
                w = np.ones(len(x))

        w = w / w.sum()
        grado = min(cfg["grado_smile"], len(x) - 1)
        c = np.polyfit(x, y, grado, w=np.sqrt(w))
        coefs[float(T)] = {"c": c, "x_min": float(x.min()), "x_max": float(x.max())}

        resid = y - np.polyval(c, x)
        info.append({"T": float(T), "n": len(x),
                     "rmse_iv": float(np.sqrt(np.mean(resid ** 2))),
                     "iv_atm": float(np.polyval(c, 0.0)),
                     "x_min": float(x.min()), "x_max": float(x.max())})

    if not coefs:
        raise ValueError("Ningun vencimiento tiene puntos suficientes para la smile")

    return coefs, pd.DataFrame(info)


# ==============================================================================
# 8. SUPERFICIE sigma(K,T)
#
# Interpola en T entre las smiles ajustadas. Extrapolacion PLANA en T:
# los primeros niveles del arbol piden volatilidad a plazos mas cortos
# que el vencimiento mas corto disponible, y extrapolar linealmente ahi
# puede devolver sigma negativo y romper todo el arbol.
#
# Se aplican piso y techo duros por la misma razon.
# ==============================================================================

def superficie_vol(coefs, F_curva, cfg=CONFIG):
    """
    Devuelve vol(K, T) continua y acotada.

    x = ln(K / F(T)): el moneyness se mide contra el forward de CADA
    vencimiento, lo que hace comparables smiles de plazos distintos.

    EXTRAPOLACION PLANA en ambas dimensiones. Fuera del rango de strikes
    observado, un polinomio de grado 2 diverge: en estos datos llegaba a
    IV > 140%, lo que produce targets de calibracion absurdos y degrada
    el arbol entero. Fuera del rango observado no hay informacion de
    mercado, y sostener el ultimo valor observado es la unica opcion
    honesta. Lo mismo en T por debajo del vencimiento mas corto.
    """
    tiempos = np.array(sorted(coefs))

    def _iv(t, x):
        d = coefs[t]
        xc = float(np.clip(x, d["x_min"], d["x_max"]))      # clamp en moneyness
        return float(np.polyval(d["c"], xc))

    def vol(K, T):
        x = np.log(float(K) / F_curva(T))
        vs = np.array([_iv(t, x) for t in tiempos])
        if T <= tiempos[0]:
            v = vs[0]
        elif T >= tiempos[-1]:
            v = vs[-1]
        else:
            v = np.interp(T, tiempos, vs)
        return float(np.clip(v, cfg["iv_min"], cfg["iv_max"]))

    return vol


# ==============================================================================
# 9. IMPLIED BINOMIAL TREE - DERMAN & KANI (1994)
#
# Induccion HACIA ADELANTE. Cada nodo nuevo se despeja de una unica
# ecuacion de pricing, usando como target el precio de una opcion con
# strike igual al nodo conocido del nivel anterior y vencimiento en el
# nivel nuevo.
#
# Ecuaciones (numeracion del paper):
#   (6)  nodo superior desde una call
#   (7)  q_i = (F_i - S_i) / (S_{i+1} - S_i)
#   (9)  nodo inferior desde una put
#   centrado logaritmico:  S_i * S_{i+1} = s_i^2
#
# Diferencia clave respecto de los codigos originales:
#   - Target de calibracion en la MISMA grilla y centrado que el nivel (D2).
#   - La deriva sale del forward observado (D3), no de e^{(r-q)dt}.
#   - Guarda de condicionamiento numerico en las alas.
#   - Ante un nodo invalido se aplica el OVERRIDE de Derman-Kani (D4).
#   - N se elige por calidad medida, no a mano (ver elegir_N).
# ==============================================================================

def construir_ibt(S0, F_curva, r, T, N, vol, cfg=CONFIG, tol=1e-12):
    """
    Arbol binomial implicito de Derman & Kani.

    Induccion HACIA ADELANTE: cada nodo del nivel n+1 se despeja de una
    unica ecuacion de pricing, cuyo target es una opcion con strike igual
    a un nodo conocido del nivel n y vencimiento en el nivel n+1.

    Ecuaciones (numeracion del paper de 1994):
        (6)  S_{i+1} = (A*S_i - B*s_i) / (A - B)        nodo superior, call
        (7)  q_i     = (F_i - S_i) / (S_{i+1} - S_i)    probabilidad
        (9)  S_i     = (B*s_i - A*S_{i+1}) / (B - A)    nodo inferior, put
    con  A = e^{r dt} * Opcion - Sigma_conocida  y  B = lambda_i * (F_i - S_vecino)

    Target de calibracion: CRR de n+1 pasos centrado en S0 (D2).
    Deriva: implicita en el forward observado (D3).
    Nodo invalido: OVERRIDE con espaciado logaritmico (D4), contado.
    """
    dt = T / N
    cap = np.exp(r * dt)
    desc = np.exp(-r * dt)

    S = [np.array([float(S0)])]
    Q, AD = [], [np.array([1.0])]
    ad = np.array([1.0])
    overrides = 0
    nodos = 0

    for n in range(N):
        s = S[-1]
        m = len(s)
        t_new = (n + 1) * dt
        F_new = F_curva(t_new)

        g = F_new / F_curva(n * dt)          # crecimiento forward del paso
        F = s * g                            # forward de cada nodo del nivel n

        nuevo = np.full(m + 1, np.nan)
        nodos += m + 1

        def target(K, tipo):
            """Precio de calibracion: MISMA grilla y centrado que el arbol (D2)."""
            return precio_crr(S0, F_new, K, r, vol(K, t_new), t_new,
                              n + 1, tipo, americana=False)

        # ---------- Centrado ----------
        if (m + 1) % 2 == 1:
            # Nivel impar: el nodo central se fija en S0
            c = (m + 1) // 2
            nuevo[c] = S0
            ini_up, ini_dn = c, c - 1
        else:
            # Nivel par: centrado logaritmico S_i * S_{i+1} = s_i^2
            i = m // 2
            C = target(s[i], "call")
            suma = np.sum(ad[i + 1:] * (F[i + 1:] - s[i])) if i + 1 < m else 0.0
            A = cap * C - suma
            den = ad[i] * F[i] - A
            arriba = s[i] * (A + ad[i] * s[i]) / den if abs(den) > 1e-14 else np.nan
            if (not np.isfinite(arriba)) or arriba <= F[i]:
                arriba = s[i] * np.exp(vol(s[i], t_new) * np.sqrt(dt))       # OVERRIDE
                arriba = max(arriba, F[i] * (1 + 1e-9))
                overrides += 1
            nuevo[i + 1] = arriba
            nuevo[i] = s[i] ** 2 / arriba
            ini_up, ini_dn = i + 1, i - 1

        # ---------- Nodos superiores: calibrados con CALLS ----------
        for i in range(ini_up, m):
            C = target(s[i], "call")
            suma = np.sum(ad[i + 1:] * (F[i + 1:] - s[i])) if i + 1 < m else 0.0
            A = cap * C - suma
            B = ad[i] * (F[i] - nuevo[i])
            den = A - B
            # Guarda de cancelacion. En las alas, cap*C y Sigma son ambos
            # diminutos y casi iguales: A = cap*C - Sigma pierde todos sus
            # digitos significativos. El criterio es RELATIVO al tamano de
            # los terminos que formaron la resta, no un piso absoluto: sobre
            # datos exactos (test_unitario) no se dispara nunca, y sobre
            # datos reales corta justo donde el resultado seria ruido de
            # punto flotante en vez de informacion de mercado.
            bien = (abs(A) > cfg["eps_rel"] * max(cap * C, suma, 1e-300)) and \
                   (abs(den) > cfg["eps_rel"] * max(abs(A), abs(B), 1e-300))
            cand = (A * nuevo[i] - B * s[i]) / den if (bien and abs(den) > 1e-300) else np.nan
            if (not np.isfinite(cand)) or cand <= max(nuevo[i], F[i]):
                cand = max(nuevo[i], F[i]) * np.exp(vol(s[i], t_new) * np.sqrt(dt))
                overrides += 1                                               # OVERRIDE (D4)
            nuevo[i + 1] = cand

        # ---------- Nodos inferiores: calibrados con PUTS ----------
        for i in range(ini_dn, -1, -1):
            P = target(s[i], "put")
            suma = np.sum(ad[:i] * (s[i] - F[:i])) if i > 0 else 0.0
            A = cap * P - suma
            B = ad[i] * (nuevo[i + 1] - F[i])
            den = B - A
            bien = (abs(A) > cfg["eps_rel"] * max(cap * P, suma, 1e-300)) and \
                   (abs(den) > cfg["eps_rel"] * max(abs(A), abs(B), 1e-300))
            cand = (B * s[i] - A * nuevo[i + 1]) / den if (bien and abs(den) > 1e-300) else np.nan
            if (not np.isfinite(cand)) or not (0 < cand < min(nuevo[i + 1], F[i])):
                cand = min(nuevo[i + 1], F[i]) * np.exp(-vol(s[i], t_new) * np.sqrt(dt))
                overrides += 1                                               # OVERRIDE (D4)
            nuevo[i] = max(cand, 1e-8)

        # ---------- Probabilidades, ecuacion (7) ----------
        ancho = nuevo[1:] - nuevo[:-1]
        q = (F - nuevo[:-1]) / np.where(ancho > 1e-14, ancho, np.nan)

        malos = ~np.isfinite(q) | (q <= 0) | (q >= 1)
        for i in np.where(malos)[0]:
            sig = vol(s[i], t_new)
            nuevo[i]     = min(nuevo[i],     F[i] * np.exp(-sig * np.sqrt(dt)))
            nuevo[i + 1] = max(nuevo[i + 1], F[i] * np.exp( sig * np.sqrt(dt)))
            q[i] = (F[i] - nuevo[i]) / (nuevo[i + 1] - nuevo[i])
            overrides += 1
        # Los nodos son compartidos: reparar uno altera tambien la rama vecina.
        # Recalcular TODAS las probabilidades con los nodos definitivos.
        q = (F - nuevo[:-1]) / (nuevo[1:] - nuevo[:-1])
        if np.any(~np.isfinite(q)) or np.any(q < 0) or np.any(q > 1):
            raise ValueError(f'Probabilidades invalidas tras reparar nivel {n+1}')

        if np.any(~np.isfinite(nuevo)) or np.any(nuevo <= 0) or np.any(np.diff(nuevo) <= 0):
            raise ValueError(f"Nodos invalidos irrecuperables en el nivel {n+1}")

        # ---------- Arrow-Debreu del nuevo nivel ----------
        ad_new = np.zeros(m + 1)
        ad_new[0] = desc * ad[0] * (1 - q[0])
        ad_new[-1] = desc * ad[-1] * q[-1]
        for i in range(1, m):
            ad_new[i] = desc * (ad[i - 1] * q[i - 1] + ad[i] * (1 - q[i]))

        S.append(nuevo); Q.append(q); AD.append(ad_new); ad = ad_new

    return {"S": S, "q": Q, "AD": AD, "dt": dt, "r": r, "T": T, "N": N,
            "S0": S0, "F_curva": F_curva, "overrides": overrides,
            "pct_override": 100.0 * overrides / max(nodos, 1)}


# ==============================================================================
# 10. VALUACION SOBRE EL ARBOL CALIBRADO
# ==============================================================================

def replicar_ibt(ibt, K, T, tipo="call", americana=False):
    """Replica de continuacion por nodo, con carry determinista implicito.

    delta_terminal=(Vu-Vd)/(Su-Sd). Las acciones actuales son
    delta_terminal*g/exp(r*dt): reinversion del carry hasta el proximo paso.
    Sin dividendos/carry adicional g=exp(r*dt) y ambas deltas coinciden.
    B es efectivo ACTUAL (no unidades de un ETF/bono comercial).
    """
    n = int(round(T / ibt['dt']))
    if tipo not in ('call','put') or n < 1 or n > ibt['N']:
        raise ValueError('Tipo/plazo fuera del arbol')
    payoff = lambda stock: np.maximum(stock-K,0) if tipo=='call' else np.maximum(K-stock,0)
    V = payoff(ibt['S'][n])
    cap = np.exp(ibt['r']*ibt['dt'])
    filas = []
    for j in range(n-1,-1,-1):
        sd, su = ibt['S'][j+1][:-1], ibt['S'][j+1][1:]
        spot = ibt['S'][j]
        g = ibt['F_curva']((j+1)*ibt['dt'])/ibt['F_curva'](j*ibt['dt'])
        if np.any(su<=sd) or not np.isfinite(g) or g<=0:
            raise ValueError('Nodos/carry invalidos para replicar')
        raw = (V[1:]-V[:-1])/(su-sd)
        delta = raw*g/cap
        bono = (V[:-1]-raw*sd)/cap
        cont = (V[:-1]*(1-ibt['q'][j])+V[1:]*ibt['q'][j])/cap
        intr = payoff(spot)
        ejercicio = (intr > cont+1e-10) if americana else np.zeros(len(spot),dtype=bool)
        error = delta*spot+bono-cont
        if not np.all(np.isfinite(error)) or np.max(np.abs(error))>1e-7*max(1,float(np.max(np.abs(cont)))):
            raise ValueError('La replica no coincide con la continuacion del arbol')
        for i in range(j+1):
            filas.append(dict(nivel=j,nodo=i,t=j*ibt['dt'],S=spot[i],valor=max(intr[i],cont[i]) if americana else cont[i],
                              continuacion=cont[i],delta=delta[i],delta_terminal=raw[i],B=bono[i],
                              carry_implicito=ibt['r']-np.log(g)/ibt['dt'],ejercicio=bool(ejercicio[i]),
                              error_replica=error[i],Su=su[i],Sd=sd[i],fu=V[i+1],fd=V[i]))
        V = np.maximum(cont,intr) if americana else cont
    return pd.DataFrame(filas).sort_values(['nivel','nodo']).reset_index(drop=True)


def costo_carry(caja, acciones, spot, dias, tasa_prestamo, tasa_deposito, tasa_short):
    """Costo USD: deuda menos interes de caja mas alquiler de acciones short.

    Tasas anuales simples ACT/365 asumidas, no tarifas consultadas al broker.
    Dividendos reales se contabilizan aparte al ocurrir.
    """
    valores=[caja,acciones,spot,dias,tasa_prestamo,tasa_deposito,tasa_short]
    if not np.isfinite(valores).all() or min(spot,dias,tasa_prestamo,tasa_deposito,tasa_short)<0:
        raise ValueError('Entradas de costos invalidas')
    return (max(-caja,0)*tasa_prestamo-max(caja,0)*tasa_deposito+max(-acciones,0)*spot*tasa_short)*dias/365


def valuar_ibt(ibt, K, T, tipo="call", americana=False):
    """Induccion hacia atras sobre el arbol ya calibrado."""
    dt = ibt["dt"]
    n = int(round(T / dt))
    if n < 1 or n > ibt["N"]:
        return np.nan

    ST = ibt["S"][n]
    V = np.maximum(ST - K, 0.0) if tipo == "call" else np.maximum(K - ST, 0.0)
    desc = np.exp(-ibt["r"] * dt)

    for j in range(n - 1, -1, -1):
        q = ibt["q"][j]
        V = desc * ((1 - q) * V[:-1] + q * V[1:])
        if americana:
            Sj = ibt["S"][j]
            ej = np.maximum(Sj - K, 0.0) if tipo == "call" else np.maximum(K - Sj, 0.0)
            V = np.maximum(V, ej)

    return float(V[0])


# ==============================================================================
# 11. DIAGNOSTICOS DEL ARBOL
#
# Un arbol que corre sin errores no es necesariamente un arbol correcto.
# Tres tests independientes:
#
#   (a) Arrow-Debreu:  sum(AD_n) debe igualar el bono cupon cero e^{-r t_n}
#   (b) Forward:       sum(AD_n * S_n) / sum(AD_n) debe igualar F(t_n)
#   (c) Reprice:       el arbol debe reproducir los precios de calibracion
#
#   (d) REGLA DEL DOS (Derman-Kani-Zou 1996): la volatilidad local varia
#       con el spot aproximadamente al DOBLE de velocidad que la implicita
#       con el strike. Si la pendiente medida se aleja mucho de 2, el
#       arbol calibrado no es consistente con la superficie que lo genero.
# ==============================================================================

def diagnosticos(ibt, coefs, cfg=CONFIG):
    """Tests de consistencia interna del arbol."""
    r, dt, N = ibt["r"], ibt["dt"], ibt["N"]
    F_curva = ibt["F_curva"]
    filas = []

    for n in range(1, N + 1):
        ad, Sn = ibt["AD"][n], ibt["S"][n]
        t = n * dt
        bono_arbol, bono_teor = ad.sum(), np.exp(-r * t)
        fwd_arbol = (ad * Sn).sum() / ad.sum()
        fwd_teor = F_curva(t)
        filas.append({
            "nivel": n, "t": t,
            "err_bono": bono_arbol / bono_teor - 1.0,
            "err_forward": fwd_arbol / fwd_teor - 1.0,
        })

    d = pd.DataFrame(filas)

    # ---- Regla del dos (Derman-Kani-Zou 1996) ----
    # La volatilidad LOCAL varia con el spot aproximadamente al DOBLE de
    # velocidad que la IMPLICITA con el strike. Se mide la local SOBRE EL
    # ARBOL ya construido: usar el polinomio de la smile para ambos lados
    # daria 2.0 por construccion y no probaria nada sobre el arbol.
    # Se promedia sobre varios niveles porque la vol local de un solo paso
    # binomial es ruidosa.
    razones = []
    for n_med in range(max(2, N // 3), max(3, N) + 1):
        Sn, Sant = ibt["S"][n_med], ibt["S"][n_med - 1]
        qn = ibt["q"][n_med - 1]
        t_ant = (n_med - 1) * dt
        F_ant = F_curva(t_ant)

        sl, xl = [], []
        for i in range(len(qn)):
            up = np.log(Sn[i + 1] / Sant[i])
            dn = np.log(Sn[i] / Sant[i])
            var = qn[i] * (1 - qn[i]) * (up - dn) ** 2
            if var > 0:
                sl.append(np.sqrt(var / dt))
                xl.append(np.log(Sant[i] / F_ant))
        if len(sl) < 5:
            continue
        sl, xl = np.array(sl), np.array(xl)
        centro = np.abs(xl) <= np.percentile(np.abs(xl), 60)   # zona informativa
        if centro.sum() < 4:
            continue
        pend_local = np.polyfit(xl[centro], sl[centro], 1)[0]

        t_smile = min(sorted(coefs), key=lambda t: abs(t - t_ant))
        pend_impl = np.polyval(np.polyder(coefs[t_smile]["c"]), 0.0)
        if abs(pend_impl) > 1e-4:
            razones.append(pend_local / pend_impl)

    regla = float(np.median(razones)) if razones else np.nan

    return {
        "err_bono_max":    float(d["err_bono"].abs().max()),
        "err_forward_max": float(d["err_forward"].abs().max()),
        "overrides":       ibt["overrides"],
        "pct_override":    ibt["pct_override"],
        "regla_dos":       float(regla) if np.isfinite(regla) else np.nan,
        "detalle":         d,
    }


def test_reprice(ibt, df, cfg=CONFIG):
    """
    Reprecia el set de calibracion.

    La metrica es el error en unidades de MEDIO SPREAD, no el error
    relativo. Sobre una opcion OTM barata, un error absoluto de centavos
    produce un error relativo enorme sin significar nada: lo que importa
    es si el precio del arbol cae dentro del bid-ask, porque esa es
    exactamente la condicion que define una senal.
    """
    dt = ibt["dt"]
    filas = []
    for _, f in df.iterrows():
        n = int(round(f["T"] / dt))
        if n < 1 or n > ibt["N"] or abs(n * dt - f["T"]) > dt * 0.5:
            continue
        am = (f["option_type"] == "put")
        p = valuar_ibt(ibt, f["strike"], n * dt, f["option_type"], americana=am)
        if not np.isfinite(p):
            continue
        semi = max((f["ask"] - f["bid"]) / 2.0, 1e-8)
        filas.append({"strike": f["strike"], "T": f["T"], "tipo": f["option_type"],
                      "bid": f["bid"], "ask": f["ask"], "mid": f["mid"], "arbol": p,
                      "err_semispread": (p - f["mid"]) / semi,
                      "dentro": bool(f["bid"] <= p <= f["ask"])})
    r = pd.DataFrame(filas)
    if len(r):
        r.attrs["pct_dentro"] = 100.0 * r["dentro"].mean()
        r.attrs["mediana_semispread"] = float(r["err_semispread"].abs().median())
    return r


def evaluar_calidad(dg, cfg=CONFIG):
    """
    C1 / D6: decide si el arbol es apto para mandar ordenes.

    Usa los MISMOS umbrales con los que elegir_N acepta un arbol
    (max_override y tol_forward). Antes, si ningun N los cumplia, elegir_N
    se quedaba con "el menos malo" y ese arbol generaba ordenes igual: en
    la corrida del 8-sep, 3 de las 4 ordenes eran de VLO, cuyo arbol tenia
    28.9% de overrides y error de forward de 4e-3.

    La regla del dos se sigue reportando pero no bloquea: es un
    diagnostico de consistencia, no un umbral con respaldo en el paper.
    Devuelve (confiable, motivo).
    """
    fallas = []
    if not np.isfinite(dg["pct_override"]) or dg["pct_override"] > cfg["max_override"]:
        fallas.append(f"overrides {dg['pct_override']:.1f}% > {cfg['max_override']:.0f}%")
    if not np.isfinite(dg["err_forward_max"]) or dg["err_forward_max"] > cfg["tol_forward"]:
        fallas.append(f"err forward {dg['err_forward_max']:.1e} > {cfg['tol_forward']:.0e}")
    return (len(fallas) == 0), "; ".join(fallas)


# ==============================================================================
# 12. DETECCION DE SENALES (D5)
#
# Regla: se compra solo si el arbol vale MAS que el ask; se vende solo si
# vale MENOS que el bid. Todo lo que cae dentro del spread es ruido, no
# senal. Se exige ademas un edge minimo y un spread maximo operable.
# ==============================================================================

def detectar_senales(ibt, df, coefs, cfg=CONFIG):
    """
    Compara el precio del arbol contra bid/ask y devuelve las senales.

    Solo se declaran senales dentro del rango de moneyness que efectivamente
    calibro la smile. Fuera de ese rango el arbol extrapola, y las
    diferencias contra el mercado miden la extrapolacion, no un mispricing:
    sin esta guarda las "senales" se agrupaban en las alas, que es
    exactamente donde el modelo es menos confiable.
    """
    dt = ibt["dt"]
    tiempos = np.array(sorted(coefs))
    filas = []

    # Solo contratos EJECUTABLES. Una senal sobre un contrato sin book es
    # una senal que no se puede mandar al mercado (ver filtro_liquidez).
    df = df[df.get("liq_exec", True)].copy()
    if df.empty:
        return pd.DataFrame()

    for _, f in df.iterrows():
        n = int(round(f["T"] / dt))
        if n < 1 or n > ibt["N"] or abs(n * dt - f["T"]) > dt * 0.5:
            continue
        am = (f["option_type"] == "put")
        teo = valuar_ibt(ibt, f["strike"], n * dt, f["option_type"], americana=am)
        if not np.isfinite(teo) or teo <= 0:
            continue

        # Guarda de extrapolacion
        t_cal = tiempos[np.argmin(np.abs(tiempos - f["T"]))]
        x = np.log(f["strike"] / f["F"])
        if not (coefs[t_cal]["x_min"] <= x <= coefs[t_cal]["x_max"]):
            continue

        if teo > f["ask"]:
            lado, edge = "COMPRAR", teo / f["ask"] - 1.0
        elif teo < f["bid"]:
            lado, edge = "VENDER", f["bid"] / teo - 1.0
        else:
            continue

        filas.append({
            "contrato": f.get("contract_symbol", ""),
            "quote_timestamp": f.get("quote_timestamp", ""),
            "source_feed": f.get("source_feed", ""),
            "modelo_fecha": str(f["fecha_ref"]),
            "venc": f["expiration_date"], "T": round(f["T"], 4),
            "tipo": f["option_type"], "strike": f["strike"],
            "bid": f["bid"], "ask": f["ask"], "arbol": round(teo, 4),
            "lado": lado, "edge": round(edge, 4),
            "spread_rel": round(f["spread_rel"], 4),
            "moneyness": round(f["strike"] / f["F"], 4),
            "viol_estatica": bool(f.get("viol_alguna", False)),
            "profundidad": float(f.get("profundidad", np.nan)),
            "volumen_dia": float(f.get("volumen_dia", np.nan)),
            "liq_score": float(f.get("liq_score", np.nan)),
            "x": round(float(np.log(f["strike"] / f["F"])), 4),
            "x_min_cal": round(float(coefs[t_cal]["x_min"]), 4),
            "x_max_cal": round(float(coefs[t_cal]["x_max"]), 4),
            "F": round(float(f["F"]), 4),
        })

    s = pd.DataFrame(filas)
    if s.empty:
        return s

    # Filtros de operabilidad
    s = s[(s["edge"] >= cfg["umbral_senal"]) &
          (s["spread_rel"] <= cfg["spread_senal"]) &
          (~s["viol_estatica"])]          # nunca operar sobre quotes que violan no-arbitraje

    s = s.sort_values("edge", ascending=False).reset_index(drop=True)
    for i, signal in s.iterrows():
        replica = replicar_ibt(ibt,signal['strike'],signal['T'],signal['tipo'],americana=signal['tipo']=='put')
        root = replica.iloc[0]
        s.loc[i,'delta_ibt'] = root['delta']
        s.loc[i,'B_ibt'] = root['B']
        s.loc[i,'replica_ejercicio'] = bool(root['ejercicio'])
        s.loc[i,'spot_arbol'] = root['S']
    return s


# ==============================================================================
# 12b. GESTION DE RIESGO: STOP LOSS, TAKE PROFIT Y TAMANO DE POSICION
#
# Una senal no es una operacion. Para llevarla a paper trading (IBKR /
# Alpaca) hacen falta cuatro numeros que el modelo NO da: precio de
# entrada, precio de salida por ganancia, precio de salida por perdida y
# cantidad de contratos. Esta seccion los produce.
#
# CUATRO STOPS, no uno. Cada uno cubre una forma distinta de estar
# equivocado:
#
#   S1. STOP DE DIVERGENCIA. Es el stop nativo del modelo. La tesis es
#       que el mercado converge al arbol: el edge inicial es la distancia
#       a recorrer. Si en vez de cerrarse esa distancia se ABRE en
#       k_divergencia veces el edge inicial, la tesis se esta rompiendo y
#       se sale. No se espera a perder toda la prima.
#
#       El stop nunca puede quedar DENTRO del spread. Si la distancia al
#       stop es menor que el ancho bid-ask, el rebote normal de la quota
#       lo dispara solo, sin que el mercado se haya movido. Por eso la
#       distancia efectiva es max(k*edge, spread).
#
#   S1b. TOPE DE CAPITAL. Cota superior sobre S1. En largos la perdida
#       esta acotada por la prima y se limita a stop_pct_long de ella. En
#       cortos la perdida NO esta acotada -una call vendida desnuda
#       pierde sin limite-, asi que la recompra a stop_mult_short veces
#       la prima cobrada es OBLIGATORIA. Se toma el mas cercano de los dos.
#
#   S2. STOP DE MODELO. La senal vale porque el strike cae dentro del
#       rango de moneyness que efectivamente calibro la smile. Si el
#       subyacente se mueve y el strike sale de [x_min, x_max], el arbol
#       pasa a extrapolar y la tesis original deja de existir. Se cierra
#       por invalidacion del modelo, no por perdida. Esto es exactamente
#       lo que Dumas-Fleming-Whaley (1998) muestran que falla fuera de
#       muestra: la superficie calibrada hoy no describe la de manana.
#
#   S3. STOP TEMPORAL. Cerca del vencimiento el gamma explota y el
#       spread se ensancha: el edge teorico se lo come la ejecucion. Se
#       cierra dias_min_venc dias antes, se gane o se pierda.
#
#   S4. STOP DE CONVERGENCIA (take profit). Cuando el precio recorrio
#       tp_frac del camino hacia el arbol, la tesis ya se cumplio.
#       Quedarse a esperar la convergencia total es apostar a otra cosa.
#
# CRITERIO DE ACEPTACION: no se usa "ratio beneficio/riesgo > 1". En una
# estrategia de convergencia el objetivo es una fraccion del edge y el
# stop es el edge entero, asi que el ratio es estructuralmente menor a 1
# y ese filtro rechazaria todo. Lo que se exige es que la TASA DE ACIERTO
# DE BREAKEVEN implicita, p_be = perdida / (perdida + ganancia), sea
# alcanzable. p_be es el porcentaje de trades ganadores necesario para no
# perder plata. Si p_be = 0.62, la estrategia necesita acertar mas del
# 62% de las veces. Esa tasa NO la da este modelo: hay que medirla en el
# backtest (puntos 6 y 7 de la consigna). Aca solo se descartan las operaciones cuyo
# breakeven exige una precision implausible (> p_be_max).
#
# TAMANO: el binding constraint es el MENOR de tres cotas.
#   (a) riesgo: perder el stop no puede costar mas que riesgo_por_trade
#   (b) liquidez: no se puede operar mas que la profundidad cotizada
#   (c) tope duro por posicion
# La cota (b) es la que conecta el filtro de liquidez con el riesgo: sin
# ella el sizing supone un book infinito y el backtest sale optimista.
# ==============================================================================

def plan_operativo(senales, ticker, cfg=CONFIG, fecha_ref=None, bloqueo=""):
    """
    Convierte senales en ordenes con stop loss, take profit y tamano.

    fecha_ref : fecha de la quote. Se usa para C3: un contrato que vence
                dentro de dias_min_venc dias no puede abrirse, porque su
                stop temporal ya estaria vencido al entrar.
    bloqueo   : si no esta vacio, ninguna senal de este ticker se opera
                (C1: arbol no confiable). Las filas se conservan con el
                motivo, para que el descarte quede documentado.

    Devuelve un DataFrame listo para cargar en el paper trading.
    """
    if senales is None or len(senales) == 0:
        return pd.DataFrame()

    mult = cfg["mult_contrato"]
    riesgo_max = (cfg['capital_paper']*cfg['riesgo_por_trade']
                  if cfg.get('riesgo_por_trade') is not None else float('inf'))
    filas = []

    for _, s in senales.iterrows():
        largo = (s["lado"] == "COMPRAR")

        # --- Entrada: se paga el ask o se cobra el bid. Nunca el mid. ---
        entrada = float(s["ask"]) if largo else float(s["bid"])
        if entrada <= 0:
            continue
        arbol = float(s["arbol"])

        # Edge en DOLARES por accion: la distancia que el modelo dice que
        # el mercado tiene que recorrer. Es la unidad natural del trade.
        edge_abs = abs(arbol - entrada)
        spread = float(s["ask"]) - float(s["bid"])

        # --- S1: distancia al stop de divergencia, nunca dentro del spread ---
        dist_stop = max(cfg["k_divergencia"] * edge_abs, spread)

        # --- S1b: tope de capital ---
        if largo:
            dist_stop = min(dist_stop, cfg["stop_pct_long"] * entrada)
            stop = entrada - dist_stop
        else:
            dist_stop = min(dist_stop, (cfg["stop_mult_short"] - 1.0) * entrada)
            stop = entrada + dist_stop

        if dist_stop <= 0 or stop <= 0:
            continue

        # --- S4: take profit por convergencia parcial ---
        dist_tp = cfg["tp_frac"] * edge_abs
        tp = entrada + dist_tp if largo else entrada - dist_tp
        if tp <= 0:
            continue

        perdida_contrato  = dist_stop * mult
        ganancia_contrato = dist_tp * mult
        politica, motivo_politica = None, ''
        if largo and cfg.get('politica_salida_unificada'):
            from politica_salida import construir_politica_long, limite_opcion
            try:
                ppind = s.get('ppind') if cfg.get('usar_ticks_contrato') else None
                entrada = float(limite_opcion(entrada, comprar=True, ppind=ppind))
                politica = construir_politica_long(entrada, s['bid'], s['ask'], arbol,
                    dict(cfg, margen_modelo_precio=s.get('margen_modelo_precio', 0), ppind=ppind))
                stop, tp = float(politica['stop_loss']), float(politica['take_profit'])
                perdida_contrato = float(politica['perdida_neta_usd'])
                ganancia_contrato = float(politica['objetivo_neto_usd'])
            except ValueError as exc:
                motivo_politica = str(exc)
        if perdida_contrato <= 0 or ganancia_contrato <= 0:
            continue

        rb = ganancia_contrato / perdida_contrato
        p_be = perdida_contrato / (perdida_contrato + ganancia_contrato)

        # --- Tamano: el minimo de las tres cotas ---
        prof = s.get("profundidad", np.nan)
        por_liquidez = int(np.floor(prof)) if np.isfinite(prof) else 1
        cotas = {'liquidez': por_liquidez}
        if np.isfinite(riesgo_max): cotas['riesgo']=int(np.floor(riesgo_max/perdida_contrato))
        if cfg.get('max_contratos') is not None: cotas['tope']=cfg['max_contratos']
        binding = min(cotas, key=cotas.get)
        contratos = max(0, min(cotas.values()))

        base = _fila_base(s, ticker, largo, entrada, stop, tp, arbol,
                          rb, p_be, contratos, mult, cfg)
        if politica:
            base.update({'politica_salida': json.dumps(politica),
                'riesgo_$': round(perdida_contrato * contratos, 2),
                'objetivo_$': round(ganancia_contrato * contratos, 2),
                'tipo_stop': 'v2: stop con holgura y TP neto compartido'})
            if 'ppind' in politica:base['ppind']=politica['ppind']
        if motivo_politica:
            filas.append({**base, 'cota_activa': binding, 'operar': False,
                          'motivo_no': motivo_politica})
            continue

        # --- C3: vida minima. Con dias_min_venc = 3, un contrato que vence
        #     el 11-sep cotizado el 8-sep tendria que cerrarse el mismo dia
        #     en que se abre. ---
        if cfg.get("exigir_vida_min", False) and fecha_ref is not None:
            vida = (pd.to_datetime(s["venc"]) - pd.to_datetime(fecha_ref)).days
            if vida <= cfg["dias_min_venc"]:
                filas.append({**base, "cota_activa": binding, "operar": False,
                              "motivo_no": f"vence antes del stop temporal "
                                           f"({vida}d de vida, stop a {cfg['dias_min_venc']}d)"})
                continue

        if contratos < 1:
            filas.append({**base, "cota_activa": binding, "operar": False,
                          "motivo_no": f"tamano 0 (limita {binding})"})
            continue

        operar = p_be <= cfg["p_be_max"]
        motivo = "" if operar else f"breakeven exige {p_be:.0%} de aciertos"
        filas.append({**base, "cota_activa": binding,
                      "operar": operar, "motivo_no": motivo})

    plan = pd.DataFrame(filas)
    if plan.empty:
        return plan

    # --- C1: bloqueo por arbol no confiable ---
    if bloqueo:
        vivas = plan["operar"]
        plan.loc[vivas, "motivo_no"] = bloqueo
        plan.loc[vivas, "operar"] = False

    # --- Cota por ticker: riesgo agregado <= riesgo_total_max ---
    # (la cota de CARTERA, sobre los 4 tickers juntos, se aplica en main
    #  con aplicar_tope_cartera: C4)
    # Se ordena por edge y se aceptan posiciones hasta agotar el presupuesto.
    tope_cartera = (cfg['capital_paper']*cfg['riesgo_total_max']
                    if cfg.get('riesgo_total_max') is not None else float('inf'))
    plan = plan.sort_values("edge", ascending=False).reset_index(drop=True)
    acum, aceptadas = 0.0, []
    for _, p in plan.iterrows():
        if not p["operar"]:
            aceptadas.append(False)
            continue
        if acum + p["riesgo_$"] <= tope_cartera:
            acum += p["riesgo_$"]
            aceptadas.append(True)
        else:
            aceptadas.append(False)
    plan["operar"] = aceptadas
    plan.loc[(~plan["operar"]) & (plan["motivo_no"] == ""), "motivo_no"] = \
        "excede el presupuesto de riesgo de cartera"
    plan.attrs["riesgo_comprometido"] = acum
    plan.attrs["tope_cartera"] = tope_cartera

    return plan


def aplicar_tope_cartera(plan, cfg=CONFIG):
    """
    C4: tope de riesgo sobre la cartera COMPLETA (los 4 tickers juntos).

    plan_operativo aplica riesgo_total_max ticker por ticker, asi que con 4
    tickers el riesgo total podia llegar a 4 x 6% = 24% del capital. Aca se
    recorre el plan conjunto por edge descendente y se aceptan ordenes
    hasta agotar el presupuesto. No reordena el DataFrame.
    """
    if plan is None or len(plan) == 0:
        return plan
    plan = plan.copy()
    tope = (cfg['capital_paper']*cfg['riesgo_total_max']
            if cfg.get('riesgo_total_max') is not None else float('inf'))
    acum = 0.0
    orden = plan["edge"].sort_values(ascending=False, kind="mergesort").index
    for i in orden:
        if not plan.at[i, "operar"]:
            continue
        if acum + plan.at[i, "riesgo_$"] <= tope:
            acum += plan.at[i, "riesgo_$"]
        else:
            plan.at[i, "operar"] = False
            plan.at[i, "motivo_no"] = "excede el presupuesto de riesgo de cartera"
    plan.attrs["riesgo_comprometido"] = acum
    plan.attrs["tope_cartera"] = tope
    return plan


def _fila_base(s, ticker, largo, entrada, stop, tp, objetivo, rb, p_be,
               contratos, mult, cfg):
    """Arma la fila del plan operativo (separado para no repetir codigo)."""
    perdida = abs(entrada - stop) * mult * contratos
    ganancia = abs(tp - entrada) * mult * contratos

    # S2: banda de spot dentro de la cual la senal sigue siendo valida.
    # Fuera de ella el strike sale del rango calibrado de la smile.
    F = s.get("F", np.nan)
    K = s["strike"]
    x_min, x_max = s.get("x_min_cal", np.nan), s.get("x_max_cal", np.nan)
    # x = ln(K/F) debe seguir en [x_min, x_max]  =>  F en [K/e^{x_max}, K/e^{x_min}]
    F_lo = K / np.exp(x_max) if np.isfinite(x_max) else np.nan
    F_hi = K / np.exp(x_min) if np.isfinite(x_min) else np.nan

    # S3: stop temporal
    venc = pd.to_datetime(s["venc"])
    cierre = venc - pd.Timedelta(days=cfg["dias_min_venc"])
    from politica_cobertura import requiere_cobertura
    cubrir=bool(cfg.get('cobertura_delta',True) and requiere_cobertura(s,cfg))

    return {
        "ticker": ticker,
        "delta_ibt": s.get('delta_ibt',np.nan), "B_ibt": s.get('B_ibt',np.nan),
        "acciones_cobertura": (-1 if largo else 1)*s.get('delta_ibt',np.nan)*mult*contratos if cubrir else 0.,
        "caja_replica_objetivo": (-1 if largo else 1)*s.get('B_ibt',np.nan)*mult*contratos if cubrir else 0.,
        "cobertura_acciones_habilitada": cubrir,
        "contrato": s["contrato"],
        "tipo": s["tipo"],
        "margen_modelo_precio": s.get('margen_modelo_precio', 0),
        "strike": K,
        "venc": s["venc"],
        "accion": "COMPRAR" if largo else "VENDER",
        "bid": s["bid"], "ask": s["ask"], "arbol": round(objetivo, 4),
        "edge": s["edge"],
        "entrada": round(entrada, 4),
        "take_profit": round(tp, 4),
        "stop_loss": round(stop, 4),
        "contratos": contratos,
        "riesgo_$": round(perdida, 2),
        "objetivo_$": round(ganancia, 2),
        "ratio_BR": round(rb, 2),
        "p_breakeven": round(p_be, 3),
        "dist_stop": round(abs(entrada - stop), 4),
        "semi_spread": round((s["ask"] - s["bid"]) / 2.0, 4),
        # S2 - banda de validez del modelo
        "spot_stop_inf": round(F_lo, 2) if np.isfinite(F_lo) else np.nan,
        "spot_stop_sup": round(F_hi, 2) if np.isfinite(F_hi) else np.nan,
        # S3 - stop temporal
        "cerrar_antes_de": cierre.date().isoformat(),
        # liquidez
        "profundidad": s.get("profundidad", np.nan),
        "volumen_dia": s.get("volumen_dia", np.nan),
        "spread_rel": s.get("spread_rel", np.nan),
        "moneyness": s.get("moneyness", np.nan),
        "tipo_stop": "S1 precio + S2 modelo + S3 tiempo + S4 convergencia",
    }


# ==============================================================================
# 13. GRAFICOS
# ==============================================================================

def graficar_smiles(df, coefs, ticker, cfg=CONFIG):
    """Smiles ajustadas vs IV de mercado, por vencimiento."""
    ts = sorted(coefs)[:6]
    n = len(ts)
    fig, axs = plt.subplots((n + 2) // 3, 3, figsize=(15, 4 * ((n + 2) // 3)))
    axs = np.atleast_1d(axs).ravel()

    for k, T in enumerate(ts):
        ax = axs[k]
        g = df[np.isclose(df["T"], T) & df["en_smile"]]
        for tipo, mk in [("call", "^"), ("put", "v")]:
            gg = g[g["option_type"] == tipo]
            ax.scatter(gg["x"], 100 * gg["iv"], s=22, marker=mk, alpha=.7, label=tipo)
        xs = np.linspace(g["x"].min(), g["x"].max(), 150) if len(g) else np.linspace(-.2, .2, 50)
        ax.plot(xs, 100 * np.polyval(coefs[T]["c"], np.clip(xs, coefs[T]["x_min"], coefs[T]["x_max"])),
                "k-", lw=2, label="ajuste")
        ax.axvline(0, color="gray", ls=":", lw=.8)
        ax.set_title(f"{ticker}  T={T:.4f}  ({T*365:.0f}d)")
        ax.set_xlabel("ln(K/F)"); ax.set_ylabel("IV (%)")
        ax.legend(fontsize=7); ax.grid(alpha=.3)

    for k in range(n, len(axs)):
        axs[k].axis("off")
    plt.suptitle(f"Volatility smiles - {ticker}", fontsize=13, y=1.0)
    plt.tight_layout()
    plt.savefig(os.path.join(cfg["dir_salida"], f"smiles_{ticker}.png"), dpi=110,
                bbox_inches="tight")
    plt.close()


def graficar_liquidez(df, ticker, cfg=CONFIG):
    """
    Diagnostico de liquidez: donde hay book de verdad y donde no.

    El panel de la izquierda es el que importa para leer las senales: si
    los contratos ejecutables estan todos pegados al ATM, cualquier senal
    en las alas es teorica.
    """
    fig, axs = plt.subplots(1, 3, figsize=(16, 4.5))

    ex = df[df["liq_exec"]]
    no = df[~df["liq_exec"]]

    axs[0].scatter(no["x"], no["T"] * 365, s=18, c="lightgray", label="no ejecutable")
    sc = axs[0].scatter(ex["x"], ex["T"] * 365, s=26, c=ex["liq_score"],
                        cmap="viridis", vmin=0, vmax=1, label="ejecutable")
    plt.colorbar(sc, ax=axs[0], label="liq_score")
    axs[0].axvline(0, color="gray", ls=":", lw=.8)
    axs[0].set_xlabel("ln(K/F)"); axs[0].set_ylabel("dias a vencimiento")
    axs[0].set_title(f"{ticker} - cobertura ejecutable")
    axs[0].legend(fontsize=8); axs[0].grid(alpha=.3)

    axs[1].scatter(df["x"], 100 * df["spread_rel"], s=16,
                   c=np.where(df["liq_exec"], "tab:green", "lightgray"))
    axs[1].axhline(100 * cfg["liq_spread_exec"], color="r", ls="--", lw=1,
                   label=f"limite {100*cfg['liq_spread_exec']:.0f}%")
    axs[1].set_xlabel("ln(K/F)"); axs[1].set_ylabel("spread relativo (%)")
    axs[1].set_title("Spread vs moneyness"); axs[1].legend(fontsize=8)
    axs[1].grid(alpha=.3); axs[1].set_ylim(0, min(100, 100 * df["spread_rel"].max() * 1.05))

    axs[2].scatter(df["profundidad"], np.log1p(df["volumen_dia"]), s=16,
                   c=np.where(df["liq_exec"], "tab:green", "lightgray"))
    axs[2].axvline(cfg["liq_prof_exec"], color="r", ls="--", lw=1)
    axs[2].set_xlabel("profundidad = min(bid_size, ask_size)")
    axs[2].set_ylabel("log(1 + volumen del dia)")
    axs[2].set_title("Profundidad vs volumen"); axs[2].grid(alpha=.3)

    plt.suptitle(f"Diagnostico de liquidez - {ticker}", fontsize=13)
    plt.tight_layout()
    plt.savefig(os.path.join(cfg["dir_salida"], f"liquidez_{ticker}.png"), dpi=110,
                bbox_inches="tight")
    plt.close()


def graficar_smiles_comparadas(res, cfg=CONFIG):
    """Las 4 smiles al vencimiento objetivo, superpuestas."""
    plt.figure(figsize=(11, 6))
    colores = {"COP": "tab:blue", "EQT": "tab:orange", "DVN": "tab:green", "VLO": "tab:red",
               "EOG": "tab:orange", "MPC": "tab:green"}

    for tk, R in res.items():
        ts = sorted(R["coefs"])
        t = min(ts, key=lambda x: abs(x - R["T_obj"]))
        d = R["coefs"][t]
        xs = np.linspace(d["x_min"], d["x_max"], 120)
        c = colores.get(tk, None)
        plt.plot(xs, 100 * np.polyval(d["c"], xs), lw=2.2, color=c,
                 label=f"{tk}  ({t*365:.0f}d)")
        g = R["df"][np.isclose(R["df"]["T"], t) & R["df"]["en_smile"]]
        plt.scatter(g["x"], 100 * g["iv"], s=14, alpha=.35, color=c)

    plt.axvline(0, color="gray", ls=":", lw=.9)
    plt.xlabel("ln(K/F)"); plt.ylabel("IV binomial (%)")
    plt.title("Smiles comparadas al vencimiento objetivo - Oil & Gas Exploration")
    plt.legend(); plt.grid(alpha=.3)
    plt.tight_layout()
    plt.savefig(os.path.join(cfg["dir_salida"], "smiles_comparadas.png"), dpi=110)
    plt.close()


def graficar_term_structure(res, cfg=CONFIG):
    """Estructura temporal de IV ATM de los 4 tickers."""
    plt.figure(figsize=(11, 5.5))
    for tk, R in res.items():
        ts = sorted(R["coefs"])
        iv = [100 * np.polyval(R["coefs"][t]["c"], 0.0) for t in ts]
        plt.plot([t * 365 for t in ts], iv, "o-", lw=2, ms=5, label=tk)
    plt.xlabel("dias a vencimiento"); plt.ylabel("IV ATM (%)")
    plt.title("Estructura temporal de volatilidad implicita ATM")
    plt.legend(); plt.grid(alpha=.3)
    plt.tight_layout()
    plt.savefig(os.path.join(cfg["dir_salida"], "term_structure.png"), dpi=110)
    plt.close()


def graficar_arbol(ibt, ticker, cfg=CONFIG, max_niveles=25):
    """Nube de nodos del arbol implicito."""
    N = min(ibt["N"], max_niveles)
    plt.figure(figsize=(11, 6))
    for n in range(N + 1):
        t = n * ibt["dt"]
        Sn = ibt["S"][n]
        plt.scatter([t] * len(Sn), Sn, s=6, c="steelblue", alpha=.55)
    ts = np.linspace(0, N * ibt["dt"], 100)
    plt.plot(ts, [ibt["F_curva"](t) for t in ts], "r-", lw=2, label="Forward implicito")
    plt.xlabel("t (anios)"); plt.ylabel("Precio del subyacente")
    plt.title(f"Implied Binomial Tree - {ticker}  (overrides: {ibt['overrides']})")
    plt.legend(); plt.grid(alpha=.3)
    plt.tight_layout()
    plt.savefig(os.path.join(cfg["dir_salida"], f"arbol_{ticker}.png"), dpi=110)
    plt.close()


def buscar_butterflies(df, cfg=CONFIG):
    """Exploracion de calls 1:-2:1. Cotiza a ask/bid, no envia ordenes.

    Perdida/ganancia son payoff al vencimiento del paquete intacto, sin gastos.
    No estima rentabilidad esperada ni sustituye el control de asignacion.
    """
    columnas = ['ticker','venc','ala_inferior','centro','ala_superior',
                'K1','K2','K3','debito','perdida_max_usd','ganancia_max_usd',
                'breakeven_inferior','breakeven_superior','paquetes_profundidad','estado']
    filas = []
    calls = df[(df['option_type']=='call') & df['liq_exec'] & ~df['viol_alguna']]
    for (ticker,venc), grupo in calls.groupby(['underlying','expiration_date']):
        grupo = grupo.sort_values('strike').drop_duplicates('strike')
        por_strike = {round(float(f['strike']),6):f for _,f in grupo.iterrows()}
        strikes = sorted(por_strike)
        for j,k2 in enumerate(strikes):
            for k1 in strikes[:j]:
                k3=round(2*k2-k1,6)
                if k3 not in por_strike:continue
                a,b,c = [por_strike[k] for k in (k1,k2,k3)]
                if float(b['days_to_expiry']) <= cfg['dias_min_venc']:continue
                debito=float(a['ask'])-2*float(b['bid'])+float(c['ask'])
                ancho=k2-k1
                if not np.isfinite(debito) or not 0 < debito < ancho:continue
                prof=min(float(a['ask_size']),float(b['bid_size'])/2,float(c['ask_size']))
                if not np.isfinite(prof) or prof<1:continue
                filas.append([ticker,venc,a['contract_symbol'],b['contract_symbol'],c['contract_symbol'],
                    k1,k2,k3,round(debito,4),round(debito*100,2),round((ancho-debito)*100,2),
                    round(k1+debito,4),round(k3-debito,4),int(prof),'exploracion_sin_envio'])
    return pd.DataFrame(filas,columns=columnas)


def elegir_N(S0, F_curva, r, T, vol, df_cal, candidatos, cfg=CONFIG):
    """
    Elige la cantidad de niveles del arbol por CALIDAD MEDIDA, no a mano.

    La recursion de Derman-Kani se vuelve inestable cuando el arbol se
    ensancha mas alla del rango de strikes cotizados: ahi la opcion de
    calibracion esta tan OTM que su precio es ruido numerico. El N maximo
    utilizable depende entonces de cada cadena, y fijarlo a ojo para los
    cuatro tickers seria arbitrario.

    Criterio de aceptacion: menos de max_override% de nodos sobrescritos
    y error de forward por debajo de tol_fwd. Entre los N aceptables se
    queda con el que reprecia mejor; si ninguno pasa, con el menos malo.
    """
    resultados = []
    for N in candidatos:
        try:
            ibt = construir_ibt(S0, F_curva, r, T, N, vol, cfg)
            dt = ibt["dt"]
            err_fwd = max(abs((ibt["AD"][n] * ibt["S"][n]).sum() / ibt["AD"][n].sum()
                              / F_curva(n * dt) - 1.0) for n in range(1, N + 1))
            rp = test_reprice(ibt, df_cal, cfg)
            dentro = rp.attrs.get("pct_dentro", 0.0) if len(rp) else 0.0
            resultados.append({"N": N, "ibt": ibt, "ovr": ibt["pct_override"],
                               "err_fwd": err_fwd, "dentro": dentro, "n_rep": len(rp)})
        except Exception:
            continue

    if not resultados:
        raise ValueError("Ningun N produjo un arbol valido")

    ok = [x for x in resultados
          if x["ovr"] <= cfg["max_override"] and x["err_fwd"] <= cfg["tol_forward"]]
    pool = ok if ok else resultados
    mejor = max(pool, key=lambda x: (x["dentro"], -x["ovr"]))
    return mejor, pd.DataFrame([{k: v for k, v in x.items() if k != "ibt"}
                                for x in resultados])


# ==============================================================================
# 14. PIPELINE POR TICKER
# ==============================================================================

def procesar(ticker, cfg=CONFIG, verbose=True):
    """Ejecuta el pipeline completo para un ticker. Devuelve dict de resultados."""
    P = lambda *a: print(*a) if verbose else None
    P("\n" + "=" * 78)
    P(f"  {ticker}")
    P("=" * 78)

    # --- 1. Carga + higiene mecanica (capa 1) ---
    df, log = cargar(cfg["csv_snapshot"], ticker, cfg)
    P(f"[1] Higiene   : {log['crudo']} -> {log['tras_higiene']} -> "
      f"{log['tras_spread']} (spread) -> {log['tras_plazo']} (plazo)")
    L = log["liq"]
    P(f"[1b] Liquidez : {log['tras_plazo']} -> {log['tras_liquidez']} calibrables | "
      f"{log['operables']} ejecutables | profundidad mediana {L['prof_mediana']:.0f} | "
      f"volumen mediano {L['vol_mediano']:.0f} | sin volumen {L['pct_sin_vol']:.0f}%")

    # --- 2. Tasa (C2) + forward implicito (model-free) ---
    r, fuente_r = tasa_libre_riesgo(df["fecha_ref"].iloc[0], cfg)
    fwd = forward_implicito(df, r)
    F_curva, S0_eff = forward_curva(fwd)
    spot_reg = df["spot_registrado"].iloc[0]
    P(f"[2] Forward   : spot registrado {spot_reg:.2f} -> spot efectivo {S0_eff:.2f} "
      f"({100*(S0_eff/spot_reg-1):+.2f}%) | {len(fwd)} vencimientos | "
      f"r = {r:.4f} ({fuente_r})")

    # --- 3. No-arbitraje estatico (capa 2) ---
    df, viol = no_arbitraje_estatico(df, F_curva, r)
    P(f"[3] No-arb    : cotas {viol['cota']} | monotonia {viol['monot']} | "
      f"convexidad {viol['convex']} | total {viol['total']}/{len(df)}")

    # --- 4. IV binomial + seleccion OTM ---
    df = extraer_iv(df, F_curva, S0_eff, r, cfg)
    P(f"[4] IV        : {len(df)} contratos invertidos | "
      f"{int(df['en_smile'].sum())} en la smile | "
      f"rango {df['iv'].min():.3f}-{df['iv'].max():.3f}")

    # --- 5. Smile con tres funciones objetivo (robustez) ---
    ajustes = {}
    for obj in ["ols", "vega", "spread"]:
        try:
            ajustes[obj] = ajustar_smile(df, S0_eff, r, obj, cfg)
        except Exception as e:
            P(f"    ! objetivo '{obj}' fallo: {e}")
    if "vega" not in ajustes:
        raise ValueError(f"{ticker}: no se pudo ajustar la smile")

    coefs, info = ajustes["vega"]        # el vega-ponderado es el de referencia
    tcom = set.intersection(*[set(c) for c, _ in ajustes.values()])
    disp = np.mean([np.std([np.polyval(ajustes[o][0][t]["c"], 0.0) for o in ajustes])
                    for t in tcom]) if tcom else np.nan
    P(f"[5] Smile     : {len(coefs)} vencimientos | RMSE IV medio "
      f"{info['rmse_iv'].mean():.4f} | dispersion entre objetivos {disp:.4f}")

    vol = superficie_vol(coefs, F_curva, cfg)

    # --- 6. Arbol implicito ---
    T_obj = anios(df["fecha_ref"].iloc[0], cfg["venc_objetivo"])
    mejor, tabla_N = elegir_N(S0_eff, F_curva, r, T_obj, vol,
                              df[df["en_smile"]], cfg["N_candidatos"], cfg)
    ibt, N = mejor["ibt"], mejor["N"]
    P(f"[6] Arbol     : T={T_obj:.4f} ({T_obj*365:.0f}d) | N={N} niveles "
      f"(elegido entre {cfg['N_candidatos']}) | overrides={ibt['overrides']} "
      f"({ibt['pct_override']:.1f}%)")

    # --- 7. Diagnosticos ---
    dg = diagnosticos(ibt, coefs, cfg)
    rp = test_reprice(ibt, df[df["en_smile"]], cfg)
    P(f"[7] Consist.  : err bono {dg['err_bono_max']:.2e} | "
      f"err forward {dg['err_forward_max']:.2e} | regla del dos {dg['regla_dos']:.2f}")
    if len(rp):
        P(f"    Reprice   : {len(rp)} contratos | {rp.attrs['pct_dentro']:.1f}% dentro "
          f"del bid-ask | error mediano {rp.attrs['mediana_semispread']:.2f} semi-spreads")

    # --- 7b. Control de calidad con consecuencias (C1 / D6) ---
    confiable, motivo_calidad = evaluar_calidad(dg, cfg)
    P(f"    Calidad   : arbol {'CONFIABLE' if confiable else 'NO CONFIABLE'}"
      + ("" if confiable else f" ({motivo_calidad})")
      + ("" if confiable or not cfg["exigir_arbol_confiable"]
         else " -> sus senales NO generan ordenes"))

    # --- 8. Senales ---
    sen = detectar_senales(ibt, df, coefs, cfg)
    P(f"[8] Senales   : {len(sen)} sobre contratos ejecutables"
      + (f" | mejor edge {sen['edge'].iloc[0]:.2%}" if len(sen) else ""))

    # --- 9. Plan operativo: stop loss, take profit y tamano ---
    bloqueo = "" if (confiable or not cfg["exigir_arbol_confiable"]) \
        else f"arbol no confiable: {motivo_calidad}"
    plan = plan_operativo(sen, ticker, cfg, fecha_ref=df["fecha_ref"].iloc[0],
                          bloqueo=bloqueo)
    n_ok = int(plan["operar"].sum()) if len(plan) else 0
    riesgo = plan.attrs.get("riesgo_comprometido", 0.0) if len(plan) else 0.0
    tope_texto=('sin tope local' if cfg.get('riesgo_total_max') is None
                else f"${cfg['capital_paper']*cfg['riesgo_total_max']:,.0f}")
    P(f"[9] Riesgo    : {n_ok} de {len(plan)} senales pasan el filtro de riesgo | "
      f"capital en riesgo ${riesgo:,.0f} de {tope_texto}")

    # --- 10. Graficos ---
    if cfg["graficar"]:
        graficar_smiles(df, coefs, ticker, cfg)
        graficar_arbol(ibt, ticker, cfg)
        graficar_liquidez(df, ticker, cfg)

    return {"ticker": ticker, "df": df, "tabla_N": tabla_N, "fwd": fwd, "F_curva": F_curva,
            "S0_eff": S0_eff, "spot_reg": spot_reg, "coefs": coefs,
            "info_smile": info, "dispersion_obj": disp, "vol": vol, "ibt": ibt,
            "diag": dg, "reprice": rp, "senales": sen, "plan": plan, "viol": viol,
            "log": log, "T_obj": T_obj, "N": N, "r": r, "fuente_r": fuente_r,
            "confiable": confiable, "motivo_calidad": motivo_calidad}


# ==============================================================================
# 15. TEST UNITARIO
#
# Con volatilidad CONSTANTE, el implied binomial tree debe reproducir el
# arbol CRR exactamente y no necesitar ningun override. Si este test falla,
# cualquier resultado posterior sobre datos reales carece de sentido.
#
# Este test fue el que detecto el error de diseno original: usando una
# grilla fija de 300 pasos para los precios de calibracion, el error de
# nodos llegaba a 3.45 con 213 overrides. Con la grilla igualada al nivel
# (n+1 pasos) el error es 1e-15 con cero overrides.
# ==============================================================================

def test_unitario(verbose=True):
    """Valida la recursion de Derman-Kani contra CRR con vol constante."""
    S0, r, T, sig = 100.0, 0.04, 0.5, 0.25
    F = lambda t: S0 * np.exp(r * t)
    vol = lambda K, t: sig
    ok_total = True

    if verbose:
        print("TEST UNITARIO - vol constante: el IBT debe replicar CRR")
    for N in [5, 10, 20, 40]:
        ibt = construir_ibt(S0, F, r, T, N, vol, CONFIG)
        u = np.exp(sig * np.sqrt(T / N))
        teor = np.sort(np.array([S0 * u ** (2 * j - N) for j in range(N + 1)]))
        err_nodos = float(np.max(np.abs(np.sort(ibt["S"][N]) / teor - 1)))
        err_px = max(abs(valuar_ibt(ibt, K, T, "call") -
                         precio_crr(S0, F(T), K, r, sig, T, N, "call"))
                     for K in [90, 100, 110])
        ok = (err_nodos < 1e-10) and (err_px < 1e-8) and (ibt["overrides"] == 0)
        ok_total &= ok
        if verbose:
            print(f"  N={N:2d}: nodos={err_nodos:.2e} precios={err_px:.2e} "
                  f"overrides={ibt['overrides']}  {'OK' if ok else 'FALLA'}")
    if verbose:
        print(f"  => {'TODOS OK' if ok_total else 'HAY FALLAS'}\n")
    return ok_total


# ==============================================================================
# 16. MAIN
# ==============================================================================

def main(cfg=CONFIG):
    res, errores = {}, {}

    for tk in cfg["tickers"]:
        try:
            res[tk] = procesar(tk, cfg)
        except Exception as e:
            errores[tk] = str(e)
            print(f"\n!!! {tk} FALLO: {e}")

    # ---------------- Guarda: ningun ticker sobrevivio ----------------
    # Sin esta guarda, el reporte seguia adelante sobre DataFrames vacios y
    # reventaba mas abajo con un KeyError que ocultaba la causa real.
    if not res:
        print("\n" + "=" * 78)
        print("  NINGUN TICKER SE PUDO PROCESAR")
        print("=" * 78)
        for tk, e in errores.items():
            print(f"  {tk}: {e}")
        msgs = " ".join(errores.values())
        if "not permitted" in msgs or "Errno 1" in msgs or "Permission" in msgs:
            print(_AYUDA_PERMISOS)
        elif "No se encontro" in msgs:
            print(f"\n  El CSV no esta ni en {os.getcwd()} ni en {_AQUI}.")
        return res

    # ---------------- Reporte comparativo ----------------
    print("\n" + "=" * 78)
    print("  REPORTE COMPARATIVO")
    print("=" * 78)

    filas = []
    for tk, R in res.items():
        filas.append({
            "ticker": tk,
            "spot_reg": round(R["spot_reg"], 2),
            "spot_eff": round(R["S0_eff"], 2),
            "n_contratos": len(R["df"]),
            "n_ejecutables": int(R["df"]["liq_exec"].sum()),
            "prof_med": int(R["log"]["liq"]["prof_mediana"]),
            "n_vencs": len(R["coefs"]),
            "N_arbol": R["N"],
            "iv_atm": round(R["info_smile"]["iv_atm"].mean(), 4),
            "rmse_iv": round(R["info_smile"]["rmse_iv"].mean(), 4),
            "disp_obj": round(R["dispersion_obj"], 4),
            "overrides": R["ibt"]["overrides"],
            "err_bono": f"{R['diag']['err_bono_max']:.1e}",
            "regla_2": round(R["diag"]["regla_dos"], 2),
            "senales": len(R["senales"]),
            "r": round(R["r"], 5),
            "arbol_confiable": R["confiable"],
        })
    comp = pd.DataFrame(filas)
    print(comp.to_string(index=False))

    # ---------------- Estructura temporal de IV ATM ----------------
    print("\n--- IV ATM por vencimiento (estructura temporal) ---")
    tt = {}
    for tk, R in res.items():
        tt[tk] = {round(t * 365): round(np.polyval(R["coefs"][t]["c"], 0.0), 4)
                  for t in sorted(R["coefs"])}
    print(pd.DataFrame(tt).sort_index().to_string())

    # ---------------- Valor relativo transversal ----------------
    print("\n--- Valor relativo: IV ATM al vencimiento objetivo ---")
    vr = []
    for tk, R in res.items():
        v = R["vol"](R["F_curva"](R["T_obj"]), R["T_obj"])
        vr.append({"ticker": tk, "iv_atm_objetivo": round(v, 4)})
    vr = pd.DataFrame(vr)
    if vr.empty:
        print("  (sin datos)")
        return res
    vr = vr.sort_values("iv_atm_objetivo", ascending=False)
    if len(vr) >= 2:
        med = vr["iv_atm_objetivo"].median()
        vr["desvio_vs_mediana"] = (vr["iv_atm_objetivo"] - med).round(4)
    print(vr.to_string(index=False))
    print("  (Los 4 comparten el factor crudo: dispersiones grandes son")
    print("   candidatas a estrategias de valor relativo dentro del sector.)")

    # ---------------- Senales ----------------
    print("\n--- SENALES OPERABLES (arbol fuera del bid/ask) ---")
    todas = pd.concat([R["senales"].assign(ticker=tk) for tk, R in res.items()
                       if len(R["senales"])], ignore_index=True) if res else pd.DataFrame()
    if len(todas):
        todas = todas.sort_values("edge", ascending=False)
        cols = ["ticker", "contrato", "venc", "tipo", "strike", "bid", "ask",
                "arbol", "lado", "edge", "moneyness"]
        print(todas[cols].head(20).to_string(index=False))
        todas.to_csv(os.path.join(cfg["dir_salida"], "senales.csv"), index=False)
        print(f"\n  {len(todas)} senales -> senales.csv")

        # Diagnostico: senales concentradas en un ala y un solo lado indican
        # que la parabola no captura la forma de la smile ahi, no un
        # mispricing real. Jackwerth (1997) generaliza el arbol para esto.
        for tk, g in todas.groupby("ticker"):
            if len(g) < 4:
                continue
            ala = (g["moneyness"] > 1.05).mean()
            lado = g["lado"].value_counts(normalize=True).iloc[0]
            if ala > 0.6 and lado > 0.8:
                print(f"  AVISO {tk}: {100*ala:.0f}% de las senales estan en el ala "
                      f"alta y {100*lado:.0f}% son del mismo lado. Revisar el ajuste "
                      f"de la smile ahi antes de operarlas.")
    else:
        print("  Sin senales por encima del umbral.")

    # ---------------- Plan operativo con stop loss ----------------
    print("\n" + "=" * 78)
    print("  PLAN OPERATIVO - ORDENES CON STOP LOSS")
    print("=" * 78)

    planes = [R["plan"] for R in res.values() if len(R.get("plan", []))]
    plan = pd.concat(planes, ignore_index=True) if planes else pd.DataFrame()
    plan = aplicar_tope_cartera(plan, cfg)                          # C4

    if len(plan):
        plan = plan.sort_values(["operar", "edge"], ascending=[False, False])
        cols = ["ticker", "contrato", "accion", "strike", "venc",
                "entrada", "take_profit", "stop_loss", "contratos",
                "riesgo_$", "objetivo_$", "p_breakeven", "cota_activa",
                "spot_stop_inf", "spot_stop_sup", "cerrar_antes_de"]
        vivas = plan[plan["operar"]]
        print(f"\n--- A EJECUTAR ({len(vivas)}) ---")
        if len(vivas):
            print(vivas[cols].to_string(index=False))
            print(f"\n  Capital en riesgo: ${vivas['riesgo_$'].sum():,.0f} "
                  f"({100*vivas['riesgo_$'].sum()/cfg['capital_paper']:.2f}% del capital)")
            print(f"  Objetivo agregado: ${vivas['objetivo_$'].sum():,.0f}")
            p_cart = vivas["riesgo_$"].sum() / (vivas["riesgo_$"].sum() +
                                                vivas["objetivo_$"].sum())
            print(f"  Tasa de acierto de breakeven de la cartera: {p_cart:.1%}")
            print("  (por debajo de esa tasa la estrategia pierde plata; medirla")
            print("   en el backtest, el modelo no la provee)")
            n_short = int((vivas["accion"] == "VENDER").sum())
            if n_short:
                print(f"\n  ATENCION: {n_short} posiciones vendidas. La perdida de una")
                print("  opcion vendida no esta acotada: el stop NO es opcional. Cargarlo")
                print("  como orden STOP en el broker en el mismo momento de abrir la")
                print("  posicion, no despues, y verificar el margen requerido.")
        else:
            print("  Ninguna senal pasa el filtro de riesgo.")

        desc = plan[~plan["operar"]]
        if len(desc):
            print(f"\n--- DESCARTADAS ({len(desc)}) ---")
            print(desc[["ticker", "contrato", "accion", "edge", "p_breakeven",
                        "contratos", "motivo_no"]].to_string(index=False))

        plan.to_csv(os.path.join(cfg["dir_salida"], "plan_operativo.csv"), index=False)
        print(f"\n  Plan completo -> plan_operativo.csv")
        print(f"  Stops: S1 divergencia ({cfg['k_divergencia']:.0f}x edge, nunca dentro "
              f"del spread) | S1b tope de capital (long {100*cfg['stop_pct_long']:.0f}% de la "
              f"prima / short {cfg['stop_mult_short']:.1f}x)")
        print(f"         S2 modelo (banda de spot) | S3 tiempo ({cfg['dias_min_venc']}d antes "
              f"del venc) | S4 convergencia ({100*cfg['tp_frac']:.0f}% del edge)")
    else:
        print("  Sin senales que convertir en ordenes.")

    # ---------------- Graficos comparados ----------------
    if cfg["graficar"] and res:
        graficar_smiles_comparadas(res, cfg)
        graficar_term_structure(res, cfg)

    # ---------------- Exportacion de datos ----------------
    comp.to_csv(os.path.join(cfg["dir_salida"], "reporte_comparativo.csv"), index=False)

    # IV punto por punto: es el insumo del informe y de la Parte 2
    iv_cols = ["underlying", "contract_symbol", "expiration_date", "option_type",
               "strike", "T", "F", "x", "iv", "en_smile", "bid", "ask", "mid",
               "spread_rel", "profundidad", "volumen_dia", "liq_score",
               "liq_exec", "viol_alguna"]
    datos_iv = pd.concat(
        [R["df"][[c for c in iv_cols if c in R["df"].columns]] for R in res.values()],
        ignore_index=True) if res else pd.DataFrame()
    if len(datos_iv):
        datos_iv.to_csv(os.path.join(cfg["dir_salida"], "datos_iv.csv"), index=False)

    # Parametros de la smile: a + b*x + c*x^2 por ticker y vencimiento
    ps = []
    for tk, R in res.items():
        for t, d in sorted(R["coefs"].items()):
            c2, c1, c0 = (list(d["c"]) + [0, 0, 0])[:3] if len(d["c"]) == 3 \
                else (0.0, d["c"][0], d["c"][1])
            ps.append({"ticker": tk, "T": round(t, 6), "dias": round(t * 365),
                       "a_nivel": round(c0, 6), "b_pendiente": round(c1, 6),
                       "c_curvatura": round(c2, 6),
                       "iv_atm": round(float(np.polyval(d["c"], 0.0)), 6),
                       "x_min": round(d["x_min"], 4), "x_max": round(d["x_max"], 4)})
    if ps:
        pd.DataFrame(ps).to_csv(os.path.join(cfg["dir_salida"], "parametros_smile.csv"),
                                index=False)

    # Curva de forwards implicitos
    fw = pd.concat([R["fwd"].assign(ticker=tk) for tk, R in res.items()],
                   ignore_index=True) if res else pd.DataFrame()
    if len(fw):
        fw.to_csv(os.path.join(cfg["dir_salida"], "forwards_implicitos.csv"), index=False)

    print("\n" + "=" * 78)
    print("  ARCHIVOS GENERADOS")
    print("=" * 78)
    for f in ["reporte_comparativo.csv", "datos_iv.csv", "parametros_smile.csv",
              "forwards_implicitos.csv", "senales.csv", "plan_operativo.csv",
              "smiles_comparadas.png", "term_structure.png"] + \
             [f"{p}_{tk}.png" for tk in res for p in ("smiles", "arbol", "liquidez")]:
        ruta = os.path.join(cfg["dir_salida"], f)
        if os.path.exists(ruta):
            print(f"  {f:<32} {os.path.getsize(ruta)/1024:8.1f} KB")

    # ---------------- Avisos de las correcciones ----------------
    no_conf = [tk for tk, R in res.items() if not R["confiable"]]
    if no_conf:
        estado = "BLOQUEADAS" if cfg["exigir_arbol_confiable"] else "NO bloqueadas (exigir_arbol_confiable=False)"
        print(f"\n  AVISO C1: arbol no confiable en {', '.join(no_conf)} -> ordenes {estado}")
    fuentes = {R["fuente_r"] for R in res.values()}
    if any(f.startswith("placeholder") for f in fuentes):
        print(f"  AVISO C2: se uso r = {cfg['r']} (placeholder). Correr descargar_datos.py "
              f"para generar {cfg['csv_tasa']}.")

    if errores:
        print("\n--- ERRORES ---")
        for tk, e in errores.items():
            print(f"  {tk}: {e}")

    return res


def recalibrar_para_paper(rows, cfg, destino):
    """Usa ESTE modelo y sus planes C1-C4, no la version anterior del bot."""
    from datetime import date, timedelta
    cfg=dict(cfg, csv_snapshot=str(destino/'snapshot_modelo.csv'), dir_salida=str(destino), graficar=False)
    if date.fromisoformat(cfg['venc_objetivo']) <= date.today():
        cfg['venc_objetivo']=(date.today()+timedelta(days=40)).isoformat()
    todas, planes, resumen = [], [], []
    for ticker in cfg['tickers']:
        try:
            r=procesar(ticker,cfg)
            r['tabla_N'].to_csv(destino/f'calidad_arbol_{ticker}.csv',index=False)
            if 'ibt' in r:
                replicas=[]
                aprobados=set(r['plan'].loc[r['plan']['operar'],'contrato']) if not r['plan'].empty else set()
                for sig in r['senales'].to_dict('records'):
                    if sig['contrato'] not in aprobados: continue
                    nodos=replicar_ibt(r['ibt'],sig['strike'],sig['T'],sig['tipo'],americana=sig['tipo']=='put')
                    nodos['contrato']=sig['contrato']
                    replicas.append(nodos)
                if replicas:
                    pd.concat(replicas,ignore_index=True).to_csv(destino/f'replicas_nodos_{ticker}.csv',index=False)
            r['df'].to_csv(destino/f'superficie_{ticker}.csv',index=False)
            if {'option_type','liq_exec','viol_alguna'}.issubset(r['df'].columns):
                butterflies=buscar_butterflies(r['df'],cfg)
                butterflies.to_csv(destino/f'butterflies_{ticker}.csv',index=False)
                print(f'[Butterfly] {ticker}: {len(butterflies)} butterflies de debito exploratorias; el ejecutor de inconsistencias usa butterflies_arbitraje.json.')
            resumen.append({'ticker':ticker,'confiable':r['confiable'],'motivo':r['motivo_calidad'],
                            'r':r['r'],'fuente_r':r['fuente_r']})
            filas=r['senales'].assign(ticker=ticker).to_dict('records')
            # Las posiciones abiertas necesitan delta aunque ya no tengan senal de entrada.
            from pathlib import Path
            import sqlite3, json
            db_path=Path(_AQUI)/'08_Paper_trading/paper_ordenes.sqlite3'
            conocidos=set()
            if db_path.exists() and 'ibt' in r:
                with sqlite3.connect(f'file:{db_path.as_posix()}?mode=ro',uri=True) as db:
                    conocidos={json.loads(x[0]).get('symbol') for x in db.execute('SELECT payload FROM ordenes')}
                presentes={f['contrato'] for f in filas}
                for _,qrow in r['df'].iterrows():
                    symbol=qrow.get('contract_symbol')
                    if symbol not in conocidos or symbol in presentes: continue
                    if not r['confiable']: continue
                    try:
                        root=replicar_ibt(r['ibt'],qrow['strike'],qrow['T'],qrow['option_type'],qrow['option_type']=='put').iloc[0]
                    except ValueError: continue
                    filas.append(dict(contrato=symbol,ticker=ticker,lado='MANTENER',
                                      delta_ibt=float(root.delta),B_ibt=float(root.B),
                                      replica_ejercicio=bool(root.ejercicio),quote_timestamp=qrow['quote_timestamp']))
            antiguas=[str(row['quote_timestamp']) for row in rows if row['underlying']==ticker]
            for fila in filas:
                fila['modelo_cotizacion_mas_antigua']=min(antiguas)
                fila['modelo_confiable']=bool(r['confiable'])
            todas.extend(filas)
            if not r['plan'].empty:planes.append(r['plan'])
        except Exception as exc:
            resumen.append({'ticker':ticker,'confiable':False,'motivo':str(exc)})
            print(f'{ticker} excluido: {exc}')
    plan=aplicar_tope_cartera(pd.concat(planes,ignore_index=True),cfg) if planes else pd.DataFrame()
    plan.to_csv(destino/'plan_operativo.csv',index=False)
    por_contrato={p['contrato']:p for p in plan.to_dict('records')}
    for fila in todas:
        p=por_contrato.get(fila['contrato'],{})
        fila['riesgo_aprobado']=bool(p.get('operar',False))
        fila['cantidad_plan']=int(p.get('contratos',0))
        fila['motivo_plan']=p.get('motivo_no','sin plan operativo')
        fila['stop_loss_plan']=p.get('stop_loss')
        fila['cerrar_antes_de']=p.get('cerrar_antes_de')
    pd.DataFrame(resumen).to_csv(destino/'calibracion.csv',index=False)
    pd.DataFrame(todas).to_csv(destino/'senales.csv',index=False)
    for lado,nombre in [('COMPRAR','senales_compra'),('VENDER','senales_venta')]:
        pd.DataFrame([f for f in todas if f['lado']==lado],columns=list(todas[0]) if todas else ['contrato','lado']).to_csv(destino/(nombre+'.csv'),index=False)
    return todas


def ejecutar_alpaca():
    """Compatibilidad: ambos accesos usan el adaptador actualizado de Parte 2."""
    from alpaca_parte2 import ejecutar
    cfg=dict(CONFIG,csv_tasa=os.path.join(_AQUI,'datos',CONFIG['csv_tasa']),
             riesgo_por_trade=None,riesgo_total_max=None,max_contratos=None,max_nocional_cobertura=None,
             modelo_precio='ibt',vencimiento_minimo='2026-12-01',horizonte_paper_dias=65,
             exigir_margen_numerico=True,stop_fallback=True)
    return ejecutar(cfg,modo=MODO_EJECUCION,enviar=ENVIAR_ORDENES,
                       cuenta_esperada=cuenta_paper(),feed=FEED_OPCIONES,
                       presupuesto=MAX_INVERSION_USD,max_trades=MAX_TRADES,contratos=CONTRATOS_POR_TRADE,
                       ciclos=CICLOS,intervalo=INTERVALO_SEGUNDOS)



# Evaluacion temporal offline: nunca conecta al broker.
VALIDACION = {
    "panel_csv": "",  # Opcional: mismas columnas del snapshot + snapshot_timestamp UTC.
    "glob_snapshots": "08_Paper_trading/**/snapshot_modelo.csv",
    "fraccion_is": 0.70,
    "min_dias": 10,
    "umbrales": [0.02, 0.05, 0.10],
    "min_compras_is": 1,
    "comision_contrato_lado": 0.65,
    "cubrir_delta": False, # Requiere underlying_bid/ask y delta diaria para abiertas.
    "tasa_borrowing": 0.10, # Supuestos anuales; no tarifas de Alpaca.
    "tasa_shorting": 0.03,
    "tasa_caja": 0.0,
    "comision_accion": 0.005,
    "max_edad_quote_segundos": 120,
    "horizonte_arbol_dias": 40,
    "salida": "07_In_sample_out_of_sample/resultados",
}


def cargar_panel_validacion(opciones):
    from pathlib import Path
    import re
    root = Path(_AQUI)
    frames = []
    if opciones['panel_csv']:
        frames = [pd.read_csv(root / opciones['panel_csv'])]
    else:
        for path in sorted(root.glob(opciones['glob_snapshots'])):
            corrida = path.parent.parent if path.parent.name == 'detalle' else path.parent
            # La carpeta de corrida identifica la captura, no la fecha del ultimo trade.
            if not re.fullmatch(r'\d{8}T\d{6}_\d+Z', corrida.name):
                raise ValueError(f'Captura sin timestamp verificable: {path}')
            frame = pd.read_csv(path)
            frame['snapshot_timestamp'] = pd.to_datetime(corrida.name, format='%Y%m%dT%H%M%S_%fZ', utc=True)
            # La carpeta se crea antes de descargar. La captura termina con la ultima quote.
            frame['snapshot_timestamp'] = max(frame['snapshot_timestamp'].iloc[0], pd.to_datetime(frame.quote_timestamp, utc=True).max())
            frames.append(frame)
    if not frames:
        raise ValueError('No hay snapshots. Configurar panel_csv o glob_snapshots en VALIDACION.')
    panel = pd.concat(frames, ignore_index=True)
    if 'underlying_timestamp' in panel:
        # Algunos archivos antiguos conservaron el timestamp completo, pero no
        # su fecha derivada. Recuperar SOLO desde esa observación, nunca desde
        # la fecha de la opción ni rellenando un precio desconocido.
        spot_ts=pd.to_datetime(panel['underlying_timestamp'],utc=True,errors='raise',format='ISO8601')
        fecha_spot=spot_ts.dt.tz_convert('America/New_York').dt.strftime('%Y-%m-%d')
        if 'underlying_price_date' not in panel:
            panel['underlying_price_date']=fecha_spot
            panel['fecha_spot_derivada_timestamp']=fecha_spot.notna()
        else:
            derivada=panel['underlying_price_date'].isna() & fecha_spot.notna()
            panel.loc[derivada,'underlying_price_date']=fecha_spot[derivada]
            panel['fecha_spot_derivada_timestamp']=derivada
    required = {'snapshot_timestamp', 'quote_timestamp', 'contract_symbol', 'underlying',
                'expiration_date', 'option_type', 'strike', 'bid', 'ask', 'bid_size',
                'ask_size', 'underlying_close', 'underlying_price_date'}
    missing = required - set(panel.columns)
    if missing:
        raise ValueError(f'Faltan columnas de quotes: {sorted(missing)}. OHLC no reemplaza bid/ask.')
    for col in ['snapshot_timestamp', 'quote_timestamp']:
        panel[col] = pd.to_datetime(panel[col], utc=True, errors='raise')
        if panel[col].isna().any():
            raise ValueError(f'Timestamps ausentes: {col}')
    panel['dia'] = panel.snapshot_timestamp.dt.tz_convert('America/New_York').dt.strftime('%Y-%m-%d')
    panel['quote_date'] = panel.quote_timestamp.dt.tz_convert('America/New_York').dt.strftime('%Y-%m-%d')
    if (panel.quote_timestamp > panel.snapshot_timestamp).any():
        raise ValueError('El panel contiene quotes posteriores a su captura')
    if (pd.to_datetime(panel.underlying_price_date).dt.strftime('%Y-%m-%d') != panel.dia).any():
        raise ValueError('El subyacente debe corresponder al dia de captura')
    for col in ['bid','ask','bid_size','ask_size','strike','underlying_close']:
        panel[col] = pd.to_numeric(panel[col], errors='raise')
        if not np.isfinite(panel[col]).all() or (panel[col] < 0).any():
            raise ValueError(f'Numeros invalidos: {col}')
    if panel.duplicated(['snapshot_timestamp','contract_symbol']).any():
        raise ValueError('Contratos duplicados dentro de una captura')
    panel['valuation_date'] = panel.dia
    panel['quote_age_days'] = (pd.to_datetime(panel.dia)-pd.to_datetime(panel.quote_date)).dt.days
    return panel.sort_values(['snapshot_timestamp','contract_symbol']).reset_index(drop=True)


def separar_validacion(panel, fraccion, min_dias):
    fechas = sorted(panel.dia.unique())
    if not 0 < fraccion < 1 or min_dias < 2:
        raise ValueError('Revisar fraccion_is y min_dias')
    corte = int(len(fechas)*fraccion)
    if len(fechas) < min_dias or corte < 1 or corte >= len(fechas):
        raise ValueError(f'Hay {len(fechas)} fechas; se requieren al menos {min_dias} para IS/OOS.')
    return panel[panel.dia.isin(fechas[:corte])].copy(), panel[panel.dia.isin(fechas[corte:])].copy()


def simular_validacion(panel, planes, cfg, opciones):
    """Replay de quotes; fills hipoteticos, sin modelar cola ni latencia del broker.

    DAY expira al cambiar el dia. Posiciones persisten, con stop/precio y fecha.
    No se usan highs/lows ni la quote que produjo la senal como evidencia de fill.
    """
    from decimal import Decimal, ROUND_FLOOR
    cash = float(cfg['capital_paper'])
    comision = opciones['comision_contrato_lado']
    posiciones, pendientes, intentos = {}, {}, set()
    eventos, curva = [], []
    dia_previo = None
    for ts, foto in panel.groupby('snapshot_timestamp', sort=True):
        dia = foto.dia.iloc[0]
        if dia != dia_previo:
            for symbol in pendientes:
                eventos.append(dict(fecha=str(ts), contrato=symbol, evento='expirada_DAY'))
            pendientes.clear()
            dia_previo = dia
        quotes = {}
        for q in foto.to_dict('records'):
            if (0 <= (ts-q['quote_timestamp']).total_seconds() <= opciones['max_edad_quote_segundos']
                    and q['quote_date'] == dia and 0 < q['bid'] <= q['ask']):
                quotes[q['contract_symbol']] = q
        # Salidas de posiciones existentes antes de procesar nuevas compras.
        for symbol, p in list(posiciones.items()):
            q = quotes.get(symbol)
            if not q:
                continue
            p['marca'], p['marca_ts'] = q['bid'], ts
            if q['quote_timestamp'] <= p['fill_ts']:
                continue
            if p.get('politica_salida'):
                from politica_salida import evaluar_politica_long
                from plazos_opciones import debe_cerrar
                temporal = debe_cerrar(p['venc'], cfg, ts.to_pydatetime()) if p.get('venc') else dia >= p['cierre']
                decision = evaluar_politica_long(p['limite'], q['bid'], p['politica_salida'],
                    temporal=temporal, cerrar_por_perdida=cfg.get('cerrar_por_perdida', True))
                motivo = decision['motivo']
                edad_quote = (ts - q['quote_timestamp']).total_seconds()
                if motivo != 'stop_loss':
                    p.pop('confirmacion_stop', None)
                if not motivo or edad_quote > cfg.get('max_edad_quote_salida', 60):
                    continue
                riesgo_salida = motivo in ('stop_loss', 'cierre_temporal')
                spread = (q['ask'] - q['bid']) / ((q['ask'] + q['bid']) / 2)
                if not riesgo_salida and (spread > cfg.get('liq_spread_exec', .25)
                        or q['bid_size'] < max(p['cantidad'], cfg.get('liq_prof_exec', 2))):
                    continue
                necesarias = cfg.get('confirmaciones_stop', 1)
                emergencia_pct = cfg.get('stop_emergencia_pct', .10)
                emergencia = emergencia_pct > 0 and q['bid'] <= p['stop'] * (1 - emergencia_pct)
                if motivo == 'stop_loss' and not emergencia and necesarias > 1:
                    anterior = p.get('confirmacion_stop')
                    cuenta = 1
                    if anterior:
                        diferencia = (q['quote_timestamp'] - anterior[0]).total_seconds()
                        cuenta = anterior[1] if diferencia <= 0 else (anterior[1] + 1 if diferencia <= cfg.get('max_edad_quote_salida', 60) else 1)
                    p['confirmacion_stop'] = (q['quote_timestamp'], cuenta)
                    if cuenta < necesarias:
                        continue
                else:
                    p.pop('confirmacion_stop', None)
                cantidad = min(p['cantidad'], int(q['bid_size'])) if riesgo_salida and cfg.get('salida_riesgo_parcial', True) else p['cantidad']
                if cantidad < 1 or q['bid_size'] < cantidad:
                    continue
                costo_asignado = p['costo'] * cantidad / p['cantidad']
                ingreso = float(decision['limite']) * 100 * cantidad - comision * cantidad
                cash += ingreso
                eventos.append(dict(fecha=str(ts), contrato=symbol, evento='venta_simulada',
                    cantidad=cantidad, precio=float(decision['limite']), pnl=ingreso-costo_asignado,
                    motivo_cierre=motivo, politica_version=2, cierre_completo=cantidad == p['cantidad']))
                p['cantidad'] -= cantidad
                p['costo'] -= costo_asignado
                if p['cantidad'] == 0:
                    del posiciones[symbol]
                continue
            if q['bid'] <= p['stop'] or dia >= p['cierre']:
                if q['bid_size'] >= p['cantidad']:
                    ingreso = q['bid']*100*p['cantidad']-comision*p['cantidad']
                    cash += ingreso
                    eventos.append(dict(fecha=str(ts), contrato=symbol, evento='venta_simulada',
                                        cantidad=p['cantidad'], precio=q['bid'], pnl=ingreso-p['costo']))
                    del posiciones[symbol]
        for symbol, p in list(pendientes.items()):
            q = quotes.get(symbol)
            if (q and q['quote_timestamp'] > p['creada'] and q['ask'] <= p['limite']
                    and q['ask_size'] >= p['cantidad']):
                cash -= p['costo']
                posiciones[symbol] = dict(p, marca=q['bid'], marca_ts=ts, fill_ts=q['quote_timestamp'])
                eventos.append(dict(fecha=str(ts), contrato=symbol, evento='compra_simulada',
                                    cantidad=p['cantidad'], precio=p['limite']))
                del pendientes[symbol]
        for p in planes.get(ts, []):
            symbol = p['contrato']
            if not p['operar'] or p['accion'] != 'COMPRAR' or symbol in posiciones or symbol in pendientes or (dia,symbol) in intentos:
                continue
            q = quotes.get(symbol)
            if not q or p['arbol']/q['ask']-1 < cfg['umbral_senal']:
                continue
            tick = Decimal('.05') if q['ask'] < 3 else Decimal('.10')
            limite = float((Decimal(str(q['ask']))/tick).to_integral_value(rounding=ROUND_FLOOR)*tick)
            politica = None
            if cfg.get('politica_salida_unificada'):
                from politica_salida import construir_politica_long, limite_opcion
                try:
                    ppind = p.get('ppind') if cfg.get('usar_ticks_contrato') else None
                    limite = float(limite_opcion(q['ask'], comprar=True, ppind=ppind))
                    politica = construir_politica_long(limite, q['bid'], q['ask'], p['arbol'],
                        dict(cfg, comision_opcion_contrato=comision, ppind=ppind,
                             margen_modelo_precio=p.get('margen_modelo_precio',0)), stop_plan=p.get('stop_loss'))
                    if float(politica['p_breakeven_neto']) > cfg['p_be_max']:
                        continue
                except ValueError:
                    continue
            cantidad = int(p['contratos'])
            costo = (limite*100+comision)*cantidad
            reservado = sum(x['costo'] for x in pendientes.values())
            riesgo = sum((x['limite']-x['stop'])*100*x['cantidad'] for x in [*pendientes.values(),*posiciones.values()])
            stop = max(float(p['stop_loss']), limite*(1-cfg['stop_pct_long']))
            if politica:
                stop = float(politica['stop_loss'])
            if (cantidad < 1 or limite <= 0 or stop <= 0 or costo > cash-reservado
                    or q['bid'] <= stop
                    or (cfg.get('riesgo_total_max') is not None and
                        riesgo+(limite-stop)*100*cantidad > cfg['capital_paper']*cfg['riesgo_total_max'])):
                continue
            pendientes[symbol] = dict(creada=ts, limite=limite, cantidad=cantidad, costo=costo,
                                      stop=stop, cierre=p['cerrar_antes_de'],
                                      politica_salida=politica, venc=p.get('venc'))
            intentos.add((dia,symbol))
            eventos.append(dict(fecha=str(ts), contrato=symbol, evento='limit_propuesta', precio=limite,cantidad=cantidad))
        # NAV de liquidacion hipotetica; posiciones abiertas NO se cuentan como ventas.
        nav = cash+sum((p['marca']*100-comision)*p['cantidad'] for p in posiciones.values())
        stale = sum(p['marca_ts'] != ts for p in posiciones.values())
        curva.append(dict(fecha=str(ts), dia=dia, patrimonio=nav, caja_opciones=cash, abiertas=len(posiciones), marcas_ausentes=stale))
    for symbol in pendientes:
        eventos.append(dict(fecha=str(ts), contrato=symbol, evento='pendiente_fin_muestra'))
    ev, eq = pd.DataFrame(eventos), pd.DataFrame(curva)
    compras = sum(e['evento']=='compra_simulada' for e in eventos)
    propuestas = sum(e['evento']=='limit_propuesta' for e in eventos)
    pnls = [e['pnl'] for e in eventos if e['evento']=='venta_simulada']
    valores = np.r_[cfg['capital_paper'], eq.patrimonio.to_numpy()]
    dd = 1-valores/np.maximum.accumulate(valores)
    metricas = dict(pnl_neto_marcado=float(valores[-1]-valores[0]), pnl_realizado=float(sum(pnls)),
                    retorno=float(valores[-1]/valores[0]-1), max_drawdown=float(dd.max()),
                    compras=compras, propuestas=propuestas,
                    cerradas=sum(e.get('cierre_completo', True) for e in eventos if e['evento']=='venta_simulada'), abiertas=len(posiciones),
                    tasa_fill=compras/propuestas if propuestas else None,
                    aciertos=float(np.mean(np.array(pnls)>0)) if pnls else None,
                    capturas_con_marcas_ausentes=int((eq.marcas_ausentes>0).sum()))
    if opciones.get('cubrir_delta'):
        metricas, eq = evaluar_cobertura_historica(panel, planes, ev, eq, metricas, opciones, cfg=cfg)
    return metricas, ev, eq


def evaluar_cobertura_historica(panel, planes, eventos, curva, metricas, opciones, cfg=None):
    """Overlay autofinanciado sobre las mismas operaciones de opciones.

    Permite comparar descubierto/cubierto; no supone que B sea una orden.
    Ejecucion de accion al bid/ask observado, sin cola/latencia ni margen broker.
    Requiere dividendos por accion del intervalo explicitos (0 si no hubo).
    El selector de tipos se aplica antes de exigir delta para una posicion:
    una call excluida conserva su PnL de opcion sin generar acciones. La firma
    sin cfg conserva el alcance historico (ambos tipos) de callers antiguos.
    """
    from politica_cobertura import requiere_cobertura, tipos_cobertura
    politica = {} if cfg is None else cfg
    tipos = tipos_cobertura(politica)
    required={'underlying','underlying_bid','underlying_ask','dividendo_intervalo'}
    if not required.issubset(panel):
        raise ValueError('Cobertura historica requiere underlying_bid/ask y dividendo_intervalo; no usar cierre como quote')
    cantidad, deltas, tickers, fechas_delta = {}, {}, {}, {}
    descriptores = {}
    acciones={}; caja=0.; prev=None; rows=[]; costo_acumulado=0.
    grupos={pd.Timestamp(t):g for t,g in eventos.groupby('fecha')} if not eventos.empty else {}
    for i,(ts,foto) in enumerate(panel.groupby('snapshot_timestamp',sort=True)):
        dia=foto.dia.iloc[0]
        stocks={}
        for ticker,g in foto.groupby('underlying'):
            columnas=['underlying_bid','underlying_ask','dividendo_intervalo']
            if any(g[c].nunique(dropna=False)!=1 for c in columnas):
                raise ValueError('Quotes/dividendos del subyacente inconsistentes en una captura')
            bid,ask,div=map(float,g.iloc[0][columnas])
            if not np.isfinite([bid,ask,div]).all() or not 0<bid<=ask or div<0:
                raise ValueError('Quote/dividendo del subyacente invalido')
            stocks[ticker]=(bid,ask,div)
        if prev is not None:
            dias=(ts-prev).total_seconds()/86400
            cash_total=float(curva.iloc[i-1].caja_opciones)+caja
            # Tasa de deposito cero por defecto; collateral de shorts no remunera.
            short_nocional=sum(max(-q,0)*last_stocks[t][1] for t,q in acciones.items())
            costo=costo_carry(cash_total,0,0,dias,opciones['tasa_borrowing'],opciones['tasa_caja'],0)
            costo+=short_nocional*opciones['tasa_shorting']*dias/365
            caja-=costo;costo_acumulado+=costo
        for ticker,q in acciones.items():
            if ticker not in stocks: raise ValueError('Falta quote de accion cubierta')
            caja+=q*stocks[ticker][2]
        for p in planes.get(ts,[]):
            symbol=p['contrato']
            descriptores.setdefault(symbol, {'contrato':symbol}).update(p)
            if np.isfinite(p.get('delta_ibt',np.nan)):
                deltas[symbol]=p['delta_ibt'];tickers[symbol]=p['ticker'];fechas_delta[symbol]=dia
        for e in grupos.get(ts,pd.DataFrame()).to_dict('records'):
            if e['evento']=='compra_simulada':cantidad[e['contrato']]=cantidad.get(e['contrato'],0)+e['cantidad']
            elif e['evento']=='venta_simulada':cantidad[e['contrato']]-=e['cantidad']
        target={}
        for symbol,q in cantidad.items():
            if q<=0: continue
            if not requiere_cobertura(descriptores.get(symbol, {'contrato':symbol}), politica):
                continue
            if symbol not in deltas or fechas_delta[symbol]!=dia:
                raise ValueError('Falta delta recalibrada del dia para posicion abierta: '+symbol)
            ticker=tickers[symbol]
            target[ticker]=target.get(ticker,0)-100*q*deltas[symbol]
        turno=0.
        for ticker in set(target)|set(acciones):
            if ticker not in stocks:raise ValueError('Falta subyacente para cobertura')
            bid,ask,_=stocks[ticker]
            objetivo=round(target.get(ticker,0));dif=objetivo-acciones.get(ticker,0)
            fee=abs(dif)*opciones['comision_accion']
            caja-=dif*(ask if dif>0 else bid)+fee
            turno+=abs(dif);costo_acumulado+=fee;acciones[ticker]=objetivo
        valor=sum(q*(stocks[t][0] if q>0 else stocks[t][1]) for t,q in acciones.items())
        cierre=sum(abs(q)*opciones['comision_accion'] for q in acciones.values())
        patrimonio=float(curva.iloc[i].patrimonio)+caja+valor-cierre
        rows.append(dict(fecha=str(ts),patrimonio=patrimonio,caja_cobertura=caja,valor_acciones=valor,
                         acciones_negociadas=turno,costos_carry_y_acciones=costo_acumulado))
        prev=ts;last_stocks=stocks
    covered=pd.DataFrame(rows)
    inicial=float(curva.iloc[0].caja_opciones)
    valores=np.r_[inicial,covered.patrimonio.to_numpy()]
    metricas=dict(metricas,pnl_sin_cobertura=metricas['pnl_neto_marcado'],
                   pnl_neto_marcado=float(valores[-1]-inicial),retorno=float(valores[-1]/inicial-1),
                   max_drawdown=float((1-valores/np.maximum.accumulate(valores)).max()),
                   costos_carry_y_acciones=costo_acumulado,overlay_sin_validacion_margen=True,
                   tipos_opcion_cobertura=sorted(tipos))
    # PnL realizado de opciones se conserva identificado; no se atribuye al paquete.
    metricas['pnl_realizado_opciones']=metricas.pop('pnl_realizado')
    return metricas,curva.merge(covered,on='fecha',suffixes=('_sin_cobertura','_cubierto'))


def ejecutar_validacion(cfg=None, opciones=None):
    """Seleccion IS primero; el bloque OOS solo se calibra luego de congelar reglas."""
    from pathlib import Path
    import json
    import hashlib
    from datetime import datetime, timezone
    cfg, opciones = dict(CONFIG if cfg is None else cfg), dict(VALIDACION if opciones is None else opciones)
    if opciones['comision_contrato_lado'] < 0 or opciones['max_edad_quote_segundos'] <= 0:
        raise ValueError('Comision/edad de quotes invalidas')
    if not opciones['umbrales'] or any(not np.isfinite(u) or u <= 0 for u in opciones['umbrales']):
        raise ValueError('Umbrales deben ser positivos y finitos')
    out = Path(_AQUI)/opciones['salida']/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    out.mkdir(parents=True)
    def guardar(nombre, data):
        (out/nombre).write_text(json.dumps(data, indent=2, default=str, allow_nan=False), encoding='utf-8')
    guardar('configuracion.json', {'modelo':cfg,'validacion':opciones})
    try:
        panel = cargar_panel_validacion(opciones)
        if opciones.get('perfil_costos_csv'):
            from correcciones_modelo import aplicar_costos_estimados
            if not opciones.get('entrada_mid_estimado'):
                raise ValueError('Perfil estimado requiere entrada_mid_estimado explicito; no sumar spread a bid/ask observado')
            tabla=pd.read_csv(opciones['perfil_costos_csv'])
            panel=aplicar_costos_estimados(panel,tabla,panel.dia.min())
            panel['bid_observado_original']=panel['bid']; panel['ask_observado_original']=panel['ask']
            panel['bid']=panel['bid_estimado']; panel['ask']=panel['ask_estimado']
            panel.to_csv(out/'panel_costos_estimados.csv',index=False)
        if opciones.get('cubrir_delta') and not {'underlying_bid','underlying_ask','dividendo_intervalo'}.issubset(panel):
            raise ValueError('Faltan quotes/dividendos del subyacente para evaluar cobertura')
        guardar('datos.json', dict(filas=len(panel), fechas=sorted(panel.dia.unique()),
                                  sha256=hashlib.sha256(panel.to_csv(index=False).encode()).hexdigest(),
                                  feeds=sorted(panel.source_feed.dropna().unique()) if 'source_feed' in panel else []))
        train, test = separar_validacion(panel, opciones['fraccion_is'], opciones['min_dias'])
        guardar('corte.json',dict(in_sample=sorted(train.dia.unique()),out_of_sample=sorted(test.dia.unique())))
        errores = []
        def planes_bloque(block, umbrales, nombre):
            resultado = {u:{} for u in umbrales}
            conocidos=set()
            # Una calibracion al inicio de cada dia. El resto de capturas verifica ejecucion.
            for dia, diario in block.groupby('dia', sort=True):
                ts = diario.snapshot_timestamp.min()
                foto = diario[diario.snapshot_timestamp.eq(ts)].copy()
                edad = (ts-foto.quote_timestamp).dt.total_seconds()
                foto = foto[edad.le(opciones['max_edad_quote_segundos']) & foto.quote_date.eq(dia)]
                path = out/f'{nombre}_{dia}_snapshot.csv'
                foto.to_csv(path,index=False)
                base = dict(cfg,csv_snapshot=str(path),graficar=False,usar_quote_date=True,
                            umbral_senal=min(umbrales),venc_objetivo=str((pd.Timestamp(dia)+pd.Timedelta(days=opciones['horizonte_arbol_dias'])).date()))
                if opciones.get('usar_parte2'):
                    from alpaca_parte2 import elegir_vencimiento
                    base['venc_objetivo']=elegir_vencimiento(foto,base,dia)
                por_umbral = {u:[] for u in umbrales}
                actualizaciones_delta=[]
                for ticker in cfg['tickers']:
                    try:
                        r = procesar(ticker,base,verbose=False)
                        if str(r['fuente_r']).startswith('placeholder'):
                            raise ValueError('Falta tasa historica a la fecha')
                        if opciones.get('usar_parte2'):
                            from alpaca_parte2 import filas_modelo
                            filas=filas_modelo(r,base)
                            senales_modelo=pd.DataFrame(filas)
                            if opciones.get('cubrir_delta'):
                                actualizaciones_delta.extend(dict(contrato=f['contrato'],ticker=ticker,
                                    delta_ibt=f['delta_ibt'],operar=False,accion='MANTENER')
                                    for f in filas if f['contrato'] in conocidos and f['modelo_confiable']
                                    and not f['replica_ejercicio'])
                        else:
                            senales_modelo=r['senales']
                        if opciones.get('cubrir_delta') and r['confiable'] and not opciones.get('usar_parte2'):
                            for _,qrow in r['df'].iterrows():
                                if qrow.get('contract_symbol') not in conocidos: continue
                                root=replicar_ibt(r['ibt'],qrow['strike'],qrow['T'],qrow['option_type'],qrow['option_type']=='put').iloc[0]
                                if root['ejercicio']: continue
                                actualizaciones_delta.append(dict(contrato=qrow['contract_symbol'],ticker=ticker,
                                                                   delta_ibt=float(root.delta),operar=False,accion='MANTENER'))
                        for u in umbrales:
                            sen = senales_modelo
                            if sen.empty:
                                continue
                            sen = sen[(sen.lado=='COMPRAR') & (sen.edge>=u)]
                            if opciones.get('usar_parte2') and not sen.empty:
                                sen=sen[sen.arbol-sen.ask > sen.margen_numerico+u*sen.ask]
                            p = plan_operativo(sen,ticker,dict(base,umbral_senal=u),fecha_ref=dia,
                                               bloqueo='' if r['confiable'] or not cfg['exigir_arbol_confiable'] else r['motivo_calidad'])
                            if not p.empty: por_umbral[u].append(p)
                    except Exception as exc:
                        errores.append(dict(bloque=nombre,dia=dia,ticker=ticker,error=str(exc)))
                for u in umbrales:
                    parts = por_umbral[u]
                    plan = aplicar_tope_cartera(pd.concat(parts,ignore_index=True),dict(base,umbral_senal=u)) if parts else pd.DataFrame()
                    plan.to_csv(out/f'{nombre}_{dia}_plan_{u}.csv',index=False)
                    resultado[u][ts] = plan.to_dict('records')+actualizaciones_delta
                    conocidos.update(p['contrato'] for p in resultado[u][ts])
                print(f'{nombre}: calibracion {dia} terminada.',flush=True)
            return resultado
        planes_is = planes_bloque(train,opciones['umbrales'],'IS')
        candidatos = []
        for u in opciones['umbrales']:
            m, ev, eq = simular_validacion(train,planes_is[u],dict(cfg,umbral_senal=u),opciones)
            candidatos.append(dict(umbral=u,**m))
            ev.to_csv(out/f'IS_operaciones_{u}.csv',index=False)
            eq.to_csv(out/f'IS_patrimonio_{u}.csv',index=False)
        guardar('candidatos_IS.json',candidatos)
        guardar('errores_calibracion.json',errores)
        validos = [m for m in candidatos if m['compras']>=opciones['min_compras_is'] and not m['capturas_con_marcas_ausentes']]
        if errores or not validos:
            raise ValueError('IS insuficiente: errores de calibracion, pocas compras o marcas ausentes. Revisar reportes; no se selecciono con OOS.')
        mejor = max(validos,key=lambda m:(m['pnl_neto_marcado'],-m['max_drawdown'],-m['umbral']))
        elegido = mejor['umbral']
        guardar('parametros_congelados.json',dict(umbral_senal=elegido,criterio='Mayor PnL neto marcado IS; desempate menor drawdown y umbral',modelo=dict(cfg,umbral_senal=elegido)))
        planes_oos = planes_bloque(test,[elegido],'OOS')
        m, ev, eq = simular_validacion(test,planes_oos[elegido],dict(cfg,umbral_senal=elegido),opciones)
        ev.to_csv(out/'OOS_operaciones.csv',index=False)
        eq.to_csv(out/'OOS_patrimonio.csv',index=False)
        guardar('errores_calibracion.json',errores)
        guardar('comparacion.json',{'IS':mejor,'OOS':m})
        guardar('estado.json',dict(estado='incompleto' if errores or m['capturas_con_marcas_ausentes'] else 'simulacion_completada',
                                   advertencia='Fills hipoteticos por quotes; no prueba ejecucion real ni rentabilidad futura. IS/OOS empiezan sin posiciones.'))
    except ValueError as exc:
        guardar('estado.json',dict(estado='datos_o_validacion_insuficientes',motivo=str(exc)))
        print(f'Validacion no completada: {exc}',flush=True)
    print(f'Resultados de validacion: {out}',flush=True)
    return out


if __name__ == "__main__":
    import sys
    if "--comprobar-conexion" in sys.argv:
        MODO_EJECUCION = "conexion"
        ENVIAR_ORDENES = False
    if "--validar-is-oos" in sys.argv:
        MODO_EJECUCION = "validacion"
    if MODO_EJECUCION == "validacion":
        from comparar_backtests import ejecutar as comparar_validacion
        comparar_validacion()
    elif MODO_EJECUCION == "analisis":
        if not test_unitario():raise SystemExit("El test unitario fallo")
        os.makedirs(CONFIG['dir_salida'],exist_ok=True)
        resultados=main()
    else:
        ejecutar_alpaca()
