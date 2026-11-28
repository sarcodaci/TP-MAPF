"""Cobertura selectiva: opciones individuales, sin llamadas al broker real."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'08_Paper_trading/_api'))
import ibt_mapf as m
import cobertura
import paper_bot as bot
import test_api_bot as fixtures_bot
import test_replica as fixtures_replica
from politica_cobertura import requiere_cobertura, tipo_opcion


class CoberturaSoloPutsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.reg=bot.Registro(Path(self.tmp.name)/'test.sqlite','test')
        self.api=fixtures_replica.HedgeAPI()
        self.cfg=dict(m.CONFIG)
        self.venc=(datetime.now(timezone.utc)+timedelta(days=30)).strftime('%y%m%d')
        self.call='COP'+self.venc+'C00145000'
        self.put='COP'+self.venc+'P00145000'

    def tearDown(self):
        self.reg.db.close()
        self.tmp.cleanup()

    def propia(self,symbol,qty=1):
        order=dict(symbol=symbol,qty=str(qty),side='buy',type='limit',limit_price='1',
                   client_order_id=symbol,position_intent='buy_to_open')
        self.reg.reservar_salida(order)
        self.reg.actualizar(symbol,dict(status='filled',filled_qty=str(qty)))
        self.api.positions.append(dict(symbol=symbol,qty=str(qty)))

    def modelo_put(self,delta=-.4):
        return dict(contrato=self.put,ticker='COP',tipo='put',delta_ibt=delta,B_ibt=40,
                    modelo_confiable=True,quote_timestamp=datetime.now(timezone.utc).isoformat())

    def hedge_anterior(self,qty=-50,real=None,incierto=False):
        cobertura.inicializar(self.reg)
        order=dict(symbol='COP',qty=str(abs(qty)),side='buy' if qty>0 else 'sell',
                   type='limit',limit_price='100',client_order_id='hedge-previo')
        resp=dict(order,id='previo',status='filled',filled_qty=str(abs(qty)))
        self.reg.db.execute('INSERT INTO hedge_ordenes VALUES (?,?,?,?)',
                            (self.reg.account,'hedge-previo',json.dumps(order),json.dumps({} if incierto else resp)))
        self.reg.db.commit()
        if not incierto:self.api.orders['hedge-previo']=resp
        self.api.positions.append(dict(symbol='COP',qty=str(qty if real is None else real)))

    def test_default_y_tipo_verificable(self):
        self.assertEqual(m.CONFIG['tipos_opcion_cobertura'],['put'])
        self.assertFalse(requiere_cobertura({'contrato':self.call},self.cfg))
        self.assertTrue(requiere_cobertura({'symbol':self.put},self.cfg))
        self.assertEqual(tipo_opcion({'tipo':'PUT','contrato':self.put}),'put')
        for fila in ({'contrato':'OPT','delta_ibt':-.4},{'tipo':'call','contrato':self.put}):
            with self.assertRaises(ValueError):requiere_cobertura(fila,self.cfg)

    def test_call_no_exige_delta_ni_consulta_acciones_en_preflight(self):
        api=Mock()
        api.request.side_effect=AssertionError('Una call no requiere preflight de acciones')
        res=cobertura.validar_entrada(api,{'tipo':'call','contrato':self.call},3,100,self.cfg)
        self.assertEqual(res,dict(cantidad=3,nocional_incremental=0.,aplica_cobertura=False))
        api.request.assert_not_called()

    def test_call_sin_modelo_no_bloquea_put_mismo_ticker(self):
        self.propia(self.call)
        self.propia(self.put,2)
        cobertura.guardar_modelos(self.reg,[self.modelo_put()])
        res=cobertura.revisar(self.api,self.reg,self.cfg,False)
        ignorada=next(r for r in res if r.get('contrato')==self.call)
        self.assertEqual(ignorada['estado'],'sin_cobertura_por_tipo')
        propuesta=next(r for r in res if r['estado']=='propuesta')
        self.assertEqual(propuesta['objetivo'],80)
        self.assertEqual(propuesta['orden']['side'],'buy')
        self.assertEqual(propuesta['orden']['qty'],'80')
        self.assertFalse(self.api.posts)

    def test_call_sola_no_abre_hedge(self):
        self.propia(self.call)
        res=cobertura.revisar(self.api,self.reg,self.cfg,True)
        self.assertFalse(any('orden' in r for r in res))
        self.assertFalse(self.api.posts)

    def test_cobertura_call_anterior_se_recompra_solo_si_es_propia(self):
        self.propia(self.call)
        self.hedge_anterior()
        res=cobertura.revisar(self.api,self.reg,self.cfg,False)
        propuesta=next(r for r in res if r['estado']=='propuesta')
        self.assertEqual(propuesta['objetivo'],0)
        self.assertEqual(propuesta['orden']['side'],'buy')
        self.assertEqual(propuesta['orden']['qty'],'50')
        self.assertFalse(self.api.posts)

    def test_acciones_ajenas_no_se_liquidan_al_quitar_hedge_call(self):
        self.propia(self.call)
        self.hedge_anterior(real=-49)
        res=cobertura.revisar(self.api,self.reg,self.cfg,True)
        self.assertIn('bloqueado_acciones_ajenas_o_asignacion',[r['estado'] for r in res])
        self.assertFalse(self.api.posts)

    def test_hedge_incierto_no_se_duplica_al_cambiar_politica(self):
        self.propia(self.call)
        self.hedge_anterior(incierto=True)
        res=cobertura.revisar(self.api,self.reg,self.cfg,True)
        self.assertIn('hedge_pendiente_reconciliar',[r['estado'] for r in res])
        self.assertFalse(self.api.posts)

    def test_put_no_exige_short_y_no_bloquea_por_call_existente_o_pendiente(self):
        self.api.positions=[dict(symbol=self.call,qty='1')]
        original=self.api.request
        def request(path,params=None,**kwargs):
            if path=='/v2/orders' and not kwargs.get('payload'):
                return [dict(symbol=self.call,side='buy',qty='1',filled_qty='0',status='new',id='call-pendiente')]
            if path=='/v2/account':return {'buying_power':'100000','shorting_enabled':False}
            return original(path,params,**kwargs)
        self.api.request=request
        res=cobertura.validar_entrada(self.api,self.modelo_put(),1,100,self.cfg)
        self.assertTrue(res['aplica_cobertura'])
        self.assertAlmostEqual(res['nocional_incremental'],40*100.01)

    def test_put_delta_positiva_se_bloquea_en_entrada_y_monitor(self):
        with self.assertRaisesRegex(ValueError,'delta de put positiva'):
            cobertura.validar_entrada(self.api,self.modelo_put(.4),1,100,self.cfg)
        self.propia(self.put)
        cobertura.guardar_modelos(self.reg,[self.modelo_put(.4)])
        res=cobertura.revisar(self.api,self.reg,self.cfg,True)
        self.assertTrue(any(r['estado']=='bloqueado' and 'put positiva' in r['motivo'] for r in res))
        self.assertFalse(self.api.posts)

    def test_plan_no_muestra_acciones_ni_caja_para_call(self):
        base=dict(strike=145,venc='2026-12-18',bid=1,ask=1.1,edge=.1,delta_ibt=.5,B_ibt=-40)
        call=m._fila_base(dict(base,tipo='call',contrato=self.call),'COP',True,1.1,.5,1.4,1.5,1,.5,2,100,self.cfg)
        put=m._fila_base(dict(base,tipo='put',contrato=self.put,delta_ibt=-.4,B_ibt=40),'COP',True,1.1,.5,1.4,1.5,1,.5,2,100,self.cfg)
        self.assertFalse(call['cobertura_acciones_habilitada'])
        self.assertEqual(call['acciones_cobertura'],0)
        self.assertEqual(call['caja_replica_objetivo'],0)
        self.assertTrue(put['cobertura_acciones_habilitada'])
        self.assertEqual(put['acciones_cobertura'],80)


class EntradasMixtasTests(unittest.TestCase):
    def test_call_y_put_mismo_ciclo_reservan_acciones_solo_para_put(self):
        # Probar ambos órdenes evita un bloqueo oculto según el ranking de edge.
        for primero in ('call','put'):
            with self.subTest(primero=primero), tempfile.TemporaryDirectory() as tmp:
                reg=bot.Registro(Path(tmp)/'test.sqlite','test')
                try:
                    api=fixtures_bot.FakeAPI()
                    n=bot.ahora();venc=n+timedelta(days=9)
                    base=dict(lado='COMPRAR',viol_estatica=False,quote_timestamp=n.isoformat(),
                              modelo_fecha=n.date().isoformat(),modelo_cotizacion_mas_antigua=n.isoformat(),
                              source_feed='Alpaca indicative',strike=145,venc=venc.date().isoformat(),
                              arbol=.464,edge=.22,ticker='COP',riesgo_aprobado=True,cantidad_plan=1)
                    filas=[dict(base,tipo=t,contrato='COP'+venc.strftime('%y%m%d')+letra+'00145000',edge=.23 if t==primero else .22)
                           for t,letra in [('call','C'),('put','P')]]
                    original=api.request
                    def request(path,params=None,**kwargs):
                        r=original(path,params,**kwargs)
                        if path.startswith('/v2/options/contracts/'):
                            r['type']='put' if path.split('/')[-1][-9]=='P' else 'call'
                        return r
                    api.request=request
                    args=SimpleNamespace(max_ordenes=None,presupuesto=Decimal(100),cantidad=1,feed='indicative',enviar=False,
                         configuracion={'modelo':dict(stop_pct_long=.5,enviar_cobertura=True,tipos_opcion_cobertura=['put']),'paper':{}})
                    with patch.object(bot,'BASE',Path(tmp)),patch.object(bot,'liquidez',return_value=True),\
                         patch.object(cobertura,'validar_entrada',return_value=dict(cantidad=1,nocional_incremental=4000)) as preflight:
                        res=bot.enviar_candidatas(api,reg,filas,args)
                    self.assertEqual([r['estado'] for r in res],['vista_previa','vista_previa'])
                    self.assertEqual(preflight.call_count,1)
                    self.assertEqual(preflight.call_args.args[1]['tipo'],'put')
                    por_tipo={tipo_opcion({'contrato':r['contrato']}):r for r in res}
                    self.assertFalse(por_tipo['call']['cobertura_acciones_habilitada'])
                    self.assertEqual(float(por_tipo['call']['reserva_cobertura_usd']),0)
                    self.assertTrue(por_tipo['put']['cobertura_acciones_habilitada'])
                    self.assertEqual(float(por_tipo['put']['reserva_cobertura_usd']),4000)
                    self.assertFalse(api.posts)
                finally:reg.db.close()


if __name__=='__main__':unittest.main()
