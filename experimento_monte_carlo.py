"""Prueba aleatoria independiente. Parametros de ejemplo, sin Alpaca ni CSV.

Ejemplo: python experimento_monte_carlo.py --semilla 2026
Sin --semilla cambia la muestra en cada ejecucion y se informa la semilla usada.
Precios europeos bajo GBM neutral al riesgo; no es un backtest.
"""
import argparse
import secrets
import numpy as np
from simulaciones.modelos import precio_bs, precio_mc
from salidas import RAIZ

# Valores ilustrativos editables: no son cotizaciones observadas.
S0 = 100.0
K = 100.0
r = 0.04
q = 0.02
sigma = 0.20
T = 0.5                       # anios ACT/365
N_SIMULACIONES = 20000        # numero par de trayectorias


def probar(*, semilla=None, simulaciones=N_SIMULACIONES, spot=S0,
           strike=K, tasa=r, dividendo=q, volatilidad=sigma, plazo=T, tipo='call'):
    if not np.isfinite(dividendo):
        raise ValueError('El carry q debe ser finito')
    semilla = secrets.randbits(32) if semilla is None else semilla
    F = spot * np.exp((tasa - dividendo) * plazo)
    mc = precio_mc(spot, F, strike, tasa, volatilidad, plazo, tipo,
                   n_simulaciones=simulaciones, semilla=semilla)
    bs = precio_bs(spot, F, strike, tasa, volatilidad, plazo, tipo)
    return dict(semilla=semilla, precio_bs=bs, **mc)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--semilla', type=int)
    parser.add_argument('--simulaciones', type=int, default=N_SIMULACIONES)
    for nombre, defecto in [('spot', S0), ('strike', K), ('tasa', r),
                             ('dividendo', q), ('volatilidad', sigma), ('plazo', T)]:
        parser.add_argument('--' + nombre, type=float, default=defecto)
    parser.add_argument('--tipo', choices=['call', 'put'], default='call')
    args = parser.parse_args(argv)
    res = probar(**vars(args))
    texto = (f"PRUEBA ALEATORIA - parametros de ejemplo; no son datos de mercado\n"
             f"Semilla: {res['semilla']} | Trayectorias: {args.simulaciones}\n"
             f"S0={args.spot}, K={args.strike}, r={args.tasa}, q={args.dividendo}, "
             f"sigma={args.volatilidad}, T={args.plazo} anios, {args.tipo}\n"
             f"Black-Scholes: USD {res['precio_bs']:.4f}\n"
             f"Monte Carlo: USD {res['precio']:.4f}\n"
             f"IC 95% de simulacion: [{res['ic95_inf']:.4f}, {res['ic95_sup']:.4f}]\n"
             "USD por accion subyacente. No es rentabilidad ni backtest.\n")
    salida = RAIZ / 'Resultados'
    salida.mkdir(exist_ok=True)
    (salida / 'monte_carlo.txt').write_text(texto, encoding='utf-8')
    print(texto, end='')
    return res


if __name__ == '__main__':
    main()
