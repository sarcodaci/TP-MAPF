"""Formulas numericas sin datos externos ni conexion al broker."""
import numpy as np
import pandas as pd
from scipy.special import ndtr

def _entero(valor, nombre, minimo=1):
    if isinstance(valor, (bool, np.bool_)) or not isinstance(valor, (int, np.integer)) or valor < minimo:
        raise ValueError(f"{nombre} debe ser entero >= {minimo}")
    return int(valor)


def _validar(S0, F, K, r, sigma, T, tipo):
    if tipo not in ("call", "put"):
        raise ValueError("tipo debe ser call o put")
    if not np.isfinite([S0, F, K, r, sigma, T]).all():
        raise ValueError("Entradas no finitas")
    if min(S0, F, K) <= 0 or min(sigma, T) < 0:
        raise ValueError("S0, F, K deben ser positivos; sigma y T no negativos")


def precio_bs(S0, F, K, r, sigma, T, tipo="call"):
    """Black-Scholes europeo en convencion forward: e^-rT [F N(d1)-K N(d2)]."""
    _validar(S0, F, K, r, sigma, T, tipo)
    signo = 1 if tipo == "call" else -1
    if T == 0:
        return float(max(signo * (S0 - K), 0))
    disc = np.exp(-r * T)
    if sigma == 0:
        return float(disc * max(signo * (F - K), 0))
    v = sigma * np.sqrt(T)
    d1 = (np.log(F / K) + 0.5 * v * v) / v
    d2 = d1 - v
    return float(max(disc * signo * (F * ndtr(signo * d1) - K * ndtr(signo * d2)), 0))


def griegas_bs(S0, F, K, r, sigma, T, tipo="call"):
    """Delta/gamma a q fijo; vega por 1.0 de sigma, rho por 1.0 de r.

    Theta es derivada respecto al tiempo calendario por ANIO. Todas mantienen
    q = r-ln(F/S0)/T fijo (F varia con S0, r y T al derivar).
    En vencimiento o sigma cero las griegas no suaves se rechazan explicitamente.
    """
    _validar(S0, F, K, r, sigma, T, tipo)
    if T == 0 or sigma == 0:
        raise ValueError("Griegas requieren T > 0 y sigma > 0")
    q = r - np.log(F / S0) / T
    v = sigma * np.sqrt(T)
    d1 = (np.log(F / K) + 0.5 * v * v) / v
    d2 = d1 - v
    phi = np.exp(-0.5 * d1 * d1) / np.sqrt(2 * np.pi)
    er, eq = np.exp(-r * T), np.exp(-q * T)
    signo = 1 if tipo == "call" else -1
    delta = signo * eq * ndtr(signo * d1)
    gamma = eq * phi / (S0 * v)
    vega = S0 * eq * phi * np.sqrt(T)
    theta = (-S0 * eq * phi * sigma / (2 * np.sqrt(T))
             - signo * r * K * er * ndtr(signo * d2)
             + signo * q * S0 * eq * ndtr(signo * d1))
    rho = signo * K * T * er * ndtr(signo * d2)
    return dict(precio=precio_bs(S0, F, K, r, sigma, T, tipo), delta=float(delta),
                gamma=float(gamma), vega=float(vega), theta=float(theta),
                rho=float(rho), q=float(q))


