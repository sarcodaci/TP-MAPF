"""Pruebas numéricas independientes de la parte 2, sin datos ni broker.

Ejecutar desde TP_1_final: python -m unittest discover -s pruebas -p test_parte2.py -v
Los casos deterministas son datos sintéticos de verificación, no resultados
empíricos. La convención de carry conserva q al variar S0, r y T.
"""

import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ibt_mapf as parte1
import ibt_mapf_parte2 as parte2


def _precio_delta_referencia(S0, K, r, q, sigma, T, tipo):
    """Referencia escalar con erf, independiente de las funciones probadas."""
    normal = lambda x: 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))
    d1 = (math.log(S0 / K) + (r - q + sigma**2 / 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    signo = 1 if tipo == "call" else -1
    precio = signo * (
        S0 * math.exp(-q * T) * normal(signo * d1)
        - K * math.exp(-r * T) * normal(signo * d2)
    )
    delta = signo * math.exp(-q * T) * normal(signo * d1)
    return precio, delta


class BlackScholesTests(unittest.TestCase):
    def test_referencia_clasica_call_y_put(self):
        S0, K, r, sigma, T = 100.0, 100.0, 0.05, 0.20, 1.0
        F = S0 * math.exp(r * T)
        self.assertAlmostEqual(parte2.precio_bs(S0, F, K, r, sigma, T), 10.450583572185565, places=11)
        self.assertAlmostEqual(parte2.precio_bs(S0, F, K, r, sigma, T, "put"), 5.573526022256971, places=11)

    def test_paridad_con_carry_y_tasa_negativa(self):
        for r, q in ((0.04, 0.025), (-0.015, 0.02), (0.0, -0.01)):
            for K in (70.0, 100.0, 140.0):
                with self.subTest(r=r, q=q, K=K):
                    S0, T, sigma = 100.0, 0.7, 0.30
                    F = S0 * math.exp((r - q) * T)
                    call = parte2.precio_bs(S0, F, K, r, sigma, T)
                    put = parte2.precio_bs(S0, F, K, r, sigma, T, "put")
                    self.assertAlmostEqual(call - put, math.exp(-r * T) * (F - K), places=11)
                    self.assertGreaterEqual(call, max(math.exp(-r * T) * (F - K), 0.0) - 1e-12)
                    self.assertLessEqual(call, S0 * math.exp(-q * T) + 1e-12)

    def test_vencimiento_y_volatilidad_cero(self):
        for tipo in ("call", "put"):
            signo = 1 if tipo == "call" else -1
            for K in (90.0, 100.0, 115.0):
                with self.subTest(tipo=tipo, K=K):
                    self.assertEqual(parte2.precio_bs(100, 100, K, 0.03, 0.2, 0, tipo), max(signo * (100 - K), 0))
                    esperado = math.exp(-0.03 * 0.5) * max(signo * (103 - K), 0)
                    self.assertAlmostEqual(parte2.precio_bs(100, 103, K, 0.03, 0, 0.5, tipo), esperado, places=12)

    def test_cinco_griegas_por_diferencias_finitas_a_q_fijo(self):
        S0, K, r, q, sigma, T = 103.0, 100.0, 0.04, 0.025, 0.27, 0.8
        for tipo in ("call", "put"):
            with self.subTest(tipo=tipo):
                def precio(s=S0, tasa=r, vol=sigma, plazo=T):
                    forward = s * math.exp((tasa - q) * plazo)
                    return parte2.precio_bs(s, forward, K, tasa, vol, plazo, tipo)

                g = parte2.griegas_bs(S0, S0 * math.exp((r - q) * T), K, r, sigma, T, tipo)
                hs, h = S0 * 1e-4, 1e-5
                esperado = {
                    "delta": (precio(s=S0 + hs) - precio(s=S0 - hs)) / (2 * hs),
                    "gamma": (precio(s=S0 + hs) - 2 * precio() + precio(s=S0 - hs)) / hs**2,
                    "vega": (precio(vol=sigma + h) - precio(vol=sigma - h)) / (2 * h),
                    "theta": (precio(plazo=T - h) - precio(plazo=T + h)) / (2 * h),
                    "rho": (precio(tasa=r + h) - precio(tasa=r - h)) / (2 * h),
                }
                self.assertAlmostEqual(g["precio"], precio(), places=12)
                for nombre, valor in esperado.items():
                    self.assertAlmostEqual(g[nombre], valor, delta=2e-6, msg=nombre)

    def test_convergencia_crr_europeo(self):
        S0, K, r, q, sigma, T = 100.0, 100.0, 0.05, 0.02, 0.2, 1.0
        F = S0 * math.exp((r - q) * T)
        for tipo in ("call", "put"):
            with self.subTest(tipo=tipo):
                exacto = parte2.precio_bs(S0, F, K, r, sigma, T, tipo)
                grueso = parte1.precio_crr(S0, F, K, r, sigma, T, 100, tipo, False)
                fino = parte1.precio_crr(S0, F, K, r, sigma, T, 1200, tipo, False)
                self.assertLess(abs(fino - exacto), abs(grueso - exacto))
                self.assertLess(abs(fino - exacto), 0.005)


class MonteCarloTests(unittest.TestCase):
    def test_error_estandar_se_calcula_sobre_pares(self):
        S0, F, K, r, sigma, T = 100., 101., 100., .04, .3, .5
        n, semilla = 4000, 71
        z = np.random.default_rng(semilla).standard_normal(n // 2)
        v = sigma * math.sqrt(T)
        payoffs = [np.maximum(F * np.exp(-v*v/2 + signo*v*z) - K, 0)
                   for signo in (1, -1)]
        pares = math.exp(-r*T) * (payoffs[0] + payoffs[1]) / 2
        obtenido = parte2.precio_mc(S0, F, K, r, sigma, T, n_simulaciones=n, semilla=semilla)
        self.assertAlmostEqual(obtenido['precio'], pares.mean(), places=12)
        self.assertAlmostEqual(obtenido['error_estandar'], pares.std(ddof=1)/math.sqrt(n//2), places=12)

    def test_precio_intervalo_y_pares_independientes(self):
        S0, F, K, r, sigma, T = 100.0, 102.0, 105.0, 0.04, 0.28, 0.75
        for tipo in ("call", "put"):
            with self.subTest(tipo=tipo):
                resultado = parte2.precio_mc(S0, F, K, r, sigma, T, tipo, n_simulaciones=20000, semilla=2026)
                exacto = parte2.precio_bs(S0, F, K, r, sigma, T, tipo)
                self.assertGreater(resultado["error_estandar"], 0.0)
                self.assertLessEqual(abs(resultado["precio"] - exacto), 5 * resultado["error_estandar"] + 1e-10)
                self.assertLess(resultado["ic95_inf"], resultado["precio"])
                self.assertGreater(resultado["ic95_sup"], resultado["precio"])
                self.assertAlmostEqual(resultado["precio"] - resultado["ic95_inf"], resultado["ic95_sup"] - resultado["precio"], places=11)
                ancho = (resultado["ic95_sup"] - resultado["ic95_inf"]) / (2 * resultado["error_estandar"])
                self.assertAlmostEqual(ancho, 1.96, delta=5e-5)
                self.assertEqual(resultado["n_simulaciones"], 20000)
                self.assertEqual(resultado["n_pares"], 10000)

    def test_reproducibilidad_y_rng_global_inalterado(self):
        argumentos = (100.0, 102.0, 100.0, 0.04, 0.2, 0.5)
        estado_antes = np.random.get_state()
        uno = parte2.precio_mc(*argumentos, n_simulaciones=1000, semilla=14)
        dos = parte2.precio_mc(*argumentos, n_simulaciones=1000, semilla=14)
        estado_despues = np.random.get_state()
        self.assertEqual(uno, dos)
        self.assertEqual(estado_antes[0], estado_despues[0])
        np.testing.assert_array_equal(estado_antes[1], estado_despues[1])
        self.assertEqual(estado_antes[2:], estado_despues[2:])

    def test_casos_deterministas_sin_incertidumbre_monte_carlo(self):
        for sigma, T, F in ((0.0, 0.5, 104.0), (0.2, 0.0, 100.0)):
            for tipo in ("call", "put"):
                with self.subTest(sigma=sigma, T=T, tipo=tipo):
                    resultado = parte2.precio_mc(100, F, 98, 0.04, sigma, T, tipo, n_simulaciones=100)
                    exacto = parte2.precio_bs(100, F, 98, 0.04, sigma, T, tipo)
                    self.assertAlmostEqual(resultado["precio"], exacto, places=12)
                    self.assertAlmostEqual(resultado["error_estandar"], 0, places=12)
                    self.assertAlmostEqual(resultado["ic95_inf"], exacto, places=12)
                    self.assertAlmostEqual(resultado["ic95_sup"], exacto, places=12)


class LelandYCoberturaTests(unittest.TestCase):
    def test_resumen_coberturas_unidades_y_prima_comparable(self):
        T = .25
        p = parte2.precio_bs(100., 101., 100., .03, .2, T)
        foto = pd.DataFrame([dict(ticker='TEST', contrato='TEST_CALL', tipo='call',
            S0=100., F=101., K=100., r=.03, sigma=.2, T=T, precio_bs=p)])
        opciones = dict(parte2.PARTE2, pasos_cobertura=[4], n_simulaciones_cobertura=20,
                        escenarios={'base_Q': dict(factor_vol=1., shock_spot=0.)})
        tabla = parte2.evaluar_coberturas(foto, parte2.CONFIG, opciones)
        self.assertEqual(len(tabla), 2)
        np.testing.assert_allclose(tabla.dias_por_paso, T*365/4)
        np.testing.assert_allclose(tabla.prima_bs_usd, p*100)
        esperado = tabla.error_medio_usd - (tabla.prima_inicial_usd-tabla.prima_bs_usd)*math.exp(.03*T)
        np.testing.assert_allclose(tabla.error_medio_misma_prima_bs_usd, esperado)

    def test_leland_convencion_costo_una_direccion(self):
        sigma, costo, dt = 0.25, 0.001, 1 / 252
        esperado = math.sqrt(sigma**2 + 2 * costo * sigma * math.sqrt(2 / (math.pi * dt)))
        self.assertAlmostEqual(parte2.volatilidad_leland(sigma, costo, dt), esperado, places=13)
        self.assertEqual(parte2.volatilidad_leland(sigma, 0.0, dt), sigma)
        self.assertGreater(parte2.volatilidad_leland(sigma, costo, dt / 4), esperado)

    def test_caja_autofinanciada_carry_y_costos_apertura_liquidacion(self):
        S0, K, r, q, sigma, T = 100.0, 100.0, 0.04, 0.025, 0.2, 0.5
        F = S0 * math.exp((r - q) * T)
        for tipo in ("call", "put"):
            for costo, shock in ((0.0, 0.0), (0.001, 0.0), (0.001, 0.10), (0.001, -0.10)):
                with self.subTest(tipo=tipo, costo=costo, shock=shock):
                    prima, delta = _precio_delta_referencia(S0, K, r, q, sigma, T, tipo)
                    S_final = S0 * (1 + shock) * math.exp((r - q) * T)
                    acciones_final = delta * math.exp(q * T)
                    apertura = costo * abs(delta) * S0
                    cierre = costo * abs(acciones_final) * S_final
                    caja_inicial = prima - delta * S0 - apertura
                    signo = 1 if tipo == "call" else -1
                    payoff = max(signo * (S_final - K), 0.0)
                    error = caja_inicial * math.exp(r * T) + acciones_final * S_final - cierre - payoff
                    resultado = parte2.simular_cobertura(
                        S0, F, K, r, sigma, T, tipo,
                        N=1, n_simulaciones=8, factor_vol=0, shock_spot=shock,
                        costo_proporcional=costo, metodo="bs", semilla=23,
                    )
                    self.assertEqual(len(resultado), 8)
                    np.testing.assert_allclose(resultado["S_final"], S_final, rtol=0, atol=1e-10)
                    np.testing.assert_allclose(resultado["prima"], prima, rtol=0, atol=1e-10)
                    np.testing.assert_allclose(resultado["error_replica"], error, rtol=0, atol=1e-10)
                    np.testing.assert_allclose(resultado["costo_total"], apertura + cierre, rtol=0, atol=1e-10)

    def test_bs_y_leland_comparten_escenarios_y_costo_cero(self):
        args = (100.0, 101.0, 100.0, 0.03, 0.25, 0.5)
        cfg = dict(N=12, n_simulaciones=128, semilla=37, costo_proporcional=0.001)
        bs = parte2.simular_cobertura(*args, metodo="bs", **cfg)
        leland = parte2.simular_cobertura(*args, metodo="leland", **cfg)
        np.testing.assert_array_equal(bs["S_final"], leland["S_final"])
        self.assertTrue(np.isfinite(bs[["error_replica", "costo_total", "S_final", "prima"]]).all().all())
        self.assertTrue((bs["costo_total"] >= 0).all())
        cfg["costo_proporcional"] = 0.0
        bs = parte2.simular_cobertura(*args, metodo="bs", **cfg)
        leland = parte2.simular_cobertura(*args, metodo="leland", **cfg)
        for col in ("S_final", "prima", "error_replica", "costo_total"):
            np.testing.assert_allclose(bs[col], leland[col], rtol=0, atol=1e-12)

    def test_cobertura_reproducible(self):
        args = (100.0, 101.0, 100.0, 0.03, 0.25, 0.5)
        cfg = dict(N=8, n_simulaciones=64, semilla=9, costo_proporcional=0.001)
        pd.testing.assert_frame_equal(parte2.simular_cobertura(*args, **cfg), parte2.simular_cobertura(*args, **cfg))


class ValidacionEntradasTests(unittest.TestCase):
    def test_dominio_precios_y_griegas(self):
        base = dict(S0=100.0, F=102.0, K=100.0, r=0.03, sigma=0.2, T=0.5, tipo="call")
        casos = (("S0", 0), ("S0", -1), ("F", 0), ("K", 0),
                 ("sigma", -0.01), ("T", -0.1), ("r", float("nan")),
                 ("F", float("inf")), ("tipo", "CALL_INVENTADA"))
        for funcion in (parte2.precio_bs, parte2.griegas_bs, parte2.precio_mc):
            for nombre, valor in casos:
                with self.subTest(funcion=funcion.__name__, nombre=nombre, valor=valor):
                    with self.assertRaises(ValueError):
                        funcion(**dict(base, **{nombre: valor}))
        for nombre in ("sigma", "T"):
            with self.subTest(griega_no_regular=nombre):
                with self.assertRaises(ValueError):
                    parte2.griegas_bs(**dict(base, **{nombre: 0}))

    def test_numero_simulaciones_monte_carlo_entero_par(self):
        for n in (0, 2, 3, 999, 1000.5, True):
            with self.subTest(n=n):
                with self.assertRaises(ValueError):
                    parte2.precio_mc(100, 102, 100, 0.03, 0.2, 0.5, n_simulaciones=n)

    def test_leland_rechaza_costos_y_plazos_invalidos(self):
        for sigma, costo, dt in ((0.2, -0.01, 0.1), (0.2, 0.01, 0), (0.2, 0.01, -0.1),
                                (-0.2, 0.01, 0.1), (0.2, float("nan"), 0.1)):
            with self.subTest(sigma=sigma, costo=costo, dt=dt):
                with self.assertRaises(ValueError):
                    parte2.volatilidad_leland(sigma, costo, dt)

    def test_cobertura_rechaza_escenarios_invalidos(self):
        for kw in (dict(N=0), dict(N=1.5), dict(N=True), dict(n_simulaciones=0),
                   dict(costo_proporcional=-0.01), dict(factor_vol=-1), dict(shock_spot=-1),
                   dict(shock_spot=float("nan")), dict(metodo="inexistente")):
            with self.subTest(**kw):
                with self.assertRaises(ValueError):
                    parte2.simular_cobertura(100, 102, 100, 0.03, 0.2, 0.5, **kw)


class IntegracionModeloTests(unittest.TestCase):
    def test_bump_invalido_preserva_comparacion_base(self):
        T, r, S0 = 36/365, .04, 100.
        fwd = lambda t: S0*math.exp(r*t)
        vol = lambda k, t: .2
        ibt = parte1.construir_ibt(S0, fwd, r, T, 8, vol)
        df = pd.DataFrame([dict(T=T, strike=100., option_type='call',
            contract_symbol='TEST', fecha_ref='2026-09-10', bid=2., ask=3., mid=2.5,
            liq_exec=True)])
        res = dict(S0_eff=S0, T_obj=T, r=r, F_curva=fwd, vol=vol, df=df,
                   N=8, coefs={}, ibt=ibt, confiable=True, motivo_calidad='', ticker='TEST')
        with patch.object(parte1, 'construir_ibt', side_effect=ValueError('bump invalido')), \
             patch.object(parte2, 'precio_mc', side_effect=AssertionError('MC no debe ejecutarse')):
            tabla = parte2.comparar_modelos(res, opciones=dict(parte2.PARTE2, n_simulaciones=100))
        self.assertEqual(len(tabla), 1)
        self.assertNotIn('precio_mc', tabla.columns)
        self.assertTrue(np.isfinite(tabla[['precio_bs','precio_ibt_europeo']]).all().all())
        self.assertTrue(tabla.vega_ibt_paralela_1pp.isna().all())
        self.assertFalse(tabla.bump_confiable.any())
        self.assertIn('bump invalido', tabla.motivo_bump.iloc[0])


if __name__ == "__main__":
    unittest.main()
