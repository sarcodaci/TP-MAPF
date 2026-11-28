import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'08_Paper_trading/_api'))
import tempfile
import unittest
from unittest.mock import patch
from datetime import timedelta
from decimal import Decimal
import paper_bot as bot
from riesgo import supervisar
from test_api_bot import FakeAPI

def defaults():
    return {'modelo':{'stop_pct_long':.5,'dias_min_venc':3}}

class StopTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.path=Path(self.tmp.name)
        self.patch=patch.object(bot,'BASE',self.path); self.patch.start()
        self.reg=bot.Registro(self.path/'ordenes.db','cuenta')
        self.api=FakeAPI(); self.cfg=defaults()['modelo']; self.symbol='COP260930C00145000'
        entry={'symbol':self.symbol,'qty':'2','side':'buy','type':'limit','limit_price':'1',
               'position_intent':'buy_to_open','client_order_id':'entry'}
        self.reg.reservar(entry,Decimal(200),Decimal(1000),10)
        self.reg.actualizar('entry',{'id':'entry','status':'filled','filled_qty':'2','filled_avg_price':'1'})
        self.quote={'t':bot.ahora().isoformat(),'bp':.45,'ap':.50,'bs':10,'as':10}
        self.positions=[{'symbol':self.symbol,'side':'long','qty':'2'}]
        old=self.api.request
        def request(path,params=None,**kwargs):
            if path=='/v2/positions':return self.positions
            if path=='/v2/orders':
                if not kwargs.get('payload'):
                    return [o for o in self.api.orders.values() if o['status'] not in bot.TERMINALES]
            if 'quotes/latest' in path:return {'quotes':{self.symbol:self.quote}}
            return old(path,params,**kwargs)
        self.api.request=request

    def tearDown(self):
        self.reg.db.close();self.patch.stop();self.tmp.cleanup()

    def run_stop(self,enviar=True):
        return supervisar(self.api,self.reg,self.cfg,'opra',bot.ahora(),enviar)

    def test_preview_no_envia_y_stop_usa_bid(self):
        result=self.run_stop(False)
        self.assertEqual(result[0]['estado'],'stop_loss')
        self.assertFalse(self.api.posts)
        self.assertEqual(result[0]['orden']['position_intent'],'sell_to_close')
        self.quote['bp']=.6
        self.quote['ap']=.65
        self.assertEqual(self.run_stop(False)[0]['estado'],'vigilando')

    def test_orden_de_otro_contrato_no_bloquea_stop(self):
        original=self.api.request
        def request(path,params=None,**kwargs):
            if path=='/v2/orders' and not kwargs.get('payload'):
                return [dict(id='otro',status='new',symbol='VLO261120C00440000')]
            return original(path,params,**kwargs)
        self.api.request=request
        resultado=self.run_stop(False)
        self.assertEqual(resultado[0]['estado'],'stop_loss')
        self.assertFalse(self.api.posts)

    def test_stop_del_modelo_persistido_se_recupera(self):
        self.reg.proteger('entry',Decimal('.80'),'2026-10-12')
        self.reg.db.close()
        self.reg=bot.Registro(self.path/'ordenes.db','cuenta')
        self.quote.update(bp=.70,ap=.75)
        result=self.run_stop(False)
        self.assertEqual(result[0]['estado'],'stop_loss')
        self.assertEqual(Decimal(result[0]['stop_loss']),Decimal('.80'))
        self.assertFalse(self.api.posts)

    def test_sin_cierre_por_perdida_ignora_stop_porcentual_y_persistido(self):
        self.cfg['cerrar_por_perdida']=False
        self.reg.proteger('entry',Decimal('.80'),None)
        with patch('plazos_opciones.debe_cerrar',return_value=False):
            result=self.run_stop()
        self.assertEqual(result[0]['estado'],'vigilando')
        self.assertIsNone(result[0]['stop_loss'])
        self.assertFalse(result[0]['cierre_por_perdida_activo'])
        self.assertNotIn('orden',result[0])
        self.assertFalse(self.api.posts)

    def test_sin_stop_conserva_cierre_por_vencimiento_incluso_en_perdida(self):
        self.cfg['cerrar_por_perdida']=False
        with patch('plazos_opciones.debe_cerrar',return_value=True):
            result=self.run_stop()
        self.assertTrue(result[0]['enviado'])
        self.assertEqual(len(self.api.posts),1)
        self.assertEqual(self.api.posts[0]['position_intent'],'sell_to_close')

    def test_salida_no_consume_cupo_ni_duplica_y_parcial(self):
        self.run_stop()
        self.run_stop()
        self.assertEqual(len(self.api.posts),1)
        self.assertEqual(self.reg.consumo(bot.ahora().date().isoformat()),(Decimal(200),1))
        order=next(iter(self.api.orders.values()))
        order.update(status='canceled',filled_qty='1',filled_avg_price='.45')
        bot.seguimiento(self.api,self.reg)
        self.positions[0]['qty']='1'
        self.run_stop()
        self.assertEqual(self.api.posts[-1]['qty'],'1')
        self.assertNotEqual(self.api.posts[0]['client_order_id'],self.api.posts[1]['client_order_id'])

    def test_timeout_persiste_y_bloquea_reenvio(self):
        self.api.uncertain=True
        with self.assertRaises(TimeoutError):self.run_stop()
        self.assertEqual(self.run_stop()[0]['estado'],'bloqueado')
        self.assertEqual(len(self.api.posts),1)
        bot.seguimiento(self.api,self.reg)
        self.run_stop()
        self.assertEqual(len(self.api.posts),1)

    def test_quote_antigua_y_posicion_ajena(self):
        self.quote['t']=(bot.ahora()-timedelta(minutes=5)).isoformat()
        self.assertEqual(self.run_stop()[0]['estado'],'stop_no_evaluable')
        self.assertFalse(self.api.posts)
        self.positions=[{'symbol':'OTRO','side':'long','qty':'1'}]
        self.assertEqual(self.run_stop(),[])

    def test_salida_total_no_reabre_short(self):
        self.run_stop()
        order=next(iter(self.api.orders.values()))
        order.update(status='filled',filled_qty='2',filled_avg_price='.45')
        bot.seguimiento(self.api,self.reg)
        # Aun si la API devuelve temporalmente la posicion anterior.
        self.run_stop()
        self.assertEqual(len(self.api.posts),1)

if __name__=='__main__':unittest.main()
