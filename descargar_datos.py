# -*- coding: utf-8 -*-
"""
================================================================================
DESCARGA Y LIMPIEZA DE DATOS
Matematica Aplicada a Problemas Financieros - Grupo 4 (Oil & Gas Exploration)

Archivo UNICO y autonomo: no importa nada de otros archivos del proyecto.
Reemplaza a bajar_datos.py, pipeline_datos_alpaca.py,
descargar_universo_historico.py y limpiar_y_validar_datos.py.

COMO SE USA
-----------
Elegir el MODO en la seccion de configuracion y apretar F5 en Spyder.

  MODO = "diario"     Correr TODOS LOS DIAS HABILES, despues del cierre
                      (desde las 17:30 hora de Buenos Aires).
                      Baja la cadena de opciones del dia con bid/ask y la
                      deja lista para ibt_mapf.py.

  MODO = "historico"  Correr UNA VEZ (o cuando se quiera actualizar el panel).
                      Baja el historial de barras diarias de opciones
                      mensuales desde feb-2024 y lo limpia para el backtest.

QUE GENERA (todo dentro de la carpeta datos/, al lado de este archivo)
----------------------------------------------------------------------
  Ambos modos:
    precios_historicos.csv        spot diario de las 4 acciones (yfinance)
    dividendos.csv                fechas ex-dividendo y montos
    tasa_libre_riesgo.csv         T-bill 13 semanas, tasa continua anual
    subyacentes_limpios.csv       spot limpio + volatilidad historica

  Modo diario:
    cadenas/cadena_AAAA-MM-DD.csv  foto CRUDA del dia (nunca se pisa: es el
                                   historial propio de bid/ask)
    opciones_futuras_limpias.csv   foto limpia del ultimo dia -> ibt_mapf.py

  Modo historico:
    historico/contratos_historicos.csv   universo de contratos mensuales
    historico/opciones_historicas.csv    barras diarias CRUDAS
    opciones_limpias.csv                 panel limpio -> backtest
    reporte_calidad.csv                  cuantas filas saco cada control
    resumen_fuentes_datos.csv            fuentes, fechas y reglas usadas

FUENTES
-------
  Spot, dividendos y T-bill : Yahoo Finance (yfinance). Precio NOMINAL.
  Opciones, foto del dia    : Alpaca, feed "indicative" (bid/ask indicativos,
                              no book firme OPRA).
  Opciones, historial       : Alpaca, barras diarias OPRA con demora. NO traen
                              bid/ask historico ni open interest.

CREDENCIALES DE ALPACA (solo para las opciones)
-----------------------------------------------
Se buscan en este orden:
  0. claves_alpaca.py (API_KEY y SECRET_KEY), si esta configurado.
  1. Variables de entorno de la ventana actual (par completo)
  2. Archivo credenciales_alpaca.txt al lado de este script, con dos lineas:
         ALPACA_API_KEY=tu_key
         ALPACA_SECRET_KEY=tu_secret
     ESE ARCHIVO NO SE SUBE A GITHUB: agregarlo al .gitignore.
  3. Registro de Windows (si se corre en Windows)
Se aceptan pares ALPACA_PAPER_*, APCA_* o ALPACA_* sin mezclar fuentes.

Instalacion, una sola vez, en la Terminal:
    pip3 install yfinance pandas numpy
================================================================================
"""

import os
import sys
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

try:
    import numpy as np
    import pandas as pd
except ImportError:
    sys.exit("Falta pandas o numpy. En la Terminal:  pip3 install pandas numpy")

try:
    import yfinance as yf
except ImportError:
    sys.exit("Falta yfinance. En la Terminal:  pip3 install yfinance")


# ==============================================================================
# 0. CONFIGURACION - lo unico que se toca
# ==============================================================================

MODO = "diario"                      # "diario" o "historico"

TICKERS = ["COP", "DVN", "EQT", "VLO"]
DESDE_SPOT = "2019-01-01"            # historia del subyacente y de la tasa
DESDE_OPCIONES = "2024-02-01"        # Alpaca tiene barras de opciones desde aca

TICKER_TASA = "^IRX"                 # T-bill 13 semanas (tasa de descuento, %)

# Limpieza del panel historico
MONEYNESS_MIN, MONEYNESS_MAX = 0.50, 1.50   # strike / spot del MISMO dia
TOL_INTRINSECO = 0.01                # USD de tolerancia bajo el valor intrinseco

# ------------------------------------------------------------------------------

_AQUI = os.path.dirname(os.path.abspath(__file__)) if "__file__" in dir() else os.getcwd()
CARPETA = os.path.join(_AQUI, "datos")
CARPETA_CADENAS = os.path.join(CARPETA, "cadenas")
CARPETA_HIST = os.path.join(CARPETA, "historico")

URL_TRADING = "https://paper-api.alpaca.markets"
URL_DATOS = "https://data.alpaca.markets"
NY = "America/New_York"


# ==============================================================================
# 1. UTILIDADES
# ==============================================================================

def titulo(texto):
    print("\n" + "=" * 70)
    print(texto)
    print("=" * 70)


def guardar(df, ruta):
    """Guarda un CSV (utf-8-sig: se abre bien con doble click en Excel)."""
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    df.to_csv(ruta, index=False, encoding="utf-8-sig")
    print("  Guardado: %-45s (%d filas)" % (os.path.relpath(ruta, _AQUI), len(df)))


def partir_simbolo_occ(simbolo):
    """
    COP260918C00145000 -> COP, 2026-09-18, call, 145.0
    Formato OCC: ticker + AAMMDD + C/P + strike x 1000 (8 digitos).
    """
    s = str(simbolo)
    if len(s) < 16 or s[-9] not in "CP" or not s[-8:].isdigit() or not s[-15:-9].isdigit():
        return None, None, None, None
    try:
        venc = datetime.strptime(s[-15:-9], "%y%m%d").date().isoformat()
    except ValueError:
        return None, None, None, None
    return s[:-15], venc, ("call" if s[-9] == "C" else "put"), int(s[-8:]) / 1000.0


# ==============================================================================
# 2. CREDENCIALES Y API DE ALPACA
# ==============================================================================

_HEADERS = None


from configuracion_alpaca import _elegir_par, resolver_credenciales


def headers_alpaca():
    global _HEADERS
    if _HEADERS is None:
        _HEADERS,origen,nombre=resolver_credenciales()
        print(f'Credenciales: {origen} ({nombre}; valores ocultos).',flush=True)
    return _HEADERS


