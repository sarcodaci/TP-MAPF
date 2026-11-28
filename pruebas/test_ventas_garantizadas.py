"""Pruebas sin red: garantias, entradas, reconciliacion y cierres propios."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
sys.path.insert(0,str(BASE/'08_Paper_trading'/'_api'))
import paper_bot as bot
import ventas_garantizadas as ventas

NOW = datetime(2026,11,3,16,tzinfo=timezone.utc)
PUT = 'ABC261120P00100000'
CALL = 'ABC261120C00100000'


class Broker:
    def __init__(self):
        self.cash='15000'; self.positions=[]; self.orders=[]; self.posts=[]
        self.quote=dict(bp=2,ap=2.05,bs=10,**{'as':10},t=NOW.isoformat())
        self.fail=False; self.incomplete=False

    def request(self,path,params=None,payload=None,data=False,method=None):
        if payload is not None:
            self.posts.append(payload)
            if self.fail:raise TimeoutError('POST incierto')
            if self.incomplete:return {}
            resp=dict(payload,id='id-'+str(len(self.posts)),status='new',filled_qty='0')
            self.orders.append(resp)
            return resp
        if path=='/v2/account':
            return dict(status='ACTIVE',options_trading_level=3,cash=self.cash,options_buying_power=self.cash)
        if path=='/v2/positions':return self.positions
        if path=='/v2/orders':return self.orders
        if path=='/v2/clock':return dict(is_open=True)
        if path.startswith('/v2/options/contracts/'):
            s=path.rsplit('/',1)[-1]; m=ventas.OCC.fullmatch(s)
            return dict(symbol=s,tradable=True,status='active',size='100',
                        type='put' if m[3]=='P' else 'call',strike_price=str(Decimal(m[4])/1000),
                        expiration_date=datetime.strptime(m[2],'%y%m%d').date().isoformat(),ppind=True)
        if path=='/v1beta1/options/quotes/latest':return dict(quotes={s:self.quote for s in params['symbols'].split(',')})
        raise AssertionError(path)


class VentasTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.reg=bot.Registro(Path(self.temp.name)/'journal.sqlite','cuenta-prueba')
        self.addCleanup(self.reg.db.close)
        self.api=Broker()
        self.cfg=dict(ventas_garantizadas=True,umbral_senal=.005,liq_spread_exec=.15,
                      liq_prof_exec=2,min_open_interest=0,exigir_margen_numerico=True,
                      usar_ticks_contrato=True,max_edad_modelo_segundos=1200,
                      max_edad_quote_entrada=60,ganancia_min_entrada_usd=2,
                      todos_vencimientos=True,dias_min_venc=0,stop_pct_short=.5,
                      take_profit_short=.5,cerrar_por_perdida=True)
        self.args=SimpleNamespace(configuracion={'modelo':self.cfg},enviar=False,feed='indicative',
                                  cantidad=None,presupuesto=None,max_ordenes=None)
        self.addCleanup(patch.stopall)
        patch.object(bot,'ahora',return_value=NOW).start()
        patch.object(bot,'STOP',Path(self.temp.name)/'STOP').start()

    def signal(self,s=PUT):
        return dict(contrato=s,ticker='ABC',tipo='put' if s[9]=='P' else 'call',strike=100,
                    venc='2026-11-20',lado='VENDER',modelo_precio='bs',modelo_confiable=True,
                    evaluable_entrada=True,viol_estatica=False,source_feed='Alpaca indicative',
                    modelo_fecha='2026-11-03',quote_timestamp=NOW.isoformat(),
                    modelo_cotizacion_mas_antigua=NOW.isoformat(),arbol=1.6,
                    margen_modelo_precio=.1,margen_numerico=0,edge=.2)

    def run_sale(self,s=PUT):
        return ventas.enviar(self.api,self.reg,[self.signal(s)],self.args)[0]

    def filled(self,s=PUT,qty='1'):
        o=dict(symbol=s,qty=qty,side='sell',position_intent='sell_to_open',
               client_order_id='fer-garant-test',limit_price='2',type='limit',time_in_force='day')
        self.reg.reservar(o,Decimal(10000),None,None)
        self.reg.actualizar(o['client_order_id'],dict(id='entry',status='filled',filled_qty=qty,filled_avg_price='2'))
        self.api.positions=[dict(symbol=s,side='short',qty='-'+qty,avg_entry_price='2',asset_class='us_option')]

    def test_put_preview_has_no_posts(self):
        r=self.run_sale()
        self.assertEqual(r['estado'],'vista_previa')
        self.assertEqual(r['orden']['position_intent'],'sell_to_open')
        self.assertEqual(r['garantia_reservada_usd'],'10000')
        self.assertFalse(self.api.posts)

    def test_oportunidad_vlo_se_envia_sin_opcion_protectora_ni_plan_long(self):
        self.api.cash='55093.36'
        self.api.quote.update(bp=101.48,ap=102)
        f=self.signal()
        f.update(contrato='VLO261218P00500000',ticker='VLO',strike=500,
                 venc='2026-12-18',arbol=100,margen_modelo_precio=.2,edge=.0148,
                 riesgo_aprobado=False,cantidad_plan=0)
        self.args.enviar=True
        r=ventas.enviar(self.api,self.reg,[f],self.args)[0]
        self.assertEqual(r['estado'],'enviada')
        self.assertEqual(r['estrategia'],'put_con_efectivo')
        self.assertEqual(Decimal(r['garantia_reservada_usd']),Decimal(50000))
        self.assertEqual(len(self.api.posts),1)
        self.assertEqual(self.api.posts[0]['symbol'],f['contrato'])
        self.assertEqual(self.api.posts[0]['position_intent'],'sell_to_open')
        self.assertNotIn('legs',self.api.posts[0])

    def test_put_requires_full_cash_not_margin_buying_power(self):
        self.api.cash='9999'
        self.assertEqual(self.run_sale()['estado'],'omitida')

    def test_call_requires_owned_shares(self):
        self.assertEqual(self.run_sale(CALL)['estado'],'omitida')
        self.api.positions=[dict(symbol='ABC',side='long',qty='100',asset_class='us_equity')]
        self.assertEqual(self.run_sale(CALL)['estado'],'vista_previa')

    def test_existing_calls_and_stock_sales_reserve_shares(self):
        self.api.positions=[dict(symbol='ABC',side='long',qty='100',asset_class='us_equity'),
                            dict(symbol='ABC261120C00110000',side='short',qty='-1',asset_class='us_option')]
        self.assertEqual(self.run_sale(CALL)['estado'],'omitida')
        self.api.positions.pop()
        self.api.orders=[dict(symbol='ABC',qty='1',filled_qty='0',side='sell',status='new')]
        self.assertEqual(self.run_sale(CALL)['estado'],'omitida')

    def test_preview_reserves_cash_across_signals(self):
        f=self.signal('ABC261120P00110000');f['strike']=110
        results=ventas.enviar(self.api,self.reg,[self.signal(),f],self.args)
        self.assertEqual([r['estado'] for r in results],['vista_previa','omitida'])

    def test_budget_and_daily_limit_shared(self):
        self.args.presupuesto=Decimal('9999')
        self.assertEqual(self.run_sale()['estado'],'omitida')
        self.args.presupuesto=None; self.args.max_ordenes=0
        self.assertEqual(self.run_sale()['estado'],'omitida')

    def test_stale_quote_and_changed_edge_block_submission(self):
        self.api.quote['t']=(NOW-timedelta(seconds=61)).isoformat()
        self.assertEqual(self.run_sale()['estado'],'omitida')
        self.api.quote['t']=NOW.isoformat();self.api.quote['bp']=1.7;self.api.quote['ap']=1.75
        self.assertEqual(self.run_sale()['estado'],'omitida')

    def test_pending_package_blocks_unverifiable_collateral(self):
        self.api.orders=[dict(order_class='mleg',status='new',legs=[dict(symbol=CALL,status='new')])]
        self.assertEqual(self.run_sale()['estado'],'omitida')

    def test_post_uncertain_blocks_all_further_entries(self):
        self.args.enviar=True;self.api.fail=True
        self.run_sale();self.run_sale()
        self.assertEqual(len(self.api.posts),1)
        self.assertEqual(self.reg.filas()[0]['estado'],'pendiente_reconciliar')

    def test_accepted_sale_is_persisted_and_not_duplicated(self):
        self.args.enviar=True
        self.assertEqual(self.run_sale()['estado'],'enviada')
        self.api.orders=[]  # El broker puede tardar en reflejar el POST.
        self.assertEqual(self.run_sale()['estado'],'omitida')
        self.assertEqual(len(self.api.posts),1)
        self.assertEqual(self.reg.filas()[0]['estado'],'new')

    def test_manual_puts_and_pending_buys_consume_cash(self):
        self.api.positions=[dict(symbol='ABC261120P00060000',side='short',qty='-1',asset_class='us_option')]
        self.assertEqual(self.run_sale()['estado'],'omitida')
        self.api.positions=[]
        self.api.orders=[dict(symbol='XYZ',qty='100',filled_qty='0',side='buy',limit_price='60',status='new')]
        self.assertEqual(self.run_sale()['estado'],'omitida')

    def test_closed_short_does_not_create_a_long_position(self):
        self.filled();self.api.quote.update(bp=.8,ap=.9)
        ventas.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        close=self.api.posts[-1]
        self.reg.actualizar(close['client_order_id'],dict(id='close',status='filled',filled_qty='1'))
        self.assertEqual(ventas.propias(self.reg),{})
        self.assertEqual(ventas.supervisar(self.api,self.reg,self.cfg,'indicative',True),[])

    def test_partial_fill_does_not_overreserve_position_quantity(self):
        posiciones=[dict(symbol=PUT,side='short',qty='-1',asset_class='us_option')]
        ordenes=[dict(symbol=PUT,qty='2',filled_qty='1',side='sell',position_intent='sell_to_open')]
        cash,_=ventas.garantias(dict(cash='30000'),posiciones,ordenes)
        self.assertEqual(cash,Decimal(10000))

    def test_hedge_never_sells_shares_reserved_for_short_call(self):
        import cobertura
        self.filled(CALL)
        self.api.positions.append(dict(symbol='ABC',side='long',qty='100',asset_class='us_equity'))
        results=cobertura.revisar(self.api,self.reg,self.cfg,True)
        self.assertTrue(any(r['estado']=='acciones_reservadas_para_call' for r in results))
        self.assertFalse(self.api.posts)

    def test_expiry_closes_even_without_profit_or_stop(self):
        self.filled()
        with patch.object(ventas,'debe_cerrar',return_value=True):
            r=ventas.supervisar(self.api,self.reg,self.cfg,'indicative',False)[0]
        self.assertEqual(r['motivo'],'vencimiento')

    def test_tres_shorts_se_supervisan_con_una_cotizacion_y_sin_metadata(self):
        self.filled()
        for i,s in enumerate(('ABC261120P00110000','ABC261120P00120000')):
            o=dict(symbol=s,qty='1',side='sell',position_intent='sell_to_open',
                   client_order_id='fer-garant-extra'+str(i),limit_price='2')
            self.reg.reservar(o,Decimal(10000),None,None)
            self.reg.actualizar(o['client_order_id'],dict(id='extra'+str(i),status='filled',filled_qty='1',filled_avg_price='2'))
            self.api.positions.append(dict(symbol=s,side='short',qty='-1',avg_entry_price='2',asset_class='us_option'))
        original=self.api.request;requests=[]
        def request(path,*args,**kwargs):
            requests.append(path)
            return original(path,*args,**kwargs)
        self.api.request=request
        result=ventas.supervisar(self.api,self.reg,self.cfg,'indicative',False)
        self.assertEqual(len(result),3)
        self.assertTrue(all(r['estado']=='mantener_venta_garantizada' for r in result))
        self.assertEqual(requests.count('/v1beta1/options/quotes/latest'),1)
        self.assertFalse(any('/v2/options/contracts/' in p for p in requests))
        self.assertEqual(len(requests),4)

    def test_metadata_lenta_no_permite_cerrar_con_quote_vencida(self):
        self.filled();self.api.quote.update(bp=3,ap=3.1)
        with patch.object(bot,'ahora',side_effect=[NOW,NOW+timedelta(seconds=61)]):
            result=ventas.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertEqual(result[0]['estado'],'cierre_bloqueado')
        self.assertFalse(self.api.posts)

    def test_incomplete_response_keeps_reservation(self):
        self.args.enviar=True;self.api.incomplete=True
        self.run_sale()
        self.assertEqual(self.reg.filas()[0]['estado'],'pendiente_reconciliar')

    def test_stop_repurchase_excludes_manual_quantity(self):
        self.filled();self.api.positions[0]['qty']='-3'
        self.api.quote.update(bp=3.0,ap=3.1)
        r=ventas.supervisar(self.api,self.reg,self.cfg,'indicative',True)[0]
        self.assertEqual(r['orden']['position_intent'],'buy_to_close')
        self.assertEqual(r['orden']['qty'],'1')
        self.assertEqual(r['motivo'],'stop_short')
        self.assertEqual(self.reg.consumo('2026-11-03'),(Decimal(10000),1))

    def test_profit_close_and_preview(self):
        self.filled();self.api.quote.update(bp=.8,ap=.9)
        r=ventas.supervisar(self.api,self.reg,self.cfg,'indicative',False)[0]
        self.assertEqual(r['motivo'],'beneficio_short')
        self.assertFalse(self.api.posts)

    def test_manual_short_not_managed_and_assigned_not_reopened(self):
        self.api.positions=[dict(symbol=PUT,side='short',qty='-1',avg_entry_price='2')]
        self.assertEqual(ventas.supervisar(self.api,self.reg,self.cfg,'indicative',True),[])
        self.filled();self.api.positions=[]
        self.assertEqual(ventas.supervisar(self.api,self.reg,self.cfg,'indicative',True)[0]['estado'],
                         'revisar_asignacion_o_cierre_externo')
        self.assertEqual(self.run_sale()['estado'],'omitida')

    def test_stop_file_blocks_entry_and_close(self):
        bot.STOP.touch();self.args.enviar=True
        self.assertEqual(ventas.enviar(self.api,self.reg,[self.signal()],self.args),[])
        self.filled();self.api.quote.update(bp=3,ap=3.1)
        ventas.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertFalse(self.api.posts)


if __name__=='__main__':unittest.main()
