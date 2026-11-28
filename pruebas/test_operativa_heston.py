"""Adaptador Heston: precios, independencia y controles sin broker ni red."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import math
import sys
import unittest

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import ibt_mapf_parte2 as p2
import operativa_heston as operativo
from heston import heston_prices, heston_deltas
from plazos_opciones import cierre_vencimiento
from supervision_ciclo import ErrorSupervision


class HestonOperativoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ahora = datetime(2026, 11, 16, 16, tzinfo=timezone.utc)
        cls.venc = '2026-12-18'
        cls.r, cls.q, cls.spot = .04, .02, 100.
        cls.T = (cierre_vencimiento(cls.venc) - cls.ahora).total_seconds() / (365 * 86400)
        cls.params = dict(a=.08, b=2., sigma=.5, rho=-.65, v0=.04)
        cls.rows = []
        ks = np.arange(80., 121., 2.)
        for tipo in ('call', 'put'):
            precios = heston_prices(cls.spot, ks, cls.T, cls.r, cls.params, tipo, q=cls.q)
            for k, precio in zip(ks, precios):
                cls.rows.append(dict(underlying='COP', expiration_date=cls.venc, option_type=tipo, strike=float(k),
                                     contract_symbol=f'COP261218{tipo[0].upper()}{int(k * 1000):08}',
                                     bid=float(precio * .999), ask=float(precio * 1.001), bid_size=30, ask_size=30,
                                     daily_volume=20, quote_date='2026-11-16', underlying_close=cls.spot,
                                     quote_timestamp=cls.ahora.isoformat(), underlying_timestamp=cls.ahora.isoformat(),
                                     source_feed='Alpaca indicative'))
        cls.cfg = dict(p2.CONFIG, tickers=['COP'], heston_max_nfev=80, heston_rmse_precio_max=.05)
        with TemporaryDirectory() as tmp, patch.object(p2.parte1, 'tasa_libre_riesgo', return_value=(cls.r, 'test')):
            cls.base = operativo.calibrar(cls.rows, cls.cfg, Path(tmp), cls.ahora)
            cls.calidad = pd.read_csv(Path(tmp) / 'calidad_heston_COP.csv')

    def correr(self, rows=None, **cfg):
        with TemporaryDirectory() as tmp, patch.object(p2.parte1, 'tasa_libre_riesgo', return_value=(self.r, 'test')):
            return operativo.calibrar(self.rows if rows is None else rows, dict(self.cfg, **cfg), Path(tmp), self.ahora)

    @staticmethod
    def fila(rows, k=96., tipo='put'):
        return next(f for f in rows if f['strike'] == k and f['tipo'] == tipo)

    def test_pricing_y_delta_usan_heston_identificado_en_registro(self):
        f = self.fila(self.base)
        esperado = float(heston_prices(self.spot, 96., self.T, self.r, self.params, 'put', q=self.q))
        delta = float(heston_deltas(self.spot, 96., self.T, self.r, self.params, 'put', q=self.q))
        self.assertTrue(f['modelo_confiable'])
        self.assertAlmostEqual(f['arbol'], esperado, delta=.002)
        self.assertAlmostEqual(f['delta_ibt'], delta, delta=.003)
        self.assertAlmostEqual(f['heston_carry_q'], self.q, places=10)
        self.assertEqual(f['modelo_precio'], 'heston')
        self.assertEqual(set(f['parametros_heston']), {'a', 'b', 'sigma', 'rho', 'v0'})
        self.assertEqual(set(f['modelos_por_precio']), {'heston'})
        self.assertEqual(f['convencion_delta'], 'Heston_parametros_Q_y_carry_fijos')
        self.assertAlmostEqual(f['B_ibt'], f['arbol'] - f['delta_ibt'] * self.spot)
        self.assertTrue(all(f['lado'] == 'MANTENER' for f in self.base))
        json.dumps(self.base, allow_nan=False)

    def test_calidad_conserva_validacion_contemporanea_y_margen_monetario(self):
        f = self.fila(self.base)
        self.assertGreaterEqual(f['margen_modelo_precio'], .01)
        self.assertGreaterEqual(f['margen_numerico'], 0.)
        self.assertGreater(f['puntos_validacion_otros_strikes'], 4)
        self.assertIn('no_OOS_temporal', self.calidad.iloc[0].fuente_validacion)
        self.assertEqual(self.calidad.iloc[0].grupos_confiables, 2)

    def test_own_strike_y_par_no_entran_al_precio_forward_ni_parametros(self):
        anterior = self.fila(self.base)
        rows = [dict(r) for r in self.rows]
        for r in rows:
            if r['strike'] == 96.:
                r['bid'] *= .7
                r['ask'] *= .7
        posterior = self.fila(self.correr(rows))
        self.assertAlmostEqual(anterior['arbol'], posterior['arbol'], places=12)
        self.assertAlmostEqual(anterior['F'], posterior['F'], places=12)
        self.assertEqual(anterior['parametros_heston'], posterior['parametros_heston'])
        self.assertGreater(posterior['edge_compra'], anterior['edge_compra'])

    def test_no_abre_si_faltan_strikes_o_pares_para_forward(self):
        for rows in ([r for r in self.rows if 94. <= r['strike'] <= 104.],
                     [r for r in self.rows if r['option_type'] == 'call']):
            with patch.object(operativo, 'calibrate_heston', side_effect=AssertionError('No debe calibrar')):
                filas = self.correr(rows)
            self.assertTrue(filas)
            self.assertTrue(all(not f['modelo_confiable'] and f['lado'] == 'MANTENER' for f in filas))

    def test_liquidez_y_margen_preservan_precios_del_modelo(self):
        rows = [dict(r, daily_volume=0, bid_size=1, ask_size=1) if r['strike'] == 96. else dict(r) for r in self.rows]
        # La fila 96 se evalua con el grupo opuesto; la falta de liquidez de su
        # propio strike no cambia esa calibracion, pero si impide su operacion.
        posterior = self.fila(self.correr(rows, heston_margen_modelo_min=100.))
        self.assertAlmostEqual(posterior['arbol'], self.fila(self.base)['arbol'], places=12)
        self.assertEqual(posterior['lado'], 'MANTENER')
        self.assertFalse(posterior['evaluable_entrada'])
        self.assertFalse(posterior['evaluable_paquete'])
        self.assertEqual(posterior['margen_modelo_precio'], 100.)

    def test_callback_interrumpe_antes_de_publicar(self):
        def detener():
            raise TimeoutError('interrumpido para supervisar')
        with TemporaryDirectory() as tmp, patch.object(p2.parte1, 'tasa_libre_riesgo', return_value=(self.r, 'test')):
            with self.assertRaisesRegex(TimeoutError, 'supervisar'):
                operativo.calibrar(self.rows, self.cfg, Path(tmp), self.ahora, revisar=detener)
            self.assertFalse((Path(tmp) / 'senales.csv').exists())

    def test_fallo_supervision_durante_optimizacion_se_propaga(self):
        def fallo(*args, **kwargs):
            raise ErrorSupervision('fallo real de seguimiento de posiciones')
        with patch.object(operativo, 'calibrate_heston', side_effect=fallo):
            with self.assertRaisesRegex(ErrorSupervision, 'seguimiento'):
                self.correr()

    def test_strikes_fuera_del_soporte_no_contaminan_las_integrales_centrales(self):
        F = self.spot * math.exp((self.r - self.q) * self.T)
        m = dict(confiable=True, F=F, q=self.q, params=self.params,
                 x_min=math.log(90. / F), x_max=math.log(110. / F))
        filas = [dict(strike=k, option_type='call') for k in [1., 100., 10000.]]
        evaluar = operativo.heston_prices
        consultados = []
        def precio(*args, **kwargs):
            consultados.extend(np.ravel(args[1]).tolist())
            return evaluar(*args, **kwargs)
        with patch.object(operativo, 'heston_prices', side_effect=precio):
            es = operativo._evaluar_grupo(filas, m, self.spot, self.r, self.T, self.cfg)
        self.assertEqual(set(consultados), {100.})
        self.assertEqual([e['soporte'] for e in es], [False, True, False])

    def test_rechaza_configuracion_invalida(self):
        for cambio in ({'heston_margen_modelo_min': -1}, {'heston_margen_modelo_factor': float('nan')},
                       {'heston_min_puntos_validacion': 1}, {'heston_base_error_modelo': 'otro'},
                       {'heston_rmse_precio_max': -1}, {'heston_error_numerico_max': float('nan')},
                       {'heston_max_nfev': 0}):
            with self.assertRaises(ValueError):
                self.correr(**cambio)


if __name__ == '__main__':
    unittest.main()