def api_get(base, ruta, params):
    """GET con reintentos: 429 (limite de pedidos), errores 5xx y cortes de red."""
    url = f"{base}{ruta}?{urllib.parse.urlencode(params)}"
    pedido = urllib.request.Request(url, headers=headers_alpaca())
    for intento in range(6):
        try:
            with urllib.request.urlopen(pedido, timeout=60) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if (e.code == 429 or e.code >= 500) and intento < 5:
                time.sleep(2 ** intento)
                continue
            detalle = e.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"Alpaca HTTP {e.code} en {ruta}: {detalle}") from e
        except urllib.error.URLError as e:
            if intento < 5:
                time.sleep(2 ** intento)
                continue
            raise RuntimeError(f"Sin conexion con Alpaca ({ruta}): {e.reason}") from e
    raise RuntimeError(f"No se pudo completar la consulta a {ruta}")


def api_paginada(base, ruta, params, clave):
    """
    Junta todas las paginas de una respuesta de Alpaca.
    Si response[clave] es un dict {simbolo: [...]} los combina por simbolo;
    si es una lista, la concatena.
    """
    combinado, token = None, None
    while True:
        consulta = dict(params)
        if token:
            consulta["page_token"] = token
        resp = api_get(base, ruta, consulta)
        datos = resp.get(clave) or {}
        if isinstance(datos, list):
            combinado = (combinado or []) + datos
        else:
            combinado = combinado or {}
            for sim, val in datos.items():
                if isinstance(val, list):
                    combinado.setdefault(sim, []).extend(val)
                else:
                    combinado[sim] = val
        token = resp.get("next_page_token")
        if not token:
            return combinado if combinado is not None else {}


# ==============================================================================
# 3. SUBYACENTE, DIVIDENDOS Y TASA (yfinance) - ambos modos
# ==============================================================================

def bajar_precios():
    """Precios diarios NOMINALES + dividendos + splits de las 4 acciones."""
    titulo("SUBYACENTE - precios historicos (yfinance)")
    todos = []
    for ticker in TICKERS:
        print("  %-5s bajando..." % ticker, end=" ")
        sys.stdout.flush()
        try:
            # auto_adjust=False: devuelve Close (nominal) y Adj Close por separado
            h = yf.Ticker(ticker).history(start=DESDE_SPOT, auto_adjust=False, actions=True)
        except Exception as e:
            print("ERROR: %s" % str(e)[:60])
            continue
        if h is None or h.empty:
            print("sin datos")
            continue

        h = h.reset_index()
        h["Date"] = pd.to_datetime(h["Date"]).dt.tz_localize(None)
        df = pd.DataFrame({
            "fecha": h["Date"].dt.date,
            "ticker": ticker,
            "apertura": h["Open"].round(4),
            "maximo": h["High"].round(4),
            "minimo": h["Low"].round(4),
            "cierre": h["Close"].round(4),                 # NOMINAL: para valuar
            "cierre_ajustado": h["Adj Close"].round(4),    # para volatilidad
            "volumen": h["Volume"],
            "dividendo": h["Dividends"] if "Dividends" in h else 0.0,
            "split": h["Stock Splits"] if "Stock Splits" in h else 0.0,
        })
        todos.append(df)
        vol = df["cierre_ajustado"].pct_change().std() * np.sqrt(252)
        print("OK  %d dias  |  ultimo cierre %s  |  vol anual %.1f%%"
              % (len(df), df["fecha"].iloc[-1], vol * 100))
        time.sleep(0.5)

    if not todos:
        raise RuntimeError("No se bajo ningun precio. Revisar la conexion a internet.")

    precios = pd.concat(todos, ignore_index=True)
    guardar(precios, os.path.join(CARPETA, "precios_historicos.csv"))

    # Las fechas ex-dividendo sirven para acotar el supuesto de Merton
    # (call americana = europea solo si no hay ex-dividendo antes del venc).
    divs = precios[precios["dividendo"] > 0][["fecha", "ticker", "dividendo"]].copy()
    divs.columns = ["fecha_ex_dividendo", "ticker", "monto"]
    guardar(divs, os.path.join(CARPETA, "dividendos.csv"))
    return precios


def sesion_yahoo():
    """TLS verificado; en Windows incluye las CA confiables del sistema."""
    from curl_cffi import CurlOpt
    from curl_cffi.requests import Session
    # CURLSSLOPT_NATIVE_CA = 1 << 4. No desactiva la verificacion HTTPS.
    # https://curl.se/libcurl/c/CURLOPT_SSL_OPTIONS.html
    opciones = {CurlOpt.SSL_OPTIONS: 16} if os.name == 'nt' else {}
    return Session(impersonate='chrome', verify=True, curl_options=opciones)


def bajar_tasa():
    """
    T-bill de 13 semanas (^IRX). Yahoo lo publica como TASA DE DESCUENTO
    anual en %. Se convierte a tasa continua, que es la que usa el arbol:
        precio = 1 - d * 91/360      r = -ln(precio) * 365/91
    Si falla, no se corta la descarga: ibt_mapf.py usa su placeholder y avisa.
    """
    titulo("TASA LIBRE DE RIESGO - T-bill 13 semanas (yfinance %s)" % TICKER_TASA)
    try:
        with sesion_yahoo() as sesion:
            h = yf.Ticker(TICKER_TASA, session=sesion).history(start=DESDE_SPOT, auto_adjust=False)
        if h is None or h.empty:
            raise ValueError("sin datos")
    except Exception as e:
        print("  AVISO: no se pudo bajar la tasa (%s). ibt_mapf.py usara su placeholder."
              % str(e)[:60])
        return None

    h = h.reset_index()
    d = pd.to_numeric(h["Close"], errors="coerce") / 100.0
    tasa = pd.DataFrame({
        "fecha": pd.to_datetime(h["Date"]).dt.tz_localize(None).dt.date,
        "irx_descuento_pct": (d * 100).round(4),
        "r_continua": (-np.log(1.0 - d * 91.0 / 360.0) * 365.0 / 91.0).round(6),
    }).dropna()
    guardar(tasa, os.path.join(CARPETA, "tasa_libre_riesgo.csv"))
    u = tasa.iloc[-1]
    print("  Ultimo dato: %s  descuento %.2f%%  ->  r continua %.4f"
          % (u["fecha"], u["irx_descuento_pct"], u["r_continua"]))
    return tasa