def precio_mc(S0, F, K, r, sigma, T, tipo="call", *, n_simulaciones=20000, semilla=2026):
    """Monte Carlo europeo Q: terminal exacto GBM y pares Z/-Z.

    El error estandar se calcula sobre PROMEDIOS DE PARES independientes.
    IC normal aproximado 95%; no mide error de modelo ni riesgo de mercado.
    """
    _validar(S0, F, K, r, sigma, T, tipo)
    n_simulaciones = _entero(n_simulaciones, "n_simulaciones", 4)
    if n_simulaciones % 2:
        raise ValueError("n_simulaciones debe ser par")
    rng = np.random.default_rng(_entero(semilla, "semilla", 0))
    z = rng.standard_normal(n_simulaciones // 2)
    signo = 1 if tipo == "call" else -1
    if T == 0 or sigma == 0:
        precio = precio_bs(S0, F, K, r, sigma, T, tipo)
        se = 0.0
    else:
        v = sigma * np.sqrt(T)
        st_up = F * np.exp(-0.5 * v * v + v * z)
        st_dn = F * np.exp(-0.5 * v * v - v * z)
        pares = np.exp(-r * T) * (np.maximum(signo * (st_up - K), 0)
                                  + np.maximum(signo * (st_dn - K), 0)) / 2
        precio = float(pares.mean())
        se = float(pares.std(ddof=1) / np.sqrt(len(pares)))
    return dict(precio=precio, error_estandar=se,
                ic95_inf=precio - 1.959963984540054 * se,
                ic95_sup=precio + 1.959963984540054 * se,
                n_simulaciones=n_simulaciones, n_pares=n_simulaciones // 2)


def volatilidad_leland(sigma, costo_proporcional, dt):
    """Ajuste aproximado para replicar payoff convexo; costo por lado negociado.

    sigma_L^2 = sigma^2 + 2*costo*sigma*sqrt(2/pi)/sqrt(dt).
    No es una volatilidad observada ni garantiza cobertura perfecta.
    """
    if not np.isfinite([sigma, costo_proporcional, dt]).all() or min(sigma, costo_proporcional) < 0 or dt <= 0:
        raise ValueError("sigma/costo no negativos, dt positivo, todos finitos")
    return float(np.sqrt(sigma * sigma + 2 * costo_proporcional * sigma * np.sqrt(2 / (np.pi * dt))))


def _delta_vector(S, K, r, q, sigma, T, tipo):
    signo = 1 if tipo == "call" else -1
    d1 = (np.log(S / K) + (r - q + sigma * sigma / 2) * T) / (sigma * np.sqrt(T))
    return signo * np.exp(-q * T) * ndtr(signo * d1)


def simular_cobertura(S0, F, K, r, sigma, T, tipo="call", *, N=20,
                      n_simulaciones=2000, semilla=2026, costo_proporcional=0.001,
                      factor_vol=1.0, shock_spot=0.0, metodo="bs"):
    """Replica de una unidad de payoff europeo: acciones + caja - payoff.

    Cartera autofinanciada, r unico para prestar/tomar; carry q continuo
    reinvertido en acciones sin costo de reinversion. Costos por cada compra/
    venta, apertura y liquidacion incluidas. No hay dividendos discretos,
    borrowing adicional ni ejercicio anticipado. Son escenarios Q, no P.

    Shock ocurre DESPUES del hedge inicial. sigma de trayectorias = sigma *
    factor_vol; sigma de hedge queda congelada (BS o ajuste Leland). Metodos
    con igual semilla usan las mismas trayectorias. Error positivo = superavit.
    """
    _validar(S0, F, K, r, sigma, T, tipo)
    N = _entero(N, "N")
    n_simulaciones = _entero(n_simulaciones, "n_simulaciones", 2)
    if sigma == 0 or T == 0:
        raise ValueError("Cobertura requiere sigma y T positivos")
    if not np.isfinite([costo_proporcional, factor_vol, shock_spot]).all() or costo_proporcional < 0 or factor_vol < 0 or shock_spot <= -1:
        raise ValueError("Costo/factor_vol no negativos; shock_spot > -1")
    if metodo not in ("bs", "leland"):
        raise ValueError("metodo debe ser bs o leland")
    rng = np.random.default_rng(_entero(semilla, "semilla", 0))
    dt = T / N
    q = r - np.log(F / S0) / T
    sigma_hedge = sigma if metodo == "bs" else volatilidad_leland(sigma, costo_proporcional, dt)
    prima = precio_bs(S0, F, K, r, sigma_hedge, T, tipo)
    acciones = np.full(n_simulaciones, _delta_vector(S0, K, r, q, sigma_hedge, T, tipo))
    costo = costo_proporcional * np.abs(acciones) * S0
    caja = prima - acciones * S0 - costo
    costo_total = costo.copy()
    S = np.full(n_simulaciones, S0 * (1 + shock_spot))
    sigma_path = sigma * factor_vol
    for j in range(1, N + 1):
        S *= np.exp((r - q - sigma_path ** 2 / 2) * dt + sigma_path * np.sqrt(dt) * rng.standard_normal(n_simulaciones))
        caja *= np.exp(r * dt)
        acciones *= np.exp(q * dt)
        if j == N:
            costo = costo_proporcional * np.abs(acciones) * S
            caja += acciones * S - costo
        else:
            nueva = _delta_vector(S, K, r, q, sigma_hedge, T - j * dt, tipo)
            cambio = nueva - acciones
            costo = costo_proporcional * np.abs(cambio) * S
            caja -= cambio * S + costo
            acciones = nueva
        costo_total += costo
    signo = 1 if tipo == "call" else -1
    payoff = np.maximum(signo * (S - K), 0)
    return pd.DataFrame(dict(S_final=S, prima=prima, payoff=payoff,
                             error_replica=caja - payoff, costo_total=costo_total))


def evaluar_coberturas(comparacion, cfg, opciones):
    """Una call ATM por ticker; misma muestra para comparar BS y Leland.

    La prima inicial de cada metodo es su costo teorico de replica; se informa
    tambien el error financiando ambos con la prima BS para comparacion justa.
    Un contrato equivale a mult_contrato unidades. Se permiten acciones
    fraccionarias y las frecuencias son supuestos, no valores optimizados.
    """
    filas = []
    for ticker, grupo in comparacion.groupby("ticker", sort=True):
        calls = grupo[grupo.tipo == "call"]
        if calls.empty:
            continue
        f = calls.loc[np.abs(np.log(calls.K / calls.F)).idxmin()]
        for N in opciones["pasos_cobertura"]:
            for escenario, shocks in opciones["escenarios"].items():
                for metodo in ("bs", "leland"):
                    sim = simular_cobertura(f.S0, f.F, f.K, f.r, f.sigma, f["T"], N=N,
                        n_simulaciones=opciones["n_simulaciones_cobertura"], semilla=opciones["semilla"],
                        costo_proporcional=opciones["costo_proporcional"], metodo=metodo, **shocks)
                    mult = cfg["mult_contrato"]
                    e = sim.error_replica.to_numpy() * mult
                    ajuste_financiacion = (sim.prima.iloc[0] - f.precio_bs) * np.exp(f.r * f["T"]) * mult
                    e_misma_prima = e - ajuste_financiacion
                    filas.append(dict(ticker=ticker, contrato=f.contrato, escenario=escenario,
                        metodo=metodo, N=N, dias_por_paso=f["T"] * 365 / N,
                        n_simulaciones=len(sim), semilla=opciones["semilla"],
                        costo_proporcional=opciones["costo_proporcional"], **shocks,
                        prima_inicial_usd=sim.prima.iloc[0] * mult,
                        prima_bs_usd=f.precio_bs * mult, error_medio_usd=e.mean(),
                        error_medio_misma_prima_bs_usd=e_misma_prima.mean(),
                        rmse_misma_prima_bs_usd=np.sqrt(np.mean(e_misma_prima ** 2)),
                        fraccion_deficit_misma_prima_bs=float(np.mean(e_misma_prima < 0)),
                        error_estandar_media_usd=e.std(ddof=1) / np.sqrt(len(e)),
                        rmse_usd=np.sqrt(np.mean(e * e)), percentil_5_usd=np.quantile(e, .05),
                        percentil_50_usd=np.quantile(e, .50), percentil_95_usd=np.quantile(e, .95),
                        fraccion_deficit=float(np.mean(e < 0)), costo_medio_usd=sim.costo_total.mean() * mult))
    return pd.DataFrame(filas)


