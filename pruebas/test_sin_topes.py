"""Sin topes locales; cantidades finitas determinadas por book y fondos reales."""
from pathlib import Path
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
import json
import tempfile
import unittest
import sys
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'08_Paper_trading/_api'))
import paper_bot as bot
import cobertura
import ibt_mapf_parte2 as p2
import alpaca_parte2 as adaptador
import test_api_bot as fixtures_bot
import test_replica as fixtures_hedge


class SinTopesTests(unittest.TestCase):
    def test_entrada_actual_limita_cantidad_y_capital(self):
        self.assertEqual((p2.MAX_INVERSION_USD,p2.MAX_TRADES,p2.CONTRATOS_POR_TRADE),(1000,3,1))
        for k in ('riesgo_por_trade','riesgo_total_max','max_contratos','max_nocional_cobertura'):
            self.assertGreater(p2.CONFIG[k],0)
        with patch.object(adaptador,'ejecutar') as run:
            p2.cli(['--modo','paper','--no-enviar'])
        self.assertEqual(run.call_args.kwargs['presupuesto'],1000)
        self.assertEqual(run.call_args.kwargs['max_trades'],3)
        self.assertEqual(run.call_args.kwargs['contratos'],1)

    def test_plan_sin_tope_de_20_contratos_ni_porcentaje_de_capital(self):
        f=dict(contrato='X',tipo='call',strike=100,venc='2026-12-18',lado='COMPRAR',
               ask=2.,bid=1.9,arbol=3.,edge=.5,profundidad=35000)
        legado=dict(p2.aplicar_perfil(p2.CONFIG,'operativo'),capital_paper=1.,riesgo_por_trade=None,
                    riesgo_total_max=None,max_contratos=None,max_nocional_cobertura=None)
        plan=p2.parte1.plan_operativo(pd.DataFrame([f]),'X',legado)
        self.assertEqual(plan.contratos.iloc[0],35000)
        self.assertTrue(plan.operar.iloc[0])
        self.assertTrue(p2.parte1.aplicar_tope_cartera(plan,legado).operar.iloc[0])

    def test_diario_acepta_mas_de_100_intentos_y_20000_usd(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg=bot.Registro(Path(tmp)/'reg.db','cuenta')
            try:
                for n in range(105):
                    reg.reservar(dict(client_order_id=f'x{n}',symbol='X',position_intent='buy_to_open'),Decimal(50000),None,None)
                self.assertEqual(reg.consumo(bot.ahora().date().isoformat()),(Decimal(5250000),105))
            finally: reg.db.close()

    def test_cantidad_automatica_por_liquidez_y_poder_de_compra(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(bot,'BASE',Path(tmp)),patch.object(bot,'STOP',Path(tmp)/'STOP'):
            reg=bot.Registro(Path(tmp)/'reg.db','cuenta');api=fixtures_bot.FakeAPI()
            original=api.request
            def request(path,*a,**kw):
                res=original(path,*a,**kw)
                if 'quotes/latest' in path:
                    for q in res['quotes'].values():q.update(bs=1000,**{'as':1000})
                return res
            api.request=request
            now=bot.ahora();venc=(now+timedelta(days=9)).date().isoformat()
            fila=dict(lado='COMPRAR',viol_estatica=False,quote_timestamp=now.isoformat(),modelo_fecha=now.date().isoformat(),
                modelo_cotizacion_mas_antigua=now.isoformat(),source_feed='Alpaca indicative',
                contrato='COP'+(now+timedelta(days=9)).strftime('%y%m%d')+'C00145000',tipo='call',strike=145,venc=venc,arbol=.464,edge=.22)
            args=SimpleNamespace(max_ordenes=None,presupuesto=None,cantidad=None,feed='indicative',enviar=False)
            try:
                for n in range(105):
                    reg.reservar(dict(client_order_id=f'previo{n}',symbol='OTRO',position_intent='buy_to_open'),Decimal(50000),None,None)
                    reg.actualizar(f'previo{n}',dict(status='rejected',filled_qty='0'))
                r=bot.enviar_candidatas(api,reg,[fila],args)
                self.assertEqual(r[0]['estado'],'vista_previa')
                self.assertEqual(r[0]['orden']['qty'],'263')
                self.assertLessEqual(Decimal(r[0]['prima_maxima']),10000)
                self.assertFalse(api.posts)
            finally: reg.db.close()

    def test_hedge_sin_20000_ajusta_a_fondos_de_ambas_patas(self):
        api=fixtures_hedge.HedgeAPI()
        r=cobertura.validar_entrada(api,dict(ticker='COP',modelo_confiable=True,delta_ibt=.5),100,10000,
            dict(max_nocional_cobertura=None),ajustar_cantidad=True)
        self.assertEqual(r['cantidad'],19)
        self.assertGreater(r['nocional_incremental'],20000)
        self.assertLessEqual(r['nocional_incremental']+1900,100000)

    def test_otra_entrada_permitida_despues_de_hedge_conciliado(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg=bot.Registro(Path(tmp)/'reg.db','cuenta');api=fixtures_hedge.HedgeAPI()
            try:
                reg.reservar_salida(dict(client_order_id='opcion',symbol='OPT',position_intent='buy_to_open'))
                reg.actualizar('opcion',dict(status='filled',filled_qty='1'))
                cobertura.guardar_modelos(reg,[dict(contrato='OPT',ticker='COP',delta_ibt=.5,B_ibt=-40,
                    quote_timestamp=bot.ahora().isoformat())])
                orden=dict(symbol='COP',side='sell',qty='50',client_order_id='fer-hedge-previo')
                resp=dict(status='filled',filled_qty='50',id='h')
                api.orders['fer-hedge-previo']=resp
                reg.db.execute('INSERT INTO hedge_ordenes VALUES (?,?,?,?)',(reg.account,'fer-hedge-previo',json.dumps(orden),json.dumps(resp)));reg.db.commit()
                api.positions=[dict(symbol='OPT',qty='1'),dict(symbol='COP',qty='-50')]
                r=cobertura.validar_entrada(api,dict(ticker='COP',modelo_confiable=True,delta_ibt=.5),1,100,{},registro=reg)
                self.assertEqual(r['cantidad'],1)
            finally:reg.db.close()


if __name__=='__main__': unittest.main()