def limpiar_subyacentes(precios):
    """Controles del spot + volatilidad historica 20d y 60d (log-retornos)."""
    df = precios.rename(columns={
        "fecha": "observation_date", "ticker": "symbol", "apertura": "open",
        "maximo": "high", "minimo": "low", "cierre": "close", "volumen": "volume",
    }).drop(columns=["cierre_ajustado"], errors="ignore")
    df["price_basis"] = "nominal"
    inicial = len(df)
    df["observation_date"] = pd.to_datetime(df["observation_date"], errors="coerce")
    num = ["open", "high", "low", "close", "volume"]
    df[num] = df[num].apply(pd.to_numeric, errors="coerce")

    duplicadas = int(df.duplicated(["symbol", "observation_date"]).sum())
    df = df.drop_duplicates(["symbol", "observation_date"], keep="last")
    valida = (
        df["symbol"].isin(TICKERS)
        & df["observation_date"].notna()
        & df[["open", "high", "low", "close"]].gt(0).all(axis=1)
        & (df["high"] >= df[["open", "close", "low"]].max(axis=1))
        & (df["low"] <= df[["open", "close", "high"]].min(axis=1))
        & (df["volume"] >= 0)
    )
    invalidas = int((~valida).sum())
    df = df.loc[valida].sort_values(["symbol", "observation_date"]).copy()

    df["return_log"] = df.groupby("symbol")["close"].transform(lambda x: np.log(x / x.shift(1)))
    for n in (20, 60):
        df[f"historical_volatility_{n}d"] = df.groupby("symbol")["return_log"].transform(
            lambda x: x.rolling(n).std() * np.sqrt(252))

    guardar(df.assign(observation_date=df["observation_date"].dt.date),
            os.path.join(CARPETA, "subyacentes_limpios.csv"))
    reporte = [
        {"dataset": "subyacentes", "metric": "raw_rows", "value": inicial, "detail": "Filas recibidas"},
        {"dataset": "subyacentes", "metric": "duplicate_rows_removed", "value": duplicadas,
         "detail": "Clave symbol + observation_date"},
        {"dataset": "subyacentes", "metric": "invalid_rows_removed", "value": invalidas,
         "detail": "Fecha, precios, volumen o coherencia OHLC"},
        {"dataset": "subyacentes", "metric": "clean_rows", "value": len(df), "detail": "Filas aptas"},
    ]
    return df, reporte


# ==============================================================================
# 4. MODO DIARIO - foto de la cadena con bid/ask
# ==============================================================================

def bajar_cadena_hoy():
    """Snapshot de toda la cadena de cada ticker (feed indicativo gratuito)."""
    titulo("OPCIONES - cadena del dia con bid/ask (Alpaca, feed indicative)")
    fotos = {}
    for ticker in TICKERS:
        print("  %-5s bajando cadena..." % ticker, end=" ")
        sys.stdout.flush()
        fotos[ticker] = api_paginada(URL_DATOS, f"/v1beta1/options/snapshots/{ticker}",
                                     {"feed": "indicative", "limit": 1000}, "snapshots")
        print("OK  %d contratos" % len(fotos[ticker]))
    return fotos


def normalizar_cadena(fotos):
    """JSON de Alpaca -> tabla plana. Se conserva TODO (es el archivo crudo)."""
    filas = []
    for ticker, cadena in fotos.items():
        for sim, snap in cadena.items():
            und, venc, tipo, strike = partir_simbolo_occ(sim)
            q = snap.get("latestQuote") or {}
            t = snap.get("latestTrade") or {}
            b = snap.get("dailyBar") or {}
            g = snap.get("greeks") or {}
            filas.append({
                "contract_symbol": sim, "underlying": und or ticker,
                "expiration_date": venc, "option_type": tipo, "strike": strike,
                "quote_timestamp": q.get("t"), "bid": q.get("bp"), "ask": q.get("ap"),
                "bid_size": q.get("bs"), "ask_size": q.get("as"),
                "trade_timestamp": t.get("t"), "last_trade": t.get("p"), "trade_size": t.get("s"),
                "daily_open": b.get("o"), "daily_high": b.get("h"), "daily_low": b.get("l"),
                "daily_close": b.get("c"), "daily_volume": b.get("v"), "daily_vwap": b.get("vw"),
                "implied_volatility": snap.get("impliedVolatility"),
                "delta": g.get("delta"), "gamma": g.get("gamma"), "theta": g.get("theta"),
                "vega": g.get("vega"), "rho": g.get("rho"),
            })
    return pd.DataFrame(filas)


def fecha_quote(serie_ts):
    """Timestamp de la quote -> fecha en hora de Nueva York."""
    ts = pd.to_datetime(serie_ts, utc=True, errors="coerce")
    return ts.dt.tz_convert(NY).dt.date


