import unittest
import sys
import tempfile
from pathlib import Path
from datetime import datetime,timezone
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'08_Paper_trading/_api'))
import ibt_mapf as m
import paper_bot as bot
import cobertura
from test_api_bot import FakeAPI

class ReplicaTests(unittest.TestCase):
    def tree(self,yield_rate=0):
        r=.05;dt=.5;g=np.exp((r-yield_rate)*dt)
        return dict(S=[np.array([100.]),np.array([80.,120.])],q=[np.array([(100*g-80)/40])],dt=dt,r=r,N=1,F_curva=lambda t:100*np.exp((r-yield_rate)*t))
    def test_call_reproduce_ambas_ramas(self):
        tree=self.tree();root=m.replicar_ibt(tree,100,.5).iloc[0]
        self.assertAlmostEqual(root.delta,.5)
        for stock,payoff in [(80,0),(120,20)]:
            self.assertAlmostEqual(root.delta*stock+root.B*np.exp(.05*.5),payoff)
        self.assertAlmostEqual(root.valor,m.valuar_ibt(tree,100,.5))
    def test_put_delta_negativa(self):
        root=m.replicar_ibt(self.tree(),100,.5,'put').iloc[0]
        self.assertAlmostEqual(root.delta,-.5)
        self.assertGreater(root.B,0)
    def test_carry_reinvertido(self):
        root=m.replicar_ibt(self.tree(.03),100,.5).iloc[0]
        self.assertAlmostEqual(root.delta,.5*np.exp(-.03*.5))
        for stock,payoff in [(80,0),(120,20)]:
            self.assertAlmostEqual(root.delta*np.exp(.03*.5)*stock+root.B*np.exp(.05*.5),payoff)
        self.assertAlmostEqual(root.delta*100+root.B,root.valor)
    def test_costos_deuda_short_caja(self):
        self.assertAlmostEqual(m.costo_carry(-1000,-10,100,365,.1,.03,.02),120)
        self.assertAlmostEqual(m.costo_carry(1000,0,100,365,.1,.03,.02),-30)
    def test_americana_ejercicio_no_replica_continuacion(self):
        root=m.replicar_ibt(self.tree(),150,.5,'put',True).iloc[0]
        self.assertTrue(root.ejercicio)
        self.assertEqual(root.valor,50)

class HedgeAPI(FakeAPI):
    def __init__(self):
        super().__init__();self.positions=[]
    def request(self,path,params=None,payload=None,data=False,method=None):
        if path=='/v2/positions':return self.positions
        if path=='/v2/account':return {'buying_power':'100000','shorting_enabled':True}
        if path=='/v2/account/configurations':return {'no_shorting':False}
        if path=='/v2/assets/COP':return {'tradable':True,'shortable':True,'easy_to_borrow':True}
        if path=='/v2/stocks/COP/quotes/latest':return {'quote':dict(t=datetime.now(timezone.utc).isoformat(),bp=99.99,ap=100.01)}
        return super().request(path,params,payload,data,method)

class CoberturaTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.reg=bot.Registro(Path(self.tmp.name)/'test.sqlite','test')
        self.api=HedgeAPI();self.cfg=dict(m.CONFIG,tipos_opcion_cobertura=['call','put'])
        self.order=dict(symbol='OPT',qty='2',side='buy',type='limit',limit_price='1',client_order_id='test',position_intent='buy_to_open')
        self.reg.reservar_salida(self.order)
        self.reg.actualizar('test',dict(status='partially_filled',filled_qty='1'))
        self.api.positions=[dict(symbol='OPT',qty='1')]
        cobertura.guardar_modelos(self.reg,[dict(contrato='OPT',ticker='COP',delta_ibt=.5,B_ibt=-40,quote_timestamp=datetime.now(timezone.utc).isoformat())])
    def tearDown(self):self.reg.db.close();self.tmp.cleanup()
    def test_preview_cubre_fill_no_pedido(self):
        results=cobertura.revisar(self.api,self.reg,self.cfg,False)
        self.assertEqual(results[0]['orden']['side'],'sell')
        self.assertEqual(results[0]['orden']['qty'],'50')
        self.assertFalse(self.api.posts)
    def test_envio_no_duplica_pendiente(self):
        cobertura.revisar(self.api,self.reg,self.cfg,True)
        cobertura.revisar(self.api,self.reg,self.cfg,True)
        self.assertEqual(len(self.api.posts),1)

    def test_paquete_de_opciones_no_se_confunde_con_orden_de_acciones(self):
        original=self.api.request
        def request(path,params=None,**kwargs):
            if path=='/v2/orders' and not kwargs.get('payload'):
                return [dict(id='pkg',status='new',symbol='COP',order_class='mleg',legs=[dict(symbol='COP261120C00145000')])]
            return original(path,params,**kwargs)
        self.api.request=request
        resultado=cobertura.revisar(self.api,self.reg,self.cfg,False)
        self.assertEqual(resultado[0]['orden']['symbol'],'COP')
        self.assertEqual(resultado[0]['orden']['side'],'sell')
    def test_acciones_ajenas_bloquean(self):
        self.api.positions.append(dict(symbol='COP',qty='10'))
        res=cobertura.revisar(self.api,self.reg,self.cfg,True)
        self.assertEqual(res[0]['estado'],'bloqueado_acciones_ajenas_o_asignacion')
        self.assertFalse(self.api.posts)
    def test_put_larga_compra_acciones(self):
        cobertura.guardar_modelos(self.reg,[dict(contrato='OPT',ticker='COP',delta_ibt=-.4,B_ibt=40,quote_timestamp=datetime.now(timezone.utc).isoformat())])
        res=cobertura.revisar(self.api,self.reg,self.cfg)
        self.assertEqual(res[0]['orden']['side'],'buy')
        self.assertEqual(res[0]['orden']['qty'],'40')



class OverlayTests(unittest.TestCase):
    def test_cobertura_y_costos_con_quotes(self):
        from test_validacion_temporal import ValidacionTests
        p=ValidacionTests().panel()
        p['underlying']='COP'
        p['underlying_bid']=[99.99,99.99,89.99]
        p['underlying_ask']=[100.01,100.01,90.01]
        p['dividendo_intervalo']=0.
        plan=dict(contrato='X',ticker='COP',operar=True,accion='COMPRAR',arbol=1.5,contratos=1,stop_loss=.7,cerrar_antes_de='2026-10-01',delta_ibt=.5)
        cfg=dict(m.CONFIG,capital_paper=10000,riesgo_total_max=.5,
                 tipos_opcion_cobertura=['call','put'])
        res,ev,eq=m.simular_validacion(p,{p.snapshot_timestamp.iloc[0]:[plan]},cfg,dict(m.VALIDACION,cubrir_delta=True))
        self.assertGreater(res['pnl_neto_marcado'],res['pnl_sin_cobertura'])
        self.assertGreater(res['costos_carry_y_acciones'],.25)
        self.assertIn('patrimonio_cubierto',eq)
    def test_no_inventa_quotes_acciones(self):
        from test_validacion_temporal import ValidacionTests
        p=ValidacionTests().panel()
        with self.assertRaisesRegex(ValueError,'underlying_bid'):
            m.simular_validacion(p,{},m.CONFIG,dict(m.VALIDACION,cubrir_delta=True))

if __name__=='__main__':unittest.main()
