# -*- coding: utf-8 -*-
"""Experimento Monte Carlo reproducible de precios y cobertura BS/Leland.

PowerShell (desde esta carpeta):
    python -m simulaciones.experimento_completo
    python -m simulaciones.experimento_completo --replicas 3 --simulaciones 1000

Lee una comparacion local de la parte 2; NO es un backtest historico ni envia
ordenes. Una call ATM-forward por ticker fija S0, F, K, r, sigma y T ACT/365.
Precios bajo Q se contrastan con BS exacto: se evalua error NUMERICO, no ajuste
al mercado. Coberturas usan prima BS comun, acciones fraccionarias, carry
continuo y costos por lado. El stress no es una prediccion probabilistica P.
Frecuencias y costos son exogenos; no se optimizan usando las simulaciones.

Replicas independientes mediante SeedSequence; BS y Leland comparten caminos
dentro de cada replica. Los IC Student-t de diferencias usan replicas como
unidades independientes, sin contar caminos correlacionados como replicas.
Reutiliza los modelos documentados en ibt_mapf_parte2.py (BS, Boyle, Leland).
"""

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import argparse
import hashlib
import json
import platform

import numpy as np
import pandas as pd
import scipy
from scipy.stats import t as student_t

import ibt_mapf_parte2 as parte2


_AQUI = Path(__file__).resolve().parents[1]
CONFIG = deepcopy(parte2.CONFIG)
EXPERIMENTO = {
    "semilla": 2026,
    "n_MC": [1000, 5000, 20000],  # pares antiteticos: n_MC/2 observaciones independientes
    "replicas_precio": 20,
    "replicas_cobertura": 5,
    "n_simulaciones_cobertura": 2000,
    "pasos_cobertura": [6, 18, 36],
    "costo_proporcional": 0.001,  # por lado, apertura y liquidacion incluidas
    "escenarios": deepcopy(parte2.PARTE2["escenarios"]),
    "dir_salida": str(_AQUI / "Parte_2" / "experimentos"),
}
_METRICAS = ("error_medio_usd", "rmse_usd", "costo_medio_usd", "prob_deficit")


def _entero(valor, nombre, minimo):
    if isinstance(valor, (bool, np.bool_)) or not isinstance(valor, (int, np.integer)) or valor < minimo:
        raise ValueError(f"{nombre} debe ser entero >= {minimo}")
    return int(valor)


def validar_opciones(opciones):
    """Rechaza presupuestos o escenarios invalidos antes de crear resultados."""
    for nombre in ("replicas_precio", "replicas_cobertura", "n_simulaciones_cobertura"):
        _entero(opciones[nombre], nombre, 2)
    _entero(opciones["semilla"], "semilla", 0)
    for nombre, minimo in (("n_MC", 4), ("pasos_cobertura", 1)):
        valores = opciones[nombre]
        if not valores or len(set(valores)) != len(valores):
            raise ValueError(f"{nombre} requiere una lista no vacia sin duplicados")
        for valor in valores:
            _entero(valor, nombre, minimo)
            if nombre == "n_MC" and valor % 2:
                raise ValueError("Cada n_MC debe ser par")
    costo = opciones["costo_proporcional"]
    if not np.isfinite(costo) or costo < 0:
        raise ValueError("costo_proporcional debe ser finito y no negativo")
    if not opciones["escenarios"]:
        raise ValueError("Debe configurarse al menos un escenario")
    for nombre, shock in opciones["escenarios"].items():
        if set(shock) != {"factor_vol", "shock_spot"}:
            raise ValueError(f"Escenario {nombre}: requiere factor_vol y shock_spot")
        if not np.isfinite(list(shock.values())).all() or shock["factor_vol"] < 0 or shock["shock_spot"] <= -1:
            raise ValueError(f"Escenario invalido: {nombre}")


def resolver_comparacion(comparacion=None, base=None):
    """Una ruta explicita es exacta; el automatico solo acepta corridas completas."""
    if comparacion is not None:
        path = Path(comparacion).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"No existe comparacion: {path}")
        return path
    base = Path(base) if base is not None else _AQUI / "Parte_2" / "resultados"
    estados = list(base.glob("*/estado.json")) + list(base.glob("*/detalle/estado.json"))
    for estado_path in sorted(estados, reverse=True):
        try:
            estado = json.loads(estado_path.read_text(encoding="utf-8-sig"))
        except (ValueError, OSError):
            continue
        path = estado_path.parent / "comparacion_modelos.csv"
        if not path.exists():
            path = estado_path.parent / "detalle" / "comparacion_modelos.csv"
        if isinstance(estado, dict) and estado.get("estado") == "completado" and path.is_file():
            return path.resolve()
    raise FileNotFoundError(f"No hay comparacion de una corrida completada en {base}")