def limpiar_cadena(crudo, spot, hoy):
    """
    Deja la foto en el formato que lee ibt_mapf.py.

    - Solo quotes de dos puntas validas: bid > 0, ask > 0, ask >= bid.
    - Precio para el modelo: MID. El ultimo operado puede tener dias.
    - Spot: cierre NOMINAL del ultimo dia <= fecha de la quote.
    - quote_age_days: SESIONES habiles entre la quote y la sesion mas reciente
      de la foto. 0 = quote de la ultima rueda; 1 o mas = quote rancia.
      (Antes se media contra el dia de corrida, y todas las quotes daban 1:
      el filtro de antiguedad de ibt_mapf.py no filtraba nada.)
    - Se descartan la IV y las griegas del proveedor: estan calculadas con
      Black-Scholes y el modelo no las usa (quedan en el archivo crudo).
    """
    df = crudo.copy()
    for c in ["strike", "bid", "ask", "bid_size", "ask_size", "daily_volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")

    n0 = len(df)
    valida = (df["expiration_date"].notna() & df["option_type"].isin(["call", "put"])
              & (df["bid"] > 0) & (df["ask"] > 0) & (df["ask"] >= df["bid"]))
    df = df[valida].copy()

    df["quote_date"] = fecha_quote(df["quote_timestamp"])
    df = df[df["quote_date"].notna()].copy()
    sesion = max(df["quote_date"])
    df["quote_age_days"] = np.busday_count(
        pd.to_datetime(df["quote_date"]).values.astype("datetime64[D]"),
        np.datetime64(sesion, "D"))

    # Spot: ultimo cierre <= fecha de la quote, por ticker
    sp = spot[["symbol", "observation_date", "close"]].copy()
    sp["observation_date"] = pd.to_datetime(sp["observation_date"]).dt.date
    filas_spot = []
    for (tk, qd), _ in df.groupby(["underlying", "quote_date"]):
        s = sp[(sp["symbol"] == tk) & (sp["observation_date"] <= qd)]
        if len(s):
            u = s.sort_values("observation_date").iloc[-1]
            filas_spot.append({"underlying": tk, "quote_date": qd,
                               "underlying_price_date": u["observation_date"],
                               "underlying_close": float(u["close"])})
    df = df.merge(pd.DataFrame(filas_spot), on=["underlying", "quote_date"], how="left")
    sin_spot = int(df["underlying_close"].isna().sum())
    df = df[df["underlying_close"].notna()].copy()

    df["valuation_date"] = hoy
    df["days_to_expiry"] = (pd.to_datetime(df["expiration_date"]) - pd.Timestamp(hoy)).dt.days
    df = df[df["days_to_expiry"] >= 0].copy()
    df["time_to_expiry_years"] = df["days_to_expiry"] / 365.0
    df["option_price_for_model"] = (df["bid"] + df["ask"]) / 2.0
    df["price_method"] = "bid_ask_mid"
    df["relative_spread"] = (df["ask"] - df["bid"]) / df["option_price_for_model"]
    df["quote_matches_underlying_date"] = df["quote_date"] == df["underlying_price_date"]
    df["underlying_price_basis"] = "nominal"
    df["source_feed"] = "Alpaca indicative"

    columnas = ["contract_symbol", "underlying", "expiration_date", "option_type", "strike",
                "quote_timestamp", "bid", "ask", "bid_size", "ask_size", "daily_volume",
                "underlying_price_date", "underlying_close", "valuation_date",
                "days_to_expiry", "time_to_expiry_years", "option_price_for_model",
                "price_method", "relative_spread", "quote_date", "quote_age_days",
                "quote_matches_underlying_date", "underlying_price_basis", "source_feed"]
    df = df[columnas].sort_values(["underlying", "expiration_date", "option_type", "strike"])
    resumen = {"crudas": n0, "validas": int(valida.sum()), "sin_spot": sin_spot,
               "limpias": len(df), "sesion": sesion}
    return df.reset_index(drop=True), resumen


def aviso_mercado_abierto():
    """Si el mercado de NY esta abierto, la foto no es de cierre."""
    ahora = pd.Timestamp.now(tz=NY)
    if ahora.weekday() < 5 and (9, 30) <= (ahora.hour, ahora.minute) < (16, 15):
        print("\n  AVISO: el mercado de Nueva York esta ABIERTO (%s NY)." % ahora.strftime("%H:%M"))
        print("  La foto no es de cierre. Si se vuelve a correr hoy despues del")
        print("  cierre, reemplaza a esta (mismo nombre de archivo).")


def modo_diario(spot):
    aviso_mercado_abierto()
    crudo = normalizar_cadena(bajar_cadena_hoy())
    if crudo.empty:
        raise RuntimeError("Alpaca no devolvio ninguna cadena.")

    hoy = date.today()
    limpio, res = limpiar_cadena(crudo, spot, hoy)
    if limpio.empty:
        raise RuntimeError("Ninguna quote de dos puntas valida en la foto.")

    titulo("OPCIONES - guardado y control")
    # El crudo lleva la fecha de la SESION: correr dos veces el mismo dia no
    # duplica la foto, y correr un sabado guarda la del viernes.
    guardar(crudo, os.path.join(CARPETA_CADENAS, "cadena_%s.csv" % res["sesion"]))
    guardar(limpio, os.path.join(CARPETA, "opciones_futuras_limpias.csv"))

    print("\n  Sesion de las quotes: %s   |   crudas %d -> dos puntas validas %d -> limpias %d"
          % (res["sesion"], res["crudas"], res["validas"], res["limpias"]))
    if res["sin_spot"]:
        print("  AVISO: %d filas sin precio del subyacente para su fecha (descartadas)."
              % res["sin_spot"])
    print("\n  %-5s %9s %9s %11s %10s" % ("", "contratos", "vencims.", "spread med.", "quote vieja"))
    for tk, g in limpio.groupby("underlying"):
        print("  %-5s %9d %9d %10.1f%% %10d"
              % (tk, len(g), g["expiration_date"].nunique(),
                 100 * g["relative_spread"].median(), int((g["quote_age_days"] > 0).sum())))
    n = len([f for f in os.listdir(CARPETA_CADENAS) if f.startswith("cadena_")])
    print("\n  Fotos diarias acumuladas en datos/cadenas/: %d" % n)


# ==============================================================================
# 5. MODO HISTORICO - panel de barras diarias para el backtest
# ==============================================================================

def buscar_contratos(ticker):
    """
    Contratos VENCIDOS y VIGENTES desde DESDE_OPCIONES.
    (Antes se pedian solo los vencidos: la superficie se vaciaba hacia el
    final de la muestra, porque faltaban todos los plazos todavia vivos.)
    """
    todos = {}
    for estado in ("inactive", "active"):
        contratos = api_paginada(URL_TRADING, "/v2/options/contracts", {
            "underlying_symbols": ticker, "status": estado,
            "expiration_date_gte": DESDE_OPCIONES, "limit": 10000,
        }, "option_contracts")
        for c in contratos:
            c["underlying_symbol"] = ticker        # no depender del campo de la API
            todos[c["symbol"]] = c
    return list(todos.values())


def elegir_mensuales(contratos):
    """
    Se queda con el vencimiento MENSUAL de cada mes: el tercer viernes, o el
    jueves anterior cuando ese viernes es feriado (Viernes Santo 17-abr-2025,
    Juneteenth 18-jun-2026). La regla anterior exigia viernes y perdia esos
    meses. No se usa lista de feriados: si en la tercera semana del mes hay
    vencimiento en viernes se toma ese; si no, el del jueves.

    No se filtra por strike aca. El filtro anterior usaba el minimo y maximo
    del spot de TODA la muestra (precios futuros = lookahead). El rango de
    moneyness se aplica en la limpieza, contra el spot del mismo dia.
    """
    df = pd.DataFrame(contratos)
    if df.empty:
        return df
    df["venc"] = pd.to_datetime(df["expiration_date"])
    dia, dsem = df["venc"].dt.day, df["venc"].dt.dayofweek
    tercera_semana = ((dsem == 4) & dia.between(15, 21)) | ((dsem == 3) & dia.between(14, 20))
    df = df[tercera_semana].copy()
    df["mes"] = df["venc"].dt.to_period("M")
    df["es_viernes"] = df["venc"].dt.dayofweek == 4
    hay_viernes = df.groupby(["underlying_symbol", "mes"])["es_viernes"].transform("any")
    df = df[df["es_viernes"] | ~hay_viernes]           # jueves solo si ese mes no hay viernes
    return df.drop(columns=["venc", "mes", "es_viernes"])


