"""Pruebas numericas Heston sin red, broker ni credenciales."""
import sys
from pathlib import Path
import unittest

import numpy as np
from scipy.integrate import quad

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from heston import (black_scholes_price, calibrate_heston, heston_delta,
                    heston_deltas, heston_price, heston_prices, iv_bs)


def referencia_quad(S, K, tau, r, p, q):
    """Probabilidades P1/P2 separadas + quad, sin helpers del nuevo motor.

    Distinta parametrizacion de la CF y otro integrador que la CF normalizada
    con argumento desplazado del motor. La rama exp(+d*T) del original tiene
    saltos del log complejo incluso antes del overflow, y no sirve de oracle.
    """
    a, b, xi, rho, v0 = [p[x] for x in ('a', 'b', 'sigma', 'rho', 'v0')]
    def probability(j):
        u = .5 if j == 1 else -.5
        bj = b-rho*xi if j == 1 else b
        def integrand(phi):
            z = 1j*phi
            d = np.sqrt((rho*xi*z-bj)**2-xi*xi*(2*u*z-phi*phi))
            g = (bj-rho*xi*z-d)/(bj-rho*xi*z+d)
            C = (r-q)*z*tau+a/(xi*xi)*((bj-rho*xi*z-d)*tau-
                2*np.log((1-g*np.exp(-d*tau))/(1-g)))
            D = (bj-rho*xi*z-d)/(xi*xi)*(1-np.exp(-d*tau))/(1-g*np.exp(-d*tau))
            return float(np.real(np.exp(C+D*v0+z*np.log(S/K))/z))
        return .5+quad(integrand, 1e-8, 500., epsabs=1e-10, epsrel=1e-10, limit=500)[0]/np.pi
    return S*np.exp(-q*tau)*probability(1)-K*np.exp(-r*tau)*probability(2)


