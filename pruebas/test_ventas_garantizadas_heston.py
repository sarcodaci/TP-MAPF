"""Ventas individuales Heston con garantias y freno reales; broker falso."""
import sys
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
sys.path.insert(0,str(BASE/'08_Paper_trading'/'_api'))
import freno_riesgo as freno
import ventas_garantizadas as ventas
import test_ventas_garantizadas as fixtures

PUT='ABC261120P00010000'
CALL='ABC261120C00010000'


class VentasHestonTests(unittest.TestCase):
    def setUp(self):
        fixtures.VentasTests.setUp(self)
        patch.object(freno,'PAUSA',Path(self.temp.name)/'PAUSAR_ENTRADAS').start()
        self.cfg.update(freno_riesgo_activo=True, permitir_entradas_indicative=True,
            riesgo_max_entrada_pct=.02, riesgo_total_max_pct=.20, riesgo_max_ticker_pct=.15,
            max_edad_modelo_segundos=60)
        original=self.api.request
        def request(path,*args,**kwargs):
            r=original(path,*args,**kwargs)
            return dict(r,equity='94049',last_equity='94474') if path=='/v2/account' else r
        self.api.request=request

    def signal(self,s=PUT):
        return dict(fixtures.VentasTests.signal(self,s),modelo_precio='heston',strike=10,
            parametros_heston=dict(a=.08,b=2.,sigma=.5,rho=-.65,v0=.04))

    def ejecutar(self,f=None):
        return ventas.enviar(self.api,self.reg,[self.signal() if f is None else f],self.args)[0]

    def test_put_heston_aprobado_por_garantias_y_freno_en_preview(self):
        r=self.ejecutar()
        self.assertEqual(r['estado'],'vista_previa')
        self.assertEqual(r['estrategia'],'put_con_efectivo')
        self.assertEqual(r['orden']['position_intent'],'sell_to_open')
        self.assertEqual(Decimal(r['perdida_maxima_usd']),Decimal('801.30'))
        self.assertEqual(Decimal(r['garantia_reservada_usd']),Decimal('1000'))
        self.assertIsNotNone(r['freno_riesgo'])
        self.assertFalse(self.api.posts)
        self.assertFalse(self.reg.filas())

    def test_put_heston_persiste_modelo_y_parametros_al_enviar(self):
        self.args.enviar=True
        r=self.ejecutar()
        self.assertEqual(r['estado'],'enviada')
        self.assertEqual(len(self.api.posts),1)
        cid=r['orden']['client_order_id']
        atribucion=self.reg.atribuciones()[cid]
        self.assertEqual(atribucion['modelo_precio'],'heston')
        self.assertEqual(atribucion['parametros_heston'],self.signal()['parametros_heston'])
        self.assertEqual(atribucion['quote_ejecucion'],self.api.quote)

    def test_modelo_no_confiable_o_no_evaluable_no_envia(self):
        self.args.enviar=True
        for cambio in ({'modelo_confiable':False},{'evaluable_entrada':False},
                       {'modelo_precio':'ibt'}):
            with self.subTest(cambio=cambio):
                r=self.ejecutar(dict(self.signal(),**cambio))
                self.assertEqual(r['estado'],'omitida')
                self.assertIn('fiable y evaluable',r['motivo'])
        self.assertFalse(self.api.posts)
        self.assertFalse(self.reg.filas())

    def test_cotizacion_modelo_y_superficie_antiguas_o_futuras_no_envian(self):
        self.args.enviar=True
        for campo in ('quote_timestamp','modelo_cotizacion_mas_antigua'):
            for segundos in (-61,1):
                with self.subTest(campo=campo,segundos=segundos):
                    f=dict(self.signal(),**{campo:(fixtures.NOW+timedelta(seconds=segundos)).isoformat()})
                    r=self.ejecutar(f)
                    self.assertEqual(r['estado'],'omitida')
                    self.assertIn('Modelo antiguo o futuro',r['motivo'])
        self.assertFalse(self.api.posts)
        self.assertFalse(self.reg.filas())

    def test_margen_modelo_y_numerico_siguen_consumiendo_ventaja(self):
        self.args.enviar=True
        for cambio in ({'margen_modelo_precio':.4},{'margen_numerico':.4},
                       {'margen_modelo_precio':float('nan')},{'margen_modelo_precio':-1}):
            with self.subTest(cambio=cambio):
                r=self.ejecutar(dict(self.signal(),**cambio))
                self.assertEqual(r['estado'],'omitida')
        self.assertFalse(self.api.posts)
        self.assertFalse(self.reg.filas())

    def test_recotizacion_sin_ventaja_o_sin_liquidez_no_envia(self):
        self.args.enviar=True
        for cambios in ({'bp':1.7,'ap':1.75},{'bs':1},{'ap':3.5},
                        {'t':(fixtures.NOW-timedelta(seconds=61)).isoformat()}):
            original=dict(self.api.quote)
            with self.subTest(cambios=cambios):
                self.api.quote.update(cambios)
                self.assertEqual(self.ejecutar()['estado'],'omitida')
            self.api.quote=original
        self.assertFalse(self.api.posts)
        self.assertFalse(self.reg.filas())

    def test_put_requiere_efectivo_integro_y_limite_perdida_terminal(self):
        self.args.enviar=True
        self.api.cash='999'
        self.assertEqual(self.ejecutar()['estado'],'omitida')
        self.api.cash='15000'
        self.cfg['riesgo_max_entrada_pct']=.001
        r=self.ejecutar()
        self.assertIn('pérdida máxima de entrada',r['motivo'])
        self.assertFalse(self.api.posts)
        self.assertFalse(self.reg.filas())

    def test_call_heston_sigue_bloqueada_por_perdida_no_acotada(self):
        self.args.enviar=True
        self.api.positions=[dict(symbol='ABC',side='long',qty='100',asset_class='us_equity',avg_entry_price='10')]
        r=self.ejecutar(self.signal(CALL))
        self.assertEqual(r['estado'],'omitida')
        self.assertIn('pérdida no acotada',r['motivo'])
        self.assertFalse(self.api.posts)
        self.assertFalse(self.reg.filas())


if __name__=='__main__':unittest.main()