def bajar_barras(simbolos):
    """Barras diarias de opciones, de a 100 contratos por pedido."""
    fin = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
    barras = {}
    for i in range(0, len(simbolos), 100):
        lote = simbolos[i:i + 100]
        barras.update(api_paginada(URL_DATOS, "/v1beta1/options/bars", {
            "symbols": ",".join(lote), "timeframe": "1Day",
            "start": DESDE_OPCIONES, "end": fin, "limit": 10000,
        }, "bars"))
        print("  Contratos procesados: %d/%d" % (min(i + 100, len(simbolos)), len(simbolos)),
              flush=True)
    return barras


def normalizar_barras(barras):
    filas = []
    for sim, lista in barras.items():
        und, venc, tipo, strike = partir_simbolo_occ(sim)
        for b in lista:
            ts = b.get("t")
            filas.append({
                "contract_symbol": sim, "underlying": und, "expiration_date": venc,
                "option_type": tipo, "strike": strike,
                "observation_timestamp": ts, "observation_date": ts[:10] if ts else None,
                "open": b.get("o"), "high": b.get("h"), "low": b.get("l"), "close": b.get("c"),
                "volume": b.get("v"), "trade_count": b.get("n"), "vwap": b.get("vw"),
            })
    df = pd.DataFrame(filas)
    if len(df):
        df = df.sort_values(["observation_date", "underlying", "contract_symbol"])
    return df.reset_index(drop=True)


def limpiar_historico(crudo, spot):
    """
    Controles del panel historico. Las reglas se aplican EN ORDEN y cada fila
    se cuenta en la primera que la saca (reporte_calidad.csv).

    Nuevas respecto de la version anterior:
      - sin_vida            : dia de vencimiento (T = 0). No sirve para calibrar.
      - bajo_valor_intrinseco: el precio (VWAP del dia) queda debajo del valor
        intrinseco contra el cierre del spot. Es imposible con precios
        simultaneos: es desincronizacion VWAP vs cierre, no arbitraje.
    """
    df = crudo.copy()
    inicial = len(df)
    df["observation_date"] = pd.to_datetime(df["observation_date"], errors="coerce")
    df["expiration_date"] = pd.to_datetime(df["expiration_date"], errors="coerce")
    num = ["strike", "open", "high", "low", "close", "volume", "trade_count", "vwap"]
    df[num] = df[num].apply(pd.to_numeric, errors="coerce")

    duplicadas = int(df.duplicated(["contract_symbol", "observation_timestamp"]).sum())
    df = df.drop_duplicates(["contract_symbol", "observation_timestamp"], keep="last")
    df["days_to_expiry"] = (df["expiration_date"] - df["observation_date"]).dt.days

    reglas = {
        "invalid_identifier_or_date": df["contract_symbol"].isna() | df["observation_date"].isna()
                                      | df["expiration_date"].isna(),
        "invalid_contract_terms": (~df["option_type"].isin(["call", "put"])) | (df["strike"] <= 0)
                                  | (df["days_to_expiry"] < 0),
        "sin_vida": df["days_to_expiry"] < 1,
        "nonpositive_price": ~df[["open", "high", "low", "close"]].gt(0).all(axis=1),
        "inconsistent_ohlc": (df["high"] < df[["open", "close", "low"]].max(axis=1))
                             | (df["low"] > df[["open", "close", "high"]].min(axis=1)),
        "no_trading_activity": (df["volume"] <= 0) | (df["trade_count"] <= 0),
    }
    sacar = pd.Series(False, index=df.index)
    conteo = []
    for nombre, mascara in reglas.items():
        conteo.append((nombre, int((mascara & ~sacar).sum())))
        sacar |= mascara
    df = df.loc[~sacar].copy()

    sp = spot[["symbol", "observation_date", "close",
               "historical_volatility_20d", "historical_volatility_60d"]].rename(
        columns={"symbol": "underlying", "close": "underlying_close"})
    df = df.merge(sp, on=["underlying", "observation_date"], how="left", validate="many_to_one")
    sin_spot = int(df["underlying_close"].isna().sum())
    df = df[df["underlying_close"].notna()].copy()

    df["moneyness_strike_spot"] = df["strike"] / df["underlying_close"]
    fuera = ~df["moneyness_strike_spot"].between(MONEYNESS_MIN, MONEYNESS_MAX)
    n_fuera = int(fuera.sum())
    df = df[~fuera].copy()

    df["time_to_expiry_years"] = df["days_to_expiry"] / 365.0
    df["option_price_for_model"] = df["vwap"].where(df["vwap"].gt(0), df["close"])
    intrinseco = np.where(df["option_type"] == "call",
                          df["underlying_close"] - df["strike"],
                          df["strike"] - df["underlying_close"]).clip(min=0)
    bajo = df["option_price_for_model"] < intrinseco - TOL_INTRINSECO
    n_bajo = int(bajo.sum())
    df = df[~bajo].copy()

    df["source_feed"] = "Alpaca OPRA delayed daily bars"
    df["historical_bid_ask_available"] = False
    df = df.sort_values(["observation_date", "underlying", "expiration_date", "option_type", "strike"])

    reporte = [{"dataset": "opciones", "metric": "raw_rows", "value": inicial, "detail": "Filas recibidas"},
               {"dataset": "opciones", "metric": "duplicate_rows_removed", "value": duplicadas,
                "detail": "Contrato + timestamp"}]
    reporte += [{"dataset": "opciones", "metric": n, "value": v,
                 "detail": "Filas excluidas; reglas aplicadas en orden"} for n, v in conteo]
    reporte += [
        {"dataset": "opciones", "metric": "missing_same_day_underlying", "value": sin_spot,
         "detail": "Sin precio del subyacente en la misma fecha"},
        {"dataset": "opciones", "metric": "extreme_moneyness_removed", "value": n_fuera,
         "detail": f"Strike/spot fuera de {MONEYNESS_MIN:.2f} a {MONEYNESS_MAX:.2f}"},
        {"dataset": "opciones", "metric": "bajo_valor_intrinseco", "value": n_bajo,
         "detail": f"VWAP < intrinseco - {TOL_INTRINSECO} contra cierre del spot (desincronizacion)"},
        {"dataset": "opciones", "metric": "clean_rows", "value": len(df), "detail": "Filas aptas para calibracion"},
        {"dataset": "opciones", "metric": "historical_bid_ask_available", "value": 0,
         "detail": "No incluido por Alpaca en barras historicas"},
    ]
    return df, reporte