def seleccionar_contratos(comparacion, tickers=None):
    """Seleccion ATM al forward, con desempate determinista por strike/contrato."""
    requeridas = {"ticker", "contrato", "tipo", "S0", "F", "K", "r", "sigma", "T"}
    faltantes = requeridas - set(comparacion.columns)
    if faltantes:
        raise ValueError(f"Columnas ausentes: {sorted(faltantes)}")
    df = comparacion.copy()
    if tickers is not None:
        if not tickers or not set(tickers).issubset(set(df.ticker)):
            raise ValueError("Faltan tickers solicitados en la comparacion")
        df = df[df.ticker.isin(tickers)].copy()
    if df.empty or df[["ticker", "contrato", "tipo"]].isna().any().any():
        raise ValueError("Comparacion vacia o identificadores ausentes")
    if df.duplicated(["ticker", "contrato"]).any():
        raise ValueError("Contratos duplicados")
    if not df.tipo.isin(["call", "put"]).all():
        raise ValueError("tipo debe ser call o put")
    numericas = ["S0", "F", "K", "r", "sigma", "T"]
    df[numericas] = df[numericas].apply(pd.to_numeric, errors="raise")
    if not np.isfinite(df[numericas].to_numpy()).all() or (df[["S0", "F", "K", "sigma", "T"]] <= 0).any().any():
        raise ValueError("S0, F, K, sigma y T deben ser positivos; datos finitos")
    if {"fecha_ref", "vencimiento"}.issubset(df.columns):
        plazos = (pd.to_datetime(df.vencimiento, errors="raise") - pd.to_datetime(df.fecha_ref, errors="raise")).dt.total_seconds() / (365 * 86400)
        if not np.allclose(plazos, df["T"], rtol=0, atol=1e-10):
            raise ValueError("T no coincide con fechas ACT/365")
    seleccion = []
    for ticker, grupo in df.groupby("ticker", sort=True):
        calls = grupo[grupo.tipo == "call"].copy()
        if calls.empty:
            raise ValueError(f"{ticker}: falta call para el experimento")
        # Comparar strikes de un unico snapshot y plazo evita elegir entre fechas.
        for columna in ("S0", "F", "r", "sigma", "T"):
            if not np.allclose(calls[columna], calls[columna].iloc[0], rtol=1e-10, atol=1e-12):
                raise ValueError(f"{ticker}: multiples valores de {columna}; usar una sola comparacion")
        calls["distancia_atm"] = np.abs(np.log(calls.K / calls.F))
        seleccion.append(calls.sort_values(["distancia_atm", "K", "contrato"]).iloc[0])
    return pd.DataFrame(seleccion).reset_index(drop=True)


def semillas_independientes(semilla, cantidad):
    """Subsecuencias independientes; se registran semillas enteras reproducibles."""
    _entero(cantidad, "cantidad", 1)
    raiz = semilla if isinstance(semilla, np.random.SeedSequence) else np.random.SeedSequence(_entero(semilla, "semilla", 0))
    return [int(hija.generate_state(1, dtype=np.uint64)[0]) for hija in raiz.spawn(cantidad)]


def intervalo_replicas(valores):
    """IC aproximado de la media entre replicas, con varianza muestral ddof=1."""
    valores = np.asarray(valores, dtype=float)
    if valores.ndim != 1 or len(valores) < 2 or not np.isfinite(valores).all():
        raise ValueError("El IC requiere al menos dos replicas finitas independientes")
    media = float(valores.mean())
    se = float(valores.std(ddof=1) / np.sqrt(len(valores)))
    margen = float(student_t.ppf(0.975, len(valores) - 1)) * se
    return dict(media_replicas=media, se_entre_replicas=se,
                ic95_inf=media - margen, ic95_sup=media + margen, n_replicas=len(valores))


