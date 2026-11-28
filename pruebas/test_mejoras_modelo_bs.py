"""Referencia smile cruzada: regresiones financieras, sin red ni broker."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import math
import sys
import unittest

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
import ibt_mapf_parte2 as p2
from operativa_bs import calibrar
from plazos_opciones import cierre_vencimiento
from simulaciones.modelos import precio_bs


class SmileCruzadaTests(unittest.TestCase):
    def setUp(self):
        self.ahora=datetime(2026,10,30,15,tzinfo=timezone.utc)
        self.venc='2026-12-18';self.r=.04;self.spot=100.
        self.T=(cierre_vencimiento(self.venc)-self.ahora).total_seconds()/(365*86400)
        self.F=100*math.exp((self.r-.02)*self.T)
        self.rows=[]
        for k in range(80,121):
            x=math.log(k/self.F);sigma=.30-.60*x+.50*x*x
            for tipo in ('call','put'):
                p=precio_bs(self.spot,self.F,k,self.r,sigma,self.T,tipo)
                self.rows.append(dict(underlying='COP',expiration_date=self.venc,option_type=tipo,strike=k,
                    contract_symbol=f'COP261218{tipo[0].upper()}{k*1000:08}',bid=p*.999,ask=p*1.001,
                    bid_size=30,ask_size=30,daily_volume=20,quote_date='2026-10-30',underlying_close=self.spot,
                    quote_timestamp=self.ahora.isoformat(),underlying_timestamp=self.ahora.isoformat(),
                    source_feed='Alpaca indicative'))
        self.cfg=dict(p2.CONFIG,tickers=['COP'])

    def correr(self,rows=None,**cfg):
        with TemporaryDirectory() as tmp,patch.object(p2.parte1,'tasa_libre_riesgo',return_value=(self.r,'test')):
            return calibrar(self.rows if rows is None else rows,dict(self.cfg,**cfg),Path(tmp),self.ahora)

    @staticmethod
    def fila(filas,k=95,tipo='put'):
        return next(f for f in filas if f['strike']==k and f['tipo']==tipo)

    def test_smile_suave_no_confunde_skew_con_alpha_atm(self):
        filas=self.correr()
        f=self.fila(filas)
        x=math.log(95/self.F);sigma=.30-.60*x+.50*x*x
        esperado=precio_bs(self.spot,self.F,95,self.r,sigma,self.T,'put')
        self.assertTrue(f['modelo_confiable'])
        self.assertAlmostEqual(f['arbol'],esperado,places=5)
        self.assertAlmostEqual(f['sigma_modelo'],sigma,places=6)
        self.assertGreater(abs(f['sigma_modelo']-f['sigma_atm_benchmark']),.02)
        self.assertGreater(abs(f['arbol']-f['precio_atm_benchmark']),.05)
        self.assertTrue(all(f['lado']=='MANTENER' for f in filas))
        self.assertEqual(f['convencion_delta'],'BS_sigma_por_strike_fija')

    def test_no_usa_quote_ni_par_del_strike_evaluado_para_su_referencia(self):
        previo=self.fila(self.correr())
        rows=[dict(r) for r in self.rows]
        for r in rows:
            if r['strike']==95:r['bid']*=.7;r['ask']*=.7
        posterior=self.fila(self.correr(rows))
        self.assertAlmostEqual(previo['arbol'],posterior['arbol'],places=12)
        self.assertAlmostEqual(previo['F'],posterior['F'],places=12)
        self.assertAlmostEqual(previo['sigma_modelo'],posterior['sigma_modelo'],places=12)
        self.assertGreater(posterior['edge_compra'],previo['edge_compra'])

    def test_margen_monetario_separa_incertidumbre_de_error_numerico(self):
        f=self.fila(self.correr())
        self.assertEqual(f['margen_numerico'],0.)
        self.assertGreaterEqual(f['margen_modelo_precio'],.01)
        self.assertEqual(f['margen_modelo_precio'],f['margen_incertidumbre_precio'])
        self.assertGreater(f['puntos_validacion_otros_strikes'],4)
        self.assertIn('no_OOS_temporal',self._calidad_fuente())
        json.dumps(self.correr(),allow_nan=False)

    def _calidad_fuente(self):
        import pandas as pd
        with TemporaryDirectory() as tmp,patch.object(p2.parte1,'tasa_libre_riesgo',return_value=(self.r,'test')):
            calibrar(self.rows,self.cfg,Path(tmp),self.ahora)
            return pd.read_csv(Path(tmp)/'calidad_bs_COP.csv').iloc[0].fuente_validacion

    def test_aumentar_incertidumbre_bloquea_senal_sin_cambiar_referencia(self):
        rows=[dict(r) for r in self.rows]
        for r in rows:
            if r['strike']==95:r['bid']*=.7;r['ask']*=.7
        f=self.fila(self.correr(rows,bs_margen_modelo_min=100.))
        self.assertEqual(f['lado'],'MANTENER')
        self.assertTrue(f['modelo_confiable'])
        self.assertIn('incertidumbre',f['motivo_senal'])
        self.assertEqual(f['margen_modelo_precio'],100.)

    def test_insuficientes_strikes_por_grupo_no_habilita_entrada(self):
        filas=self.correr([r for r in self.rows if 96<=r['strike']<=103])
        self.assertTrue(filas)
        self.assertTrue(all(not f['modelo_confiable'] for f in filas))
        self.assertTrue(all(f['lado']=='MANTENER' for f in filas))

    def test_sin_pares_observados_no_asume_dividendos_cero_para_operar(self):
        filas=self.correr([r for r in self.rows if r['option_type']=='call'])
        self.assertTrue(filas)
        self.assertTrue(all(not f['modelo_confiable'] for f in filas))

    def test_callback_permite_interrumpir_calculo_antes_de_publicar_modelo(self):
        def detener():raise TimeoutError('calculo interrumpido para supervisar')
        with TemporaryDirectory() as tmp,patch.object(p2.parte1,'tasa_libre_riesgo',return_value=(self.r,'test')):
            with self.assertRaisesRegex(TimeoutError,'supervisar'):
                calibrar(self.rows,self.cfg,Path(tmp),self.ahora,revisar=detener)
            self.assertFalse((Path(tmp)/'senales.csv').exists())

    def test_rechaza_parametros_de_margen_invalidos(self):
        for cambio in ({'bs_margen_modelo_min':-1},{'bs_margen_modelo_factor':float('nan')},
                       {'bs_min_puntos_validacion':1},{'bs_modelo_vol':'atm_silencioso'}):
            with self.assertRaises(ValueError):self.correr(**cambio)

    def test_spread_ancho_no_convierte_error_de_modelo_en_cero(self):
        import operativa_bs
        original=operativa_bs._evaluar
        rows=[]
        for r in self.rows:
            mid=(r['bid']+r['ask'])/2
            if mid>1:
                rows.append(dict(r,bid=mid-.1,ask=mid+.1))
        def sesgo(*args,**kwargs):
            e=original(*args,**kwargs)
            return dict(e,precio=e['precio']+.05)
        with patch.object(operativa_bs,'_evaluar',side_effect=sesgo):
            mid=self.fila(self.correr(rows,bs_base_error_modelo='mid',bs_margen_modelo_min=0))
            intervalo=self.fila(self.correr(rows,bs_base_error_modelo='intervalo',bs_margen_modelo_min=0))
        self.assertGreater(mid['margen_modelo_precio'],.04)
        self.assertLess(intervalo['margen_modelo_precio'],.0001)
        self.assertIn('RMSE_mid',mid['fuente_margen_modelo'])


if __name__=='__main__':unittest.main()