def modo_historico(spot, reporte_spot):
    titulo("OPCIONES - universo de contratos mensuales (Alpaca)")
    contratos = []
    for ticker in TICKERS:
        c = buscar_contratos(ticker)
        print("  %-5s %6d contratos encontrados (vencidos + vigentes)" % (ticker, len(c)))
        contratos += c
    descubiertos = len(contratos)

    univ = elegir_mensuales(contratos)
    if univ.empty:
        raise RuntimeError("No quedo ningun contrato mensual.")
    univ = univ.rename(columns={"symbol": "contract_symbol", "underlying_symbol": "underlying",
                                "type": "option_type", "strike_price": "strike"})
    cols = [c for c in ["contract_symbol", "underlying", "expiration_date", "option_type",
                        "strike", "style", "multiplier", "status"] if c in univ.columns]
    univ = univ[cols].sort_values(["underlying", "expiration_date", "option_type", "strike"])
    guardar(univ, os.path.join(CARPETA_HIST, "contratos_historicos.csv"))
    print("  Vencimientos mensuales: %d  |  jueves por feriado: %s"
          % (univ["expiration_date"].nunique(),
             sorted({v for v in univ["expiration_date"].unique()
                     if pd.Timestamp(v).dayofweek == 3}) or "ninguno"))

    titulo("OPCIONES - barras diarias (Alpaca OPRA con demora)")
    crudo = normalizar_barras(bajar_barras(univ["contract_symbol"].tolist()))
    guardar(crudo, os.path.join(CARPETA_HIST, "opciones_historicas.csv"))

    titulo("LIMPIEZA DEL PANEL")
    limpio, rep_op = limpiar_historico(crudo, spot)
    guardar(limpio.assign(observation_date=limpio["observation_date"].dt.date,
                          expiration_date=limpio["expiration_date"].dt.date),
            os.path.join(CARPETA, "opciones_limpias.csv"))
    reporte = pd.DataFrame(reporte_spot + rep_op)
    guardar(reporte, os.path.join(CARPETA, "reporte_calidad.csv"))
    print()
    print(reporte.to_string(index=False))

    resumen = pd.DataFrame([{
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_options": "Alpaca OPRA delayed daily bars",
        "source_underlying": "Yahoo Finance (yfinance), cierre nominal",
        "source_rate": f"Yahoo Finance {TICKER_TASA} (T-bill 13 semanas)",
        "start_date": DESDE_OPCIONES,
        "end_date": str(limpio["observation_date"].max().date()) if len(limpio) else "",
        "contracts_discovered": descubiertos,
        "monthly_contracts_selected": len(univ),
        "contracts_with_bars": int(crudo["contract_symbol"].nunique()) if len(crudo) else 0,
        "historical_bar_rows": len(crudo),
        "clean_rows": len(limpio),
        "selection_rule": "Vencimiento mensual (tercer viernes o jueves anterior si es feriado); "
                          "contratos vencidos y vigentes; sin filtro de strike en la descarga",
        "known_limitation": "Las barras historicas no traen bid/ask ni open interest; "
                            "el precio es el VWAP del dia, no sincronizado con el cierre del spot",
    }])
    guardar(resumen, os.path.join(CARPETA, "resumen_fuentes_datos.csv"))
    if len(limpio):
        print("\n  Panel limpio: %s a %s"
              % (limpio["observation_date"].min().date(), limpio["observation_date"].max().date()))
        print("  Filas por ticker:", limpio.groupby("underlying").size().to_dict())


# ==============================================================================
# 6. MAIN
# ==============================================================================

def main():
    if MODO not in ("diario", "historico"):
        sys.exit('MODO tiene que ser "diario" o "historico".')

    print("\nTP MAPF 2026 - Grupo 4 - Descarga de datos  |  MODO = %s" % MODO)
    print("Acciones: %s" % ", ".join(TICKERS))
    print("Carpeta de salida: %s" % CARPETA)
    os.makedirs(CARPETA, exist_ok=True)

    precios = bajar_precios()
    bajar_tasa()
    spot, reporte_spot = limpiar_subyacentes(precios)

    if MODO == "diario":
        modo_diario(spot)
    else:
        modo_historico(spot, reporte_spot)

    titulo("LISTO")
    for raiz, _, archivos in os.walk(CARPETA):
        for f in sorted(archivos):
            ruta = os.path.join(raiz, f)
            print("  %-48s %9.1f KB" % (os.path.relpath(ruta, _AQUI), os.path.getsize(ruta) / 1024))
    if MODO == "diario":
        print("\nSiguiente paso: correr ibt_mapf.py (lee datos/opciones_futuras_limpias.csv).")
        print("Volver a correr este archivo manana despues del cierre para sumar otra foto.\n")


def _fotos_para_paper(api, consultas, hilos, revisar=None):
    """GET de cadenas independientes, con paginacion y vigilancia en el hilo principal."""
    fotos={tk:{} for tk in consultas}
    tokens={tk:set() for tk in consultas}
    with ThreadPoolExecutor(max_workers=hilos) as pool:
        pendientes={pool.submit(api.request,'/v1beta1/options/snapshots/'+tk,
                                dict(params),data=True):tk
                    for tk,params in consultas.items()}
        while pendientes:
            terminadas,_=wait(pendientes,timeout=1,return_when=FIRST_COMPLETED)
            if revisar is not None:revisar()
            for futuro in terminadas:
                tk=pendientes.pop(futuro)
                respuesta=futuro.result()
                fotos[tk].update(respuesta.get('snapshots',{}))
                token=respuesta.get('next_page_token')
                if not token:continue
                if token in tokens[tk]:raise ValueError('Token repetido en cadena')
                tokens[tk].add(token)
                params=dict(consultas[tk],page_token=token)
                pendientes[pool.submit(api.request,'/v1beta1/options/snapshots/'+tk,
                                       params,data=True)]=tk
    return fotos


