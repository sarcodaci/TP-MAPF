# -*- coding: utf-8 -*-
"""
Created on Sun Nov 15 15:41:33 2026

@author: chicos
"""


import numpy as np
from scipy.integrate import quad
from scipy.stats import norm
# from scipy.optimize import least_squares
from scipy.optimize import differential_evolution
from scipy.optimize import brentq

# ============================================================
# 1. Precio B&S y su superficie de volatilidad implícita
# ============================================================

def black_scholes_price(S, K, T, t, r, sigma, option="call"):
    tau = T - t
    d1 = (np.log(S/K) + (r + sigma**2/2)*tau)/(sigma*np.sqrt(tau))
    d2 = d1 - sigma*np.sqrt(tau)

    if option == "call":
        return S*norm.cdf(d1) - K*np.exp(-r*tau)*norm.cdf(d2)
    if option == "put":
        return K*np.exp(-r*tau)*norm.cdf(-d2) - S*norm.cdf(-d1)

def iv_bs(S0, K, r, T, precio, tipo="call"):

    def error(sigma):
        return black_scholes_price(S0, K, T, 0, r, sigma, tipo) - precio

    return brentq(error, 1e-4, 3.0)


def preparar_datos_bs(datos, S0, r):

    df = datos.copy()
    df["mid"] = (df["bid"] + df["ask"]) / 2

    iv = []

    for _, fila in df.iterrows():
        try:
            sigma = iv_bs(S0, fila["strike"], r, fila["T"], fila["mid"], fila["tipo"])
        except ValueError:
            sigma = np.nan

        iv.append(sigma)

    df["iv"] = iv
    df["x"] = df["strike"] / S0

    return df.dropna(subset=["iv"]).reset_index(drop=True)


# 3. VOLATILITY SMILE / SURFACE

def vol_smile_bs(datos, S0, grado=2):

    ajustes = {}

    for T, grupo in datos.groupby("T"):
        ajustes[float(T)] = np.polyfit(grupo["x"], grupo["iv"], grado)

    tiempos = np.array(sorted(ajustes))

    def vol(K, T):
        x = K / S0
        vols = np.array([np.polyval(ajustes[t], x) for t in tiempos])
        return float(np.interp(T, tiempos, vols))

    return vol

# ============================================================
# 2. Precio y calibración de Heston/Heston-Nandi
# ============================================================

def heston_price(S, K, T, t, r, a, b, sigma, rho, v0, option="call"):
    # a=kappa*theta  b=kappa +lambda
    tau = T - t
    x = np.log(S)

    def characteristic(j, phi):
        u = 0.5 if j == 1 else -0.5
        bj = b - rho*sigma if j == 1 else b
        d = np.sqrt((rho*sigma*phi*1j-bj)**2 - sigma**2*(2*u*phi*1j-phi**2))
        g = (bj-rho*sigma*phi*1j+d)/(bj-rho*sigma*phi*1j-d)
        C = r*phi*1j*tau + (a/sigma**2)*((bj-rho*sigma*phi*1j+d)*tau-2*np.log((1-g*np.exp(d*tau))/(1-g)))
        D = ((bj-rho*sigma*phi*1j+d)/sigma**2)*((1-np.exp(d*tau))/(1-g*np.exp(d*tau)))
        return np.exp(C+D*v0+1j*phi*x)

    def probability(j):
        def integrand(phi):
            return np.real(np.exp(-1j*phi*np.log(K))*characteristic(j, phi)/(1j*phi))
        return 0.5 + quad(integrand, 1e-8, 200, epsabs=1e-8, epsrel=1e-8, limit=500)[0]/np.pi

    P1, P2 = probability(1), probability(2)
    
    if option == "call":
        return S*P1 - K*np.exp(-r*tau)*P2
    if option == "put":
        return K*np.exp(-r*tau)*(1-P2) - S*(1-P1)



def calibrate_heston(market_data, S, t, r, model="heston"):
    if model not in ("heston", "heston_nandi"):
        raise ValueError("Modelo no válido.")

    def errors(params):
        if model == "heston":
            a, b, sigma, rho, v0 = params
        else:
            a, b, sigma, v0 = params
            rho = 1

        return [heston_price(S, K, T, t, r, a, b, sigma, rho, v0, option) - price
                for K, T, price, option in market_data]

    lower = [1e-5, 0.01, 0.01, -0.99, 1e-5] if model == "heston" else [1e-5, 0.01, 0.01, 1e-5]
    upper = [2, 20, 3, 0.99, 1] if model == "heston" else [2, 20, 3, 1]

    result = differential_evolution(lambda params: np.sum(np.array(errors(params))**2), list(zip(lower, upper)), seed=42)

    if not result.success:
        raise RuntimeError(result.message)

    a, b, sigma, rho, v0 = result.x if model == "heston" else (*result.x[:3], 1, result.x[3])
    return {"a": a, "b": b, "sigma": sigma, "rho": rho, "v0": v0}

