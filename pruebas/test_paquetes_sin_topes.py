"""Paquetes sin stop monetario ni pisos fijos; broker simulado, sin red."""
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'08_Paper_trading/_api'),str(ROOT/'pruebas')]
import butterfly as b
import paper_bot as bot
from test_butterfly import Fake


class SinTopesTests(unittest.TestCase):
    def setUp(self):
        self.api=Fake()
        self.cfg=dict(paquetes_sin_minimo=True,cerrar_paquetes_por_perdida=False,
                      cerrar_por_perdida=True,politica_salida_unificada=True,
                      umbral_senal=.99,paquete_holgura_entrada_ticks=1,
                      liq_prof_exec=1,liq_spread_exec=.2,p_be_max=.8,tp_frac=.6)
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.reg=bot.Registro(Path(self.tmp.name)/'journal.sqlite','prueba')
        self.addCleanup(self.reg.db.close)

    def bs(self,ventaja='1.5',guardada=False):
        qs=[dict(bp='2',ap='2.02',bs=20,**{'as':20},t=self.api.now.isoformat()),
            dict(bp='1',ap='1.02',bs=20,**{'as':20},t=self.api.now.isoformat())]
        teorico=Decimal('-.98')+(Decimal('2.60')+Decimal(ventaja))/100
        p=dict(id='ejemplo',ticker='COP',venc=self.api.venc,tipo='call',
               strikes=['100','105'],symbols=self.api.symbols[:2],signos=[-1,1],
               piso_payoff='-5',modelo_precio='bs',clase_estrategia='venta_cubierta',
               modelo_timestamp=self.api.now.isoformat(),precios_bs=['2',str(2+teorico)],
               margenes_modelo=[0,0])
        if guardada:p['politica_salida_paquete']=dict(stop_usd='50',take_profit_usd='100')
        return p,qs

    def test_configuracion_actual_conserva_stop_y_pisos_al_aplicar_perfil(self):
        import ibt_mapf_parte2 as tp
        from perfiles_paper import aplicar,PERFILES
        for perfil in PERFILES:
            cfg=aplicar(deepcopy(tp.CONFIG),perfil)
            c=b.configuracion(cfg)
            self.assertGreater(c['stop'],0)
            self.assertGreater(c['edge_min'],0)
            self.assertGreater(c['take_profit'],0)
            self.assertTrue(cfg['cerrar_por_perdida'])

    def test_admite_liquidacion_inicial_mayor_que_50(self):
        p,qs=self.bs()
        p['limite']='-.98';qs[0]['ap']='4'
        result=b.validar_liquidacion_inicial(p,qs,b.configuracion(self.cfg))
        self.assertGreater(Decimal(result['perdida_liquidacion_inicial_usd']),50)
        self.assertEqual(Decimal(result['politica_salida_paquete']['stop_usd']),0)
        with self.assertRaisesRegex(ValueError,'consumen stop'):
            b.validar_liquidacion_inicial(p,qs,b.configuracion({}))

    def test_bs_admite_50_centavos_netos_sin_piso_relativo_o_pbe(self):
        p,qs=self.bs()
        result=b.construir_bs(p,qs,b.configuracion(self.cfg),self.api.now)
        self.assertIsNotNone(result)
        self.assertEqual(Decimal(result['ventaja_bs_usd']),Decimal('.50'))
        self.assertEqual(Decimal(result['politica_salida_paquete']['take_profit_usd']),Decimal('.30'))
        self.assertNotIn('pbe_neto_nominal',result)

    def test_politica_guardada_no_reintroduce_50_ni_objetivo_fijo(self):
        p,qs=self.bs(guardada=True)
        result=b.construir_bs(p,qs,b.configuracion(self.cfg),self.api.now)
        self.assertIsNotNone(result)
        self.assertEqual(Decimal(result['politica_salida_paquete']['stop_usd']),0)
        self.assertEqual(Decimal(result['politica_salida_paquete']['take_profit_usd']),Decimal('.30'))

    def test_bs_no_acepta_ventaja_cero_o_negativa_tras_redondeo(self):
        for edge in ('0','-1'):
            p,qs=self.bs(edge)
            self.assertIsNone(b.construir_bs(p,qs,b.configuracion(self.cfg),self.api.now))

    def test_vertical_payoff_admite_menos_de_2_dolares(self):
        qs=[dict(bp='1',ap='1.001',bs=20,**{'as':20},t=self.api.now.isoformat()),
            dict(bp='1.04',ap='1.041',bs=20,**{'as':20},t=self.api.now.isoformat())]
        cfg=dict(self.cfg,paquete_holgura_entrada_ticks=0)
        ps=b.construir_vertical('COP',self.api.venc,'call',[100,105],self.api.symbols[:2],qs,b.configuracion(cfg),self.api.now)
        self.assertEqual(len(ps),1)
        self.assertEqual(Decimal(ps[0]['piso_neto_usd']),Decimal('.40'))

    def test_vertical_payoff_no_acepta_neto_cero(self):
        qs=[dict(bp='1',ap='1.02',bs=20,**{'as':20},t=self.api.now.isoformat()),
            dict(bp='1.04',ap='1.05',bs=20,**{'as':20},t=self.api.now.isoformat())]
        cfg=dict(self.cfg,paquete_holgura_entrada_ticks=0,butterfly_comision_contrato=.5)
        ps=b.construir_vertical('COP',self.api.venc,'call',[100,105],self.api.symbols[:2],qs,b.configuracion(cfg),self.api.now)
        self.assertEqual(ps,[])

    def test_butterfly_admite_menos_de_2_dolares(self):
        qs=[dict(bp='1',ap='1.01',bs=20,**{'as':20},t=self.api.now.isoformat()),
            dict(bp='1.04',ap='1.05',bs=20,**{'as':20},t=self.api.now.isoformat()),
            dict(bp='1',ap='1.01',bs=20,**{'as':20},t=self.api.now.isoformat())]
        cfg=dict(self.cfg,paquete_holgura_entrada_ticks=0)
        ps=b.construir('COP',self.api.venc,[100,105,110],self.api.symbols,qs,b.configuracion(cfg),self.api.now)
        self.assertEqual(len(ps),1)
        self.assertEqual(Decimal(ps[0]['piso_neto_usd']),Decimal('.80'))

    def abrir_previo(self):
        ps=b.detectar(self.api.rows(),{},self.api.now)
        b.abrir(self.api,self.reg,ps,{},'indicative',1000,3,True)
        self.api.fill()

    def test_paquete_preexistente_no_cierra_por_perdida_de_50(self):
        self.abrir_previo()
        self.api.quotes[self.api.symbols[1]].update(bp=3,ap=3.02)
        out=b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertLess(Decimal(out[0]['pnl_liquidacion_usd']),-50)
        self.assertEqual(len(self.api.posts),1)
        self.assertFalse(out[0]['cierre_por_perdida_activo'])

    def test_payoff_cierra_con_beneficio_positivo_menor_que_2(self):
        self.abrir_previo()
        self.api.quotes[self.api.symbols[1]].update(bp=1.22,ap=1.24)
        out=b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertEqual(len(self.api.posts),2)
        self.assertEqual(out[0]['motivo_cierre'],'beneficio_neto')
        self.assertLess(Decimal(out[0]['pnl_liquidacion_usd']),2)

    def test_sigue_cerrando_por_vencimiento(self):
        self.abrir_previo()
        self.api.quotes[self.api.symbols[1]].update(bp=3,ap=3.02)
        with patch('plazos_opciones.debe_cerrar',return_value=True):
            out=b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertEqual(out[0]['motivo_cierre'],'cierre_temporal')
        self.assertEqual(len(self.api.posts),2)


if __name__=='__main__':unittest.main()