def experimentar_precios(contratos, opciones, semillas):
    filas = []
    for f in contratos.to_dict("records"):
        args = [float(f[k]) for k in ("S0", "F", "K", "r", "sigma", "T")]
        exacto = parte2.precio_bs(*args)
        for n_MC in opciones["n_MC"]:
            for replica in range(opciones["replicas_precio"]):
                semilla = next(semillas)
                mc = parte2.precio_mc(*args, n_simulaciones=n_MC, semilla=semilla)
                filas.append(dict(ticker=f["ticker"], contrato=f["contrato"], n_MC=n_MC,
                    replica=replica + 1, semilla=semilla, precio_bs=exacto,
                    precio_mc=mc["precio"], error=mc["precio"] - exacto,
                    error_estandar_mc=mc["error_estandar"], ic95_inf=mc["ic95_inf"],
                    ic95_sup=mc["ic95_sup"], cubre_bs=mc["ic95_inf"] <= exacto <= mc["ic95_sup"]))
    replicas = pd.DataFrame(filas)
    resumen = []
    for (ticker, contrato, n_MC), grupo in replicas.groupby(["ticker", "contrato", "n_MC"], sort=True):
        ic = intervalo_replicas(grupo.error)
        resumen.append(dict(ticker=ticker, contrato=contrato, n_MC=n_MC,
            n_replicas=len(grupo), precio_bs=grupo.precio_bs.iloc[0], sesgo=ic["media_replicas"],
            rmse=float(np.sqrt(np.mean(grupo.error ** 2))),
            se_media_entre_replicas=ic["se_entre_replicas"],
            sesgo_ic95_inf=ic["ic95_inf"], sesgo_ic95_sup=ic["ic95_sup"],
            se_mc_medio=grupo.error_estandar_mc.mean(), cobertura_ic95=grupo.cubre_bs.mean()))
    return replicas, pd.DataFrame(resumen)


def _resumir_metricas(replicas, claves):
    filas = []
    for valores, grupo in replicas.groupby(claves, sort=True):
        identificacion = dict(zip(claves, valores))
        for metrica in _METRICAS:
            filas.append(dict(**identificacion, metrica=metrica, **intervalo_replicas(grupo[metrica])))
    return pd.DataFrame(filas)


def experimentar_coberturas(contratos, opciones, semillas, mult_contrato):
    filas, diferencias = [], []
    for f in contratos.to_dict("records"):
        args = [float(f[k]) for k in ("S0", "F", "K", "r", "sigma", "T")]
        prima_bs = parte2.precio_bs(*args)
        for N in opciones["pasos_cobertura"]:
            for escenario, shocks in opciones["escenarios"].items():
                for replica in range(opciones["replicas_cobertura"]):
                    semilla = next(semillas)
                    comun = dict(ticker=f["ticker"], contrato=f["contrato"], N=N,
                        escenario=escenario, replica=replica + 1, semilla=semilla,
                        n_simulaciones=opciones["n_simulaciones_cobertura"],
                        costo_proporcional=opciones["costo_proporcional"], **shocks)
                    metricas, final_bs = {}, None
                    for metodo in ("bs", "leland"):
                        sim = parte2.simular_cobertura(*args, N=N, semilla=semilla, metodo=metodo,
                            n_simulaciones=opciones["n_simulaciones_cobertura"],
                            costo_proporcional=opciones["costo_proporcional"], **shocks)
                        if metodo == "bs":
                            final_bs = sim.S_final.to_numpy().copy()
                        elif not np.array_equal(final_bs, sim.S_final.to_numpy()):
                            raise RuntimeError("Las estrategias no comparten los caminos simulados")
                        # Quitar el capital inicial extra de Leland y sus intereses.
                        ajuste = (sim.prima.iloc[0] - prima_bs) * np.exp(f["r"] * f["T"])
                        error = (sim.error_replica.to_numpy() - ajuste) * mult_contrato
                        metricas[metodo] = dict(error_medio_usd=float(error.mean()),
                            rmse_usd=float(np.sqrt(np.mean(error ** 2))),
                            costo_medio_usd=float(sim.costo_total.mean() * mult_contrato),
                            prob_deficit=float(np.mean(error < 0)))
                        if not np.isfinite(list(metricas[metodo].values())).all():
                            raise FloatingPointError("Metricas de cobertura no finitas")
                        filas.append(dict(**comun, metodo=metodo,
                            prima_comun_bs_usd=prima_bs * mult_contrato, **metricas[metodo]))
                    diferencias.append(dict(**comun, **{k: metricas["leland"][k] - metricas["bs"][k] for k in _METRICAS}))
    replicas, pareadas = pd.DataFrame(filas), pd.DataFrame(diferencias)
    claves = ["ticker", "contrato", "N", "escenario"]
    return (replicas, _resumir_metricas(replicas, claves + ["metodo"]),
            pareadas, _resumir_metricas(pareadas, claves))