class HestonNumericoTests(unittest.TestCase):
    def setUp(self):
        self.p = dict(a=.08, b=2., sigma=.3, rho=-.7, v0=.04)

    def test_precio_contra_integracion_adaptativa_independiente(self):
        for S, K, T, r, q in [(100., 100., 1., .03, 0.),
                               (117., 125., .25, .04, .025),
                               (80., 65., 2., -.005, .035)]:
            with self.subTest(K=K, T=T):
                price = heston_price(S, K, T, 0, r, **self.p, q=q)
                self.assertAlmostEqual(price, referencia_quad(S, K, T, r, self.p, q), delta=2e-7)

    def test_paridad_call_put_con_dividendos(self):
        ks = np.array([70., 85., 100., 115., 130.])
        T, r, q = .7, .04, .025
        call = heston_prices(100., ks, T, r, self.p, 'call', q)
        put = heston_prices(100., ks, T, r, self.p, 'put', q)
        np.testing.assert_allclose(call-put, 100*np.exp(-q*T)-ks*np.exp(-r*T), atol=1e-12)

    def test_limite_bs_y_varianza_deterministica_no_constante(self):
        for a, b, v0 in [(.08, 2., .04), (.06, 1.5, .09)]:
            p = dict(a=a, b=b, sigma=1e-8, rho=-.7, v0=v0)
            T = .8
            var = a/b*T+(v0-a/b)*(1-np.exp(-b*T))/b
            sigma = np.sqrt(var/T)
            for K, typ in [(85., 'put'), (100., 'call'), (115., 'call')]:
                value = heston_price(100., K, T, 0., .03, **p, option=typ, q=.02)
                bs = black_scholes_price(100., K, T, 0., .03, sigma, typ, .02)
                self.assertAlmostEqual(value, bs, places=10)

    def test_estres_cola_lenta_plazo_corto_y_precision(self):
        ks = np.array([70., 85., 100., 115., 130.])
        for p in [self.p, dict(a=.03, b=.5, sigma=1.2, rho=-.95, v0=.08),
                  dict(a=.12, b=1., sigma=.6, rho=.8, v0=.03)]:
            for T in [.005, .05, .5, 3.]:
                with self.subTest(rho=p['rho'], T=T):
                    value = heston_prices(100., ks, T, .03, p)
                    fine = heston_prices(100., ks, T, .03, p, integration_order=256,
                                         integration_limit=400.)
                    np.testing.assert_allclose(value, fine, atol=1e-6, rtol=1e-7)
                    self.assertTrue(np.isfinite(value).all())
                    self.assertTrue((value >= np.maximum(100.-ks*np.exp(-.03*T), 0)-1e-10).all())
                    self.assertTrue((value <= 100.).all())
                    self.assertTrue((np.diff(value) <= 1e-8).all())

    def test_delta_consistente_con_paridad_y_limite_bs(self):
        call = heston_delta(100., 105., .5, 0., .03, **self.p, q=.02)
        put = heston_delta(100., 105., .5, 0., .03, **self.p, option='put', q=.02)
        self.assertTrue(0 < call < 1)
        self.assertTrue(-1 < put < 0)
        self.assertAlmostEqual(call-put, np.exp(-.02*.5), places=10)
        p = dict(self.p, sigma=0.)
        delta = heston_deltas(100., [90., 100., 110.], .5, .03, p, q=.02)
        step = .001
        bs_fd = [(black_scholes_price(100+step, K, .5, 0, .03, .2, q=.02)-
                  black_scholes_price(100-step, K, .5, 0, .03, .2, q=.02))/(2*step)
                 for K in [90., 100., 110.]]
        np.testing.assert_allclose(delta, bs_fd, atol=4e-8)

    def test_calibracion_recupera_superficie_sintetica_con_q_y_pesos(self):
        ks = np.tile(np.linspace(80., 120., 9), 3)
        ts = np.repeat([.1, .5, 1.], 9)
        types = np.where(ks < 100., 'put', 'call')
        prices = heston_prices(100., ks, ts, .03, self.p, types, .015)
        data = list(zip(ks, ts, prices, types))
        fit = calibrate_heston(data, 100., 0., .03, q=.015, weights=np.linspace(1., 2., len(ks)))
        pred = heston_prices(100., ks, ts, .03, fit, types, .015)
        self.assertLess(float(np.sqrt(np.mean((pred-prices)**2))), 1e-5)
        for name in self.p:
            self.assertAlmostEqual(fit[name], self.p[name], delta=1e-3)

    def test_vencimiento_broadcast_y_api_original(self):
        np.testing.assert_allclose(heston_prices(100., [90., 110.], 0., .03, self.p,
                                               ['call', 'put']), [10., 10.])
        self.assertAlmostEqual(heston_price(100., 100., 1., .25, .03, **self.p),
                               float(heston_prices(100., 100., .75, .03, self.p)))
        bs = black_scholes_price(100., 100., 1., 0., .03, .25)
        self.assertAlmostEqual(iv_bs(100., 100., .03, 1., bs), .25, places=9)

    def test_rechaza_inputs_invalidos_y_heston_nandi_incorrecto(self):
        for kwargs in [dict(strikes=-1.), dict(tau=-.1), dict(S=float('nan')),
                       dict(option_types='CALL'), dict(params=dict(self.p, rho=1.)),
                       dict(integration_order=5)]:
            args = dict(S=100., strikes=100., tau=.5, r=.03, params=self.p)
            args.update(kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                heston_prices(**args)
        with self.assertRaisesRegex(ValueError, 'Heston-Nandi'):
            calibrate_heston([], 100., 0., .03, model='heston_nandi')
        with self.assertRaises(ValueError):
            calibrate_heston([(100., .5, 5., 'call')], 100., 0., .03)
        with self.assertRaisesRegex(ArithmeticError, 'Cola Fourier'):
            heston_prices(100., 100., .005, .03,
                          dict(a=.000005, b=.05, sigma=3., rho=.98, v0=.0001))

    def test_callback_permite_interrumpir_calibracion(self):
        def stop():
            raise RuntimeError('ciclo vencido')
        data = [(K, .5, float(p), 'call') for K, p in zip(np.arange(85, 116, 5),
                heston_prices(100., np.arange(85, 116, 5), .5, .03, self.p))]
        with self.assertRaisesRegex(RuntimeError, 'ciclo vencido'):
            calibrate_heston(data, 100., 0., .03, revisar=stop)


if __name__ == '__main__':
    unittest.main()
