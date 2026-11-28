"""Precio limite MLeg firmado: ejecucion al tick sin gastar el margen minimo."""
from decimal import Decimal
from pathlib import Path
import sys
import unittest

BASE=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(BASE),str(BASE/'08_Paper_trading/_api')]
import butterfly as b
from test_butterfly import Fake


class LimitePaquetesTests(unittest.TestCase):
    def setUp(self):
        self.api=Fake()
        self.cfg=dict(paquete_holgura_entrada_ticks=1,umbral_senal=0)

    def quotes(self,bids,asks):
        return [dict(bp=str(bid),ap=str(ask),bs=20,**{'as':20},t=self.api.now.isoformat())
                for bid,ask in zip(bids,asks)]

    def paquete_bs(self,qs,*,ventaja_bruta='100',margen='0',teorico=None):
        debito=sum((Decimal(str(q['ap']))*n if n>0 else Decimal(str(q['bp']))*n
                    for q,n in zip(qs,[1,-2,1])),Decimal(0))
        if teorico is None:teorico=debito+(Decimal(ventaja_bruta)+Decimal('5.20'))/100
        else:teorico=Decimal(teorico)
        p=dict(id='test',ticker='COP',venc=self.api.venc,tipo='call',
            symbols=self.api.symbols,strikes=['100','105','110'],signos=[1,-2,1],
            piso_payoff='0',ancho='5',sentido='larga',clase_estrategia='butterfly',modelo_precio='bs',
            precios_bs=[str(teorico+2),'1','0'],margenes_modelo=[margen,'0','0'],
            modelo_timestamp=self.api.now.isoformat())
        return p

    def construir_bs(self,p,qs,**cfg):
        return b.construir_bs(p,qs,b.configuracion(dict(self.cfg,**cfg)),self.api.now)

    def test_credito_payoff_cede_un_tick_y_recalcula_piso_neto(self):
        p=b.detectar(self.api.rows(),self.cfg,self.api.now)[0]
        self.assertEqual(Decimal(p['debito_ejecutable']),Decimal('-.54'))
        self.assertEqual(Decimal(p['limite']),Decimal('-.53'))
        self.assertEqual(Decimal(p['holgura_entrada_usd']),Decimal('1'))
        self.assertEqual(Decimal(p['piso_neto_usd']),Decimal('47.80'))

    def test_redondeo_de_credito_no_exige_un_precio_mejor_que_la_quote(self):
        qs=self.quotes([1,1.2875,1],[1.02,1.3075,1.02])
        ps=b.construir('COP',self.api.venc,[100,105,110],self.api.symbols,qs,
                       b.configuracion(self.cfg),self.api.now)
        self.assertEqual(Decimal(ps[0]['debito_ejecutable']),Decimal('-.5350'))
        self.assertEqual(Decimal(ps[0]['limite']),Decimal('-.52'))

    def test_credito_minimo_limita_holgura_a_cero_ticks(self):
        qs=self.quotes([1,1.10],[1.02,1.12])
        ps=b.construir_vertical('COP',self.api.venc,'call',[100,105],self.api.symbols[:2],
                               qs,b.configuracion(self.cfg),self.api.now)
        self.assertEqual(len(ps),1)
        self.assertEqual(Decimal(ps[0]['limite']),Decimal('-.08'))
        self.assertEqual(Decimal(ps[0]['piso_neto_usd']),Decimal('5.40'))

    def test_sin_tick_ejecutable_con_ventaja_minima_no_inventa_credito(self):
        qs=self.quotes([1,1.099],[1.02,1.119])
        ps=b.construir_vertical('COP',self.api.venc,'call',[100,105],self.api.symbols[:2],
                               qs,b.configuracion(self.cfg),self.api.now)
        # -0.079 ofrece USD5.30 netos; -0.07 deja4.40, y -0.08 pide mas credito.
        self.assertEqual(ps,[])

    def test_debito_bs_sube_un_tick_y_mide_edge_e_incertidumbre_al_limite(self):
        qs=self.quotes([1.98,1.40,1.98],[2,1.42,2])
        p=self.paquete_bs(qs,margen='.10')
        actual=self.construir_bs(p,qs)
        self.assertEqual(Decimal(actual['debito_ejecutable']),Decimal('1.20'))
        self.assertEqual(Decimal(actual['limite']),Decimal('1.21'))
        self.assertEqual(Decimal(actual['ventaja_bs_bruta_usd']),Decimal('99'))
        self.assertEqual(Decimal(actual['margen_modelo_usd']),Decimal('10'))
        self.assertEqual(Decimal(actual['ventaja_bs_usd']),Decimal('89'))

    def test_minimo_porcentual_bs_preserva_precio_si_un_tick_consumiria_umbral(self):
        qs=self.quotes([1.98,1.08,1.98],[2,1.10,2])
        actual=self.construir_bs(self.paquete_bs(qs,teorico='2'),qs,umbral_senal=.05)
        self.assertEqual(Decimal(actual['limite']),Decimal('1.84'))
        self.assertEqual(Decimal(actual['ventaja_bs_usd']),Decimal('10.80'))
        self.assertGreaterEqual(Decimal(actual['ventaja_bs_usd']),Decimal(actual['valor_bs'])*5)

    def test_tp_y_pbe_se_recalculan_con_edge_tras_holgura(self):
        qs=[self.api.quotes[s] for s in self.api.symbols]
        p=self.paquete_bs(qs)
        actual=self.construir_bs(p,qs,politica_salida_unificada=True,p_be_max=.70,
            paquete_tp_fraccion_edge=.6,paquete_take_profit_usd=5)
        self.assertEqual(Decimal(actual['ventaja_bs_usd']),Decimal('99'))
        self.assertEqual(Decimal(actual['objetivo_neto_usd_por_unidad']),Decimal('59.4'))
        self.assertAlmostEqual(float(actual['pbe_neto_nominal']),50/(50+59.4))

    def test_holgura_no_aprueba_si_el_pbe_final_excede_el_maximo(self):
        qs=[self.api.quotes[s] for s in self.api.symbols]
        p=self.paquete_bs(qs,ventaja_bruta='36')
        cfg=dict(politica_salida_unificada=True,p_be_max=.70,paquete_tp_fraccion_edge=.6,
                 paquete_take_profit_usd=5)
        self.assertIsNotNone(self.construir_bs(p,qs,**cfg,paquete_holgura_entrada_ticks=0))
        with self.assertRaisesRegex(ValueError,'pBE neto nominal'):
            self.construir_bs(p,qs,**cfg)

    def test_holgura_respeta_objetivo_previamente_guardado(self):
        qs=[self.api.quotes[s] for s in self.api.symbols]
        p=self.paquete_bs(qs,ventaja_bruta='20')
        p['politica_salida_paquete']={'take_profit_usd':'19.5'}
        actual=self.construir_bs(p,qs,politica_salida_unificada=True,p_be_max=.9)
        self.assertEqual(Decimal(actual['limite']),Decimal('-.54'))
        self.assertEqual(Decimal(actual['ventaja_bs_usd']),Decimal('20'))
        self.assertEqual(Decimal(actual['objetivo_neto_usd_por_unidad']),Decimal('19.5'))

    def test_guardia_stop_usa_precio_final_con_holgura(self):
        qs=self.quotes([10,8],[10.20,8.205])
        p=dict(id='test',ticker='COP',venc=self.api.venc,tipo='call',
            symbols=self.api.symbols[:2],strikes=['100','105'],signos=[-1,1],
            piso_payoff='-5',ancho='5',sentido='vertical_credito',clase_estrategia='venta_cubierta',
            modelo_precio='bs',precios_bs=['9','8'],margenes_modelo=['0','0'],
            modelo_timestamp=self.api.now.isoformat())
        self.assertIsNotNone(self.construir_bs(p,qs,paquete_holgura_entrada_ticks=0))
        with self.assertRaisesRegex(ValueError,'consumen stop'):
            self.construir_bs(p,qs)

    def test_vertical_credito_rechaza_limite_final_cero_o_debito(self):
        p=dict(id='test',ticker='COP',venc=self.api.venc,tipo='call',
            symbols=self.api.symbols[:2],strikes=['100','105'],signos=[-1,1],
            piso_payoff='-5',ancho='5',sentido='vertical_credito',clase_estrategia='venta_cubierta',
            modelo_precio='bs',precios_bs=['1','2'],margenes_modelo=['0','0'],
            modelo_timestamp=self.api.now.isoformat())
        for compra,limite_esperado in [('1.011','.01'),('1.01','.00')]:
            with self.subTest(limite_final=limite_esperado):
                qs=self.quotes(['1.02','1.001'],['1.04',compra])
                self.assertIsNone(self.construir_bs(p,qs))
        # La holgura no se recorta para convertir un debito en credito.
        qs=self.quotes(['1.02','1.001'],['1.04','1.011'])
        self.assertIsNone(self.construir_bs(p,qs,paquete_holgura_entrada_ticks=0))

    def test_vertical_con_credito_final_positivo_conserva_signo_negativo_del_limite(self):
        p=dict(id='test',ticker='COP',venc=self.api.venc,tipo='call',
            symbols=self.api.symbols[:2],strikes=['100','105'],signos=[-1,1],
            piso_payoff='-5',ancho='5',sentido='vertical_credito',clase_estrategia='venta_cubierta',
            modelo_precio='bs',precios_bs=['1','2'],margenes_modelo=['0','0'],
            modelo_timestamp=self.api.now.isoformat())
        qs=self.quotes(['1.02','.99'],['1.04','1.00'])
        actual=self.construir_bs(p,qs)
        self.assertIsNotNone(actual)
        self.assertEqual(Decimal(actual['debito_ejecutable']),Decimal('-.02'))
        self.assertEqual(Decimal(actual['limite']),Decimal('-.01'))
        self.assertEqual(Decimal(actual['holgura_entrada_usd']),Decimal('1'))


if __name__=='__main__':unittest.main()