def ejecutar_experimento(comparacion=None, *, opciones=None, tickers=None, cfg=None):
    opciones = deepcopy(EXPERIMENTO if opciones is None else opciones)
    cfg = deepcopy(CONFIG if cfg is None else cfg)
    validar_opciones(opciones)
    mult = cfg["mult_contrato"]
    if not np.isfinite(mult) or mult <= 0:
        raise ValueError("mult_contrato debe ser positivo y finito")
    fuente = resolver_comparacion(comparacion)
    contenido = fuente.read_bytes()
    # Parsear exactamente los mismos bytes que se identifican en la metadata.
    from io import BytesIO
    contratos = seleccionar_contratos(pd.read_csv(BytesIO(contenido)), tickers)
    salida = Path(opciones["dir_salida"]).resolve() / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    salida.mkdir(parents=True, exist_ok=False)
    codigos = [Path(__file__).resolve(), Path(parte2.__file__).resolve(), Path(parte2.parte1.__file__).resolve(),
               _AQUI / 'simulaciones' / 'modelos.py']
    meta = dict(alcance="experimento_simulado_no_backtest_historico", ordenes_enviadas=0,
        comparacion=str(fuente), sha256_comparacion=hashlib.sha256(contenido).hexdigest(),
        sha256_codigo={p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in codigos},
        versiones=dict(python=platform.python_version(), numpy=np.__version__, pandas=pd.__version__, scipy=scipy.__version__),
        configuracion=opciones, mult_contrato=mult,
        convenciones=dict(T="ACT/365", r="continuo anual", sigma="anual",
            precio="USD por unidad de subyacente", cobertura="USD por contrato",
            carry="q=r-log(F/S0)/T continuo, no calendario de dividendos",
            prima="BS comun; error positivo = superavit terminal",
            diferencia="Leland menos BS, pareada a nivel de replica",
            incertidumbre="IC Student-t aproximado entre replicas; no es incertidumbre de modelo",
            seleccion="call mas cercana al forward; parametros y frecuencias exogenos sin optimizacion"))
    (salida / "configuracion.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    contratos.to_csv(salida / "contratos_seleccionados.csv", index=False)
    estado_path = salida / "estado.json"
    estado = dict(estado="ejecutando", alcance=meta["alcance"], ordenes_enviadas=0)
    estado_path.write_text(json.dumps(estado, indent=2), encoding="utf-8")
    try:
        raiz_precio, raiz_cobertura = np.random.SeedSequence(opciones["semilla"]).spawn(2)
        cantidad_precio = len(contratos) * len(opciones["n_MC"]) * opciones["replicas_precio"]
        cantidad_cobertura = len(contratos) * len(opciones["pasos_cobertura"]) * len(opciones["escenarios"]) * opciones["replicas_cobertura"]
        print(f"Experimento simulado: {len(contratos)} tickers | Datos: {fuente}", flush=True)
        replicas, resumen = experimentar_precios(contratos, opciones, iter(semillas_independientes(raiz_precio, cantidad_precio)))
        replicas.to_csv(salida / "replicas_precios.csv", index=False)
        resumen.to_csv(salida / "resumen_precios.csv", index=False)
        print("Comparando coberturas con prima BS comun y caminos pareados...", flush=True)
        tablas = experimentar_coberturas(contratos, opciones, iter(semillas_independientes(raiz_cobertura, cantidad_cobertura)), mult)
        for nombre, tabla in zip(("replicas_cobertura", "resumen_cobertura", "replicas_diferencias_pareadas", "resumen_diferencias_pareadas"), tablas):
            tabla.to_csv(salida / f"{nombre}.csv", index=False)
        estado.update(estado="completado", tickers=list(contratos.ticker),
                      replicas_precio=len(replicas), replicas_cobertura=len(tablas[0]))
    except Exception as exc:
        estado.update(estado="fallido", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        estado_path.write_text(json.dumps(estado, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Estado: completado\nResultados: {salida}", flush=True)
    return salida


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--comparacion", help="comparacion_modelos.csv; defecto: ultima corrida completada")
    parser.add_argument("--tickers", nargs="+", help="Subconjunto de tickers presentes en la comparacion")
    parser.add_argument("--replicas", type=int, help="Replicas independientes para ambos estudios (>=2)")
    parser.add_argument("--simulaciones", type=int, help="Unico n_MC par (>=4) y caminos por replica de cobertura")
    parser.add_argument("--semilla", type=int, help="Semilla raiz no negativa")
    parser.add_argument("--salida", help="Carpeta base de resultados; siempre crea una subcarpeta nueva")
    args = parser.parse_args()
    opciones = deepcopy(EXPERIMENTO)
    if args.replicas is not None:
        opciones.update(replicas_precio=args.replicas, replicas_cobertura=args.replicas)
    if args.simulaciones is not None:
        opciones.update(n_MC=[args.simulaciones], n_simulaciones_cobertura=args.simulaciones)
    if args.semilla is not None:
        opciones["semilla"] = args.semilla
    if args.salida is not None:
        opciones["dir_salida"] = args.salida
    ejecutar_experimento(args.comparacion, opciones=opciones, tickers=args.tickers)


if __name__ == "__main__":
    main()