def _ppind_para_paper(api, tickers, inicio_venc, fin_venc, ref, revisar=None):
    """Metadata estatica diaria de contratos; nunca cachea quotes ni precios.

    Solo un booleano explicito del broker identifica Penny Program. Una
    respuesta parcial o fallida conserva lo observado y deja el resto como
    desconocido; tambien se cachea para no repetir el error cada diez segundos.
    """
    dia=ref.astimezone(ZoneInfo(NY)).date().isoformat()
    cache=getattr(api,'_cache_ppind_paper',None)
    if not isinstance(cache,dict) or cache.get('dia')!=dia:
        cache={'dia':dia,'consultas':{}}
        api._cache_ppind_paper=cache
    firma=(tuple(sorted(set(tickers))),str(inicio_venc),str(fin_venc))
    previo=cache['consultas'].get(firma)
    if previo is not None:return previo['ppind'],dict(previo['auditoria'],cache=True)
    observados={};recibidos=0;paginas=0;error=None;completa=False
    params={'underlying_symbols':','.join(firma[0]),'status':'active','limit':10000,
            'expiration_date_gte':inicio_venc,'expiration_date_lte':fin_venc}
    tokens=set()
    try:
        while True:
            # Se ejecuta fuera de workers: el journal y la vigilancia conservan
            # su hilo principal. Los errores de supervision no se silencian.
            if revisar is not None:revisar()
            respuesta=api.request('/v2/options/contracts',dict(params))
            if not isinstance(respuesta,dict):raise ValueError('Respuesta de metadata ausente o invalida')
            contratos=respuesta.get('option_contracts')
            if not isinstance(contratos,list):raise ValueError('Metadata de contratos ausente o invalida')
            paginas+=1;recibidos+=len(contratos)
            for contrato in contratos:
                if (isinstance(contrato,dict) and isinstance(contrato.get('symbol'),str)
                        and type(contrato.get('ppind')) is bool):
                    observados[contrato['symbol']]=contrato['ppind']
            token=respuesta.get('next_page_token')
            if not token:
                completa=True;break
            if token in tokens:raise ValueError('Token repetido en metadata de contratos')
            tokens.add(token);params['page_token']=token
    except (ConnectionError,TimeoutError,ValueError,OSError) as exc:
        error=f'{type(exc).__name__}: {str(exc)[:200]}'
    auditoria=dict(habilitada=True,fecha=dia,consultado_utc=ref.isoformat(),cache=False,
        completa=completa,paginas=paginas,contratos_recibidos=recibidos,
        ppind_observados=len(observados),error=error,fallback='incremento_conservador_si_ppind_desconocido')
    cache['consultas'][firma]={'ppind':observados,'auditoria':auditoria}
    return observados,dict(auditoria)


