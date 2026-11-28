"""Fuentes Heston frescas al reloj explicito del ciclo, sin broker ni red."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sys
import unittest

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import operativa_heston as op
from heston import heston_prices
from plazos_opciones import cierre_vencimiento
from referencia_paquetes import ReferenciasPaquetesBS


class FrescuraHestonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # La fixture historica exige que el reloj real no intervenga en el replay.
        cls.now = datetime(2026, 11, 16, 16, tzinfo=timezone.utc)
        cls.venc = '2026-12-18'
        cls.params = dict(a=.08, b=2., sigma=.5, rho=-.65, v0=.04)
        cls.T = (cierre_vencimiento(cls.venc) - cls.now).total_seconds() / (365 * 86400)
        cls.rows = []
        ks = np.arange(80., 121., 2.)
        for tipo in ('call', 'put'):
            ps = heston_prices(100., ks, cls.T, .04, cls.params, tipo, q=.02)
            for k, precio in zip(ks, ps):
                cls.rows.append(dict(underlying='COP', expiration_date=cls.venc, option_type=tipo,
                    strike=float(k), contract_symbol=f'COP261218{tipo[0].upper()}{int(k*1000):08}',
                    bid=float(precio*.999), ask=float(precio*1.001), bid_size=30, ask_size=30,
                    daily_volume=20, quote_date='2026-11-16', underlying_close=100.,
                    quote_timestamp=cls.now.isoformat(), underlying_timestamp=cls.now.isoformat(),
                    source_feed='Alpaca indicative'))
        cls.cfg = dict(tickers=['COP'], modelo_precio='heston', max_edad_modelo_segundos=60,
            heston_min_puntos=6, heston_rmse_precio_max=10., umbral_senal=.01,
            liq_prof_exec=5, liq_exigir_vol=True, ganancia_min_entrada_usd=5.)

    def correr(self, rows, ahora=None):
        with TemporaryDirectory() as tmp, patch('ibt_mapf.tasa_libre_riesgo', return_value=(.04, 'test')), \
             patch.object(op, 'calibrate_heston', return_value=self.params):
            ss = op.calibrar(rows, self.cfg, tmp, self.now if ahora is None else ahora)
            calidad = pd.read_csv(Path(tmp)/'calidad_heston_COP.csv')
        return ss, calidad

    def test_descarta_fuentes_antiguas_futuras_y_subyacente_antiguo(self):
        rows = [dict(r) for r in self.rows]
        cambios = {86.: ('quote_timestamp', -61), 88.: ('quote_timestamp', 1),
                   90.: ('underlying_timestamp', -61)}
        for r in rows:
            if r['strike'] in cambios:
                columna, segundos = cambios[r['strike']]
                r[columna] = (self.now + timedelta(seconds=segundos)).isoformat()
        g = pd.DataFrame(rows);g['mid']=(g.bid+g.ask)/2
        with patch.object(op, 'calibrate_heston', return_value=self.params) as ajuste:
            m = op._ajustar(g, 100., .04, self.T, self.cfg, ahora=self.now)
        self.assertTrue(m['confiable'])
        self.assertEqual(m['cotizaciones_descartadas_frescura'], 6)
        self.assertFalse({86., 88., 90.} & {r[0] for r in ajuste.call_args.args[0]})
        self.assertEqual(pd.Timestamp(m['timestamp']), pd.Timestamp(self.now))

    def test_reloj_historico_conserva_filas_pero_no_valida_cotizacion_antigua(self):
        rows = [dict(r, quote_timestamp=(self.now-timedelta(seconds=61)).isoformat())
                if r['strike']==96. else dict(r) for r in self.rows]
        ss, calidad = self.correr(rows)
        self.assertEqual(len(ss), len(rows))
        viejas = [f for f in ss if f['strike']==96.]
        self.assertTrue(all(f['lado']=='MANTENER' and not f['modelo_confiable'] and
            not f['evaluable_entrada'] and not f['evaluable_paquete'] for f in viejas))
        self.assertTrue(all('frescura' in f['motivo_senal'] for f in viejas))
        # El precio/delta diagnostico de contratos antiguos sigue disponible.
        self.assertTrue(all(np.isfinite(f['delta_ibt']) for f in viejas))
        buenas=[f for f in ss if f['modelo_confiable']]
        self.assertTrue(buenas)
        self.assertTrue(all(0 <= (self.now-pd.Timestamp(f['modelo_cotizacion_mas_antigua'])).total_seconds() <= 60 for f in buenas))
        self.assertEqual(int(calidad.iloc[0].cotizaciones_descartadas_frescura), 2)

    def test_cotizacion_antigua_no_contamina_forward_ni_margen_validacion(self):
        rows = [dict(r, quote_timestamp=(self.now-timedelta(seconds=61)).isoformat())
                if r['strike']==96. else dict(r) for r in self.rows]
        base, _ = self.correr(rows)
        alteradas = [dict(r, bid=r['bid']*.2, ask=r['ask']*.2) if r['strike']==96. else dict(r) for r in rows]
        despues, _ = self.correr(alteradas)
        for a,b in zip(base, despues):
            if a['modelo_confiable']:
                self.assertEqual(a['F'], b['F'])
                self.assertEqual(a['arbol'], b['arbol'])
                self.assertEqual(a['margen_modelo_precio'], b['margen_modelo_precio'])

    def test_timestamp_incluye_observacion_retenida_usada_en_margen(self):
        rows=[dict(r, quote_timestamp=(self.now-timedelta(seconds=50 if
              r['strike']==96. and r['option_type']=='put' else 10)).isoformat(),
              underlying_timestamp=(self.now-timedelta(seconds=10)).isoformat()) for r in self.rows]
        ss,_=self.correr(rows)
        target=next(f for f in ss if f['strike']==100. and f['tipo']=='put')
        self.assertTrue(target['modelo_confiable'])
        # Strikes 96 y 100 estan en el mismo grupo retenido: su ajuste propio
        # usa solo quotes de 10s, pero el margen usa el residuo de 96 de 50s.
        self.assertEqual((self.now-pd.Timestamp(target['modelo_cotizacion_mas_antigua'])).total_seconds(), 50.)

    def test_sin_fuentes_frescas_no_calibra_ni_certifica(self):
        g = pd.DataFrame(self.rows);g['mid']=(g.bid+g.ask)/2
        with patch.object(op, 'calibrate_heston', side_effect=AssertionError('No calibrar')):
            m=op._ajustar(g, 100., .04, self.T, self.cfg, ahora=self.now+timedelta(seconds=61))
        self.assertFalse(m['confiable'])
        self.assertEqual(m['cotizaciones_frescas'], 0)

    def test_referencia_comun_pasa_el_mismo_reloj_y_rechaza_strikes_externos_viejos(self):
        symbols=[r['contract_symbol'] for r in self.rows if r['strike'] in (96.,100.,104.) and r['option_type']=='call']
        cfg=dict(self.cfg, csv_tasa='no-usar-red.csv')
        rows=[dict(r, quote_timestamp=(self.now-timedelta(seconds=61)).isoformat())
              if r['strike'] not in (96.,100.,104.) else dict(r) for r in self.rows]
        with patch('ibt_mapf.tasa_libre_riesgo', return_value=(.04,'test')), \
             patch.object(op, 'calibrate_heston', side_effect=AssertionError('No calibrar')):
            with self.assertRaisesRegex(ValueError, 'Referencia comun'):
                ReferenciasPaquetesBS(rows,cfg,self.now).valuar(symbols)

    def test_rechaza_reloj_sin_zona_y_limite_invalido(self):
        g=pd.DataFrame(self.rows)
        for cfg,now in [(self.cfg,self.now.replace(tzinfo=None)),
                        (dict(self.cfg,max_edad_modelo_segundos=float('nan')),self.now),
                        (dict(self.cfg,max_edad_modelo_segundos=-1),self.now)]:
            with self.assertRaises(ValueError):op._frescura_modelo(g,cfg,now)


if __name__=='__main__':unittest.main()