def descargar_para_paper(api, cfg, feed, destino, revisar=None):
    """Foto intradiaria con el mismo normalizador/limpieza; no descarga historicos.

    El cliente recibido usa la misma cuenta que enviara las ordenes. La tasa
    conserva la conversion T-bill del archivo; se actualiza como maximo una vez al dia.
    Spot y opciones conservan timestamps reales: edad y desfase maximos de
    60 segundos para OPRA o 1200 para indicative, sin exigir simultaneidad exacta.
    """
    from pathlib import Path
    inicio_descarga=time.perf_counter()
    tiempos={}
    if revisar is not None:revisar()
    if feed not in ('opra', 'indicative'):
        raise ValueError('Feed desconocido')
    limite_edad = 60 if feed == 'opra' else 1200
    ref = datetime.now(timezone.utc)
    tasa = Path(CARPETA) / "tasa_libre_riesgo.csv"
    if not tasa.exists() or datetime.fromtimestamp(tasa.stat().st_mtime, timezone.utc).date() < ref.date():
        bajar_tasa()
    inicio_venc = ref.astimezone(ZoneInfo(NY)).date().isoformat() if cfg.get('todos_vencimientos') else (ref+timedelta(days=2)).date().isoformat()
    fin_venc = cfg.get('vencimiento_maximo') or (ref+timedelta(days=int(cfg['T_max']*365))).date().isoformat()
    ppind={};auditoria_metadata={'habilitada':False}
    inicio_metadata=time.perf_counter()
    if cfg.get('usar_ticks_contrato'):
        ppind,auditoria_metadata=_ppind_para_paper(api,cfg['tickers'],inicio_venc,fin_venc,ref,revisar)
    tiempos['metadata_contratos']=time.perf_counter()-inicio_metadata
    trades = api.request('/v2/stocks/trades/latest', {'symbols':','.join(cfg['tickers']),'feed':'iex'}, data=True)['trades']
    tiempos['tasa_y_subyacentes']=time.perf_counter()-inicio_descarga-tiempos['metadata_contratos']
    hilos=max(1,min(4,int(cfg.get('hilos_datos',1))))
    consultas, spots = {}, []
    for tk in cfg['tickers']:
        if revisar is not None:revisar()
        trade=trades[tk]
        timestamp = pd.Timestamp(trade['t'])
        if pd.isna(timestamp) or timestamp.tzinfo is None:
            raise ValueError(f'{tk}: timestamp del subyacente ausente o sin zona horaria')
        edad=(pd.Timestamp.now(tz='UTC')-timestamp).total_seconds()
        if not 0 <= edad <= limite_edad or not np.isfinite(float(trade['p'])) or float(trade['p'])<=0:
            raise ValueError(f'{tk}: precio del subyacente viejo/invalido')
        spots.append({'symbol':tk,'observation_date':timestamp.tz_convert(NY).date(),
                      'close':trade['p'], 'underlying_timestamp':timestamp.isoformat()})
        params={'feed':feed,'limit':1000,'expiration_date_gte':inicio_venc,
                'expiration_date_lte':fin_venc}
        if not cfg.get('descargar_todos_strikes'):
            params.update(strike_price_gte=str(float(trade['p'])*cfg['moneyness_min']),
                          strike_price_lte=str(float(trade['p'])*cfg['moneyness_max']))
        consultas[tk]=params
    inicio_cadenas=time.perf_counter()
    # No se reutilizan precios: cada ciclo obtiene una foto nueva. Las paginas
    # de un ticker siguen en orden; solo tickers distintos se descargan a la vez.
    fotos=_fotos_para_paper(api,consultas,hilos,revisar)
    tiempos['cadenas']=time.perf_counter()-inicio_cadenas
    inicio_limpieza=time.perf_counter()
    crudo=normalizar_cadena(fotos)
    if crudo.empty:raise ValueError('Cadena vacia')
    timestamps_spot = {s['symbol']: s['underlying_timestamp'] for s in spots}
    crudo['underlying_timestamp'] = crudo.underlying.map(timestamps_spot)
    quotes_ts = pd.to_datetime(crudo.quote_timestamp, utc=True, errors='coerce')
    spot_ts = pd.to_datetime(crudo.underlying_timestamp, utc=True, errors='coerce')
    crudo['quote_underlying_lag_seconds'] = (quotes_ts - spot_ts).dt.total_seconds()
    guardar(crudo,str(destino/'cadena_cruda.csv'))
    ahora = pd.Timestamp.now(tz='UTC')
    edad = (ahora - quotes_ts).dt.total_seconds()
    edad_spot = (ahora - spot_ts).dt.total_seconds()
    sincronas = (edad.between(0, limite_edad) & edad_spot.between(0, limite_edad)
                 & crudo.quote_underlying_lag_seconds.abs().le(limite_edad))
    crudo=crudo.loc[sincronas].copy()
    if crudo.empty:raise ValueError('No hay quotes y subyacentes recientes/sincronizados para paper')
    tiempos['normalizar_y_filtrar']=time.perf_counter()-inicio_limpieza
    inicio_volumen=time.perf_counter()
    # latestTrade.size no es volumen diario; consultar barras de la fecha actual.
    volumen={}; symbols=crudo.contract_symbol.tolist()
    def volumen_lote(lote):
        encontrados={}
        params={'symbols':','.join(lote),'timeframe':'1Day','start':ref.date().isoformat(),'limit':10000}
        tokens=set()
        while True:
            try:respuesta=api.request('/v1beta1/options/bars',params,data=True)
            except urllib.error.HTTPError as exc:
                if exc.code!=403:raise
                print('Volumen sin permiso: se conserva como desconocido.');break
            for symbol,barras in (respuesta.get('bars') or {}).items():
                actuales=[b for b in barras if b['t'][:10]==ref.date().isoformat()]
                if actuales:encontrados[symbol]=sum(float(b['v']) for b in actuales)
            token=respuesta.get('next_page_token')
            if not token:break
            if token in tokens:raise ValueError('Token repetido en barras')
            tokens.add(token);params['page_token']=token
        return encontrados
    lotes=[symbols[inicio:inicio+100] for inicio in range(0,len(symbols),100)]
    # Solo consultas GET independientes; respeta el maximo de 100 simbolos.
    with ThreadPoolExecutor(max_workers=hilos) as pool:
        pendientes={pool.submit(volumen_lote,lote) for lote in lotes}
        while pendientes:
            terminadas,pendientes=wait(pendientes,timeout=1,return_when=FIRST_COMPLETED)
            if revisar is not None:revisar()
            for futuro in terminadas:volumen.update(futuro.result())
    tiempos['volumen']=time.perf_counter()-inicio_volumen
    inicio_limpieza=time.perf_counter()
    crudo['daily_volume']=crudo.contract_symbol.map(volumen)
    # Las consultas de volumen consumen tiempo: volver a comprobar frescura
    # antes de entregar la foto al modelo.
    fin_captura=pd.Timestamp.now(tz='UTC')
    frescas=(fin_captura-pd.to_datetime(crudo.quote_timestamp,utc=True)).dt.total_seconds().between(0,limite_edad)
    spots_frescos=(fin_captura-pd.to_datetime(crudo.underlying_timestamp,utc=True)).dt.total_seconds().between(0,limite_edad)
    crudo=crudo.loc[frescas & spots_frescos].copy()
    if crudo.empty:raise ValueError('Cotizaciones vencidas durante la descarga del volumen')
    limpio,resumen=limpiar_cadena(crudo,pd.DataFrame(spots),ref.date())
    limpio = limpio.merge(crudo[['contract_symbol', 'underlying_timestamp',
                                'quote_underlying_lag_seconds']],
                          on='contract_symbol', how='left', validate='one_to_one')
    limpio['source_feed']='Alpaca '+feed
    limpio['underlying_price_basis']='intradiario_nominal'
    if cfg.get('usar_ticks_contrato'):
        limpio['ppind']=pd.Series([ppind.get(s) for s in limpio.contract_symbol],index=limpio.index,dtype=object)
        limpio['ppind_fuente']=['Alpaca /v2/options/contracts' if type(v) is bool else 'no_disponible'
                              for v in limpio.ppind]
        limpio['ppind_fecha']=auditoria_metadata['fecha']
        auditoria_metadata.update(ppind_en_snapshot=sum(type(v) is bool for v in limpio.ppind),
                                  ppind_desconocidos=sum(type(v) is not bool for v in limpio.ppind))
    guardar(limpio,str(destino/'snapshot_modelo.csv'))
    print('Foto paper:',resumen)
    import json as json_auditoria
    filas=limpio.to_dict('records')
    tiempos['limpieza_final_y_archivos']=time.perf_counter()-inicio_limpieza
    tiempos['total']=time.perf_counter()-inicio_descarga
    auditoria=dict(feed=feed,contratos_recibidos=sum(len(f) for f in fotos.values()),
        contratos_frescos=len(crudo),contratos_validos=len(limpio),
        volumen_observado=int(limpio.daily_volume.notna().sum()),
        volumen_desconocido=int(limpio.daily_volume.isna().sum()),
        descargar_todos_strikes=bool(cfg.get('descargar_todos_strikes')),
        captura_utc=fin_captura.isoformat(),
        max_simbolos_por_consulta_volumen=100,
        hilos_datos=hilos,tiempos_segundos=tiempos,
        metadata_contratos=auditoria_metadata,
        por_ticker={tk:dict(recibidos=len(fotos[tk]),
            validos=int((limpio.underlying==tk).sum()),
            vencimientos=sorted(limpio.loc[limpio.underlying==tk,'expiration_date'].astype(str).unique().tolist()))
            for tk in cfg['tickers']})
    (destino/'auditoria_descarga.json').write_text(json_auditoria.dumps(auditoria,indent=2),encoding='utf-8')
    return filas


if __name__ == "__main__":
    main()
