import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'08_Paper_trading/_api'))
import json
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

import paper_bot as bot
from comprar_alpaca import Alpaca, preparar

class FakeAPI:
    def __init__(self, uncertain=False):
        self.posts = []
        self.deletes = []
        self.orders = {}
        self.uncertain = uncertain

    def request(self, path, params=None, payload=None, data=False, method=None):
        if method == 'DELETE':
            self.deletes.append(path)
            for order in self.orders.values():
                if path.endswith(order['id']):
                    order['status'] = 'canceled'
            return {}
        if payload:
            self.posts.append(payload)
            self.orders[payload['client_order_id']] = dict(payload, id='fake-order', status='new', filled_qty='0')
            if self.uncertain:
                raise TimeoutError('Respuesta perdida luego de aceptar')
            return self.orders[payload['client_order_id']]
        if path == '/v2/account':
            return dict(status='ACTIVE', options_trading_level=3, options_buying_power='10000')
        if path == '/v2/positions':
            return []
        if path == '/v2/orders':
            return []
        if path == '/v2/clock':
            return {'is_open': True}
        if path == '/v2/orders:by_client_order_id':
            if params['client_order_id'] not in self.orders:
                raise HTTPError('', 404, 'not found', {}, None)
            return self.orders[params['client_order_id']]
        if path.startswith('/v2/options/contracts/'):
            return dict(symbol=path.split('/')[-1], tradable=True, status='active', type='call',
                        strike_price='145', expiration_date=(bot.ahora() + timedelta(days=9)).date().isoformat(), size='100')
        if 'quotes/latest' in path:
            return {'quotes': {params['symbols']: dict(t=bot.ahora().isoformat(), bp='.33', ap='.38', **{'as': 3})}}
        raise AssertionError(path)

class PaperTests(unittest.TestCase):
    def test_reintenta_get_ssl_pero_no_post(self):
        import comprar_alpaca as client
        import ssl
        from urllib.error import URLError
        from unittest.mock import MagicMock
        api=object.__new__(Alpaca)
        api.base='https://paper-api.alpaca.markets';api.headers={}
        response=MagicMock()
        response.__enter__.return_value.read.return_value=b'{}'
        error=URLError(ssl.SSLEOFError('interrumpido'))
        with patch.object(client,'urlopen',side_effect=[error,response]) as call, patch.object(client.time,'sleep'):
            self.assertEqual(api.request('/v2/account'),{})
            self.assertEqual(call.call_count,2)
        with patch.object(client,'urlopen',side_effect=error) as call, patch.object(client.time,'sleep'):
            with self.assertRaises(URLError):api.request('/v2/orders',payload={'symbol':'X'})
            self.assertEqual(call.call_count,1)

    def test_numero_ausente_da_error_legible(self):
        from comprar_alpaca import numero
        for v in (None,'','NaN'):
            with self.assertRaises(ValueError):numero(v)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.patch = patch.object(bot, 'BASE', self.path)
        self.patch.start()
        self.reg = bot.Registro(self.path / 'orders.sqlite3', 'paper-account')
        self.api = FakeAPI()
        n = bot.ahora()
        self.row = dict(lado='COMPRAR', viol_estatica=False, quote_timestamp=n.isoformat(),
                        modelo_fecha=n.date().isoformat(), modelo_cotizacion_mas_antigua=n.isoformat(),
                        source_feed='Alpaca indicative', contrato='COP' + (n + timedelta(days=9)).strftime('%y%m%d') + 'C00145000',
                        tipo='call', strike=145, venc=(n + timedelta(days=9)).date().isoformat(), arbol=.464, edge=.22)
        self.args = SimpleNamespace(max_ordenes=1, presupuesto=Decimal(100), cantidad=1, feed='indicative', enviar=True)

    def tearDown(self):
        self.reg.db.close()
        self.patch.stop()
        self.tmp.cleanup()

    def test_solo_paper(self):
        with self.assertRaises(ValueError):
            Alpaca('live')
        api = object.__new__(Alpaca)
        api.base = 'https://api.alpaca.markets'
        with self.assertRaises(ValueError):
            api.request('/v2/orders', payload={'symbol': 'X'})

    def test_cantidad_configurada_es_maximo_del_plan(self):
        self.args.cantidad = 10
        self.args.enviar = False
        self.args.configuracion = {'modelo': {'stop_pct_long': .5}, 'paper': {}}
        self.row.update(riesgo_aprobado=True, cantidad_plan=2)
        order = {'qty':'2','limit_price':'.35','client_order_id':'prueba-cantidad'}
        with patch.object(bot,'liquidez',return_value=True) as liq, patch.object(bot,'preparar',return_value=(order,Decimal(70))) as prep:
            result = bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
        self.assertEqual(result[0]['estado'],'vista_previa')
        self.assertEqual(prep.call_args.args[4],2)
        self.assertEqual(liq.call_args.args[3],2)
        self.assertEqual(self.api.posts,[])

    def test_plan_rechazado_conserva_motivo(self):
        self.args.configuracion = {'modelo': {'stop_pct_long': .5}, 'paper': {}}
        self.row.update(riesgo_aprobado=False, cantidad_plan=2, motivo_plan='vida insuficiente')
        with patch.object(bot,'preparar') as prep:
            result = bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
        self.assertIn('vida insuficiente',result[0]['motivo'])
        prep.assert_not_called()

    def test_envio_presupuesto_persistente_y_seguimiento(self):
        bot.enviar_candidatas(self.api, self.reg, [self.row], self.args)
        self.assertEqual(len(self.api.posts), 1)
        self.assertEqual(self.reg.consumo(bot.ahora().date().isoformat()), (Decimal(35), 1))
        reopened = bot.Registro(self.path / 'orders.sqlite3', 'paper-account')
        try:
            bot.enviar_candidatas(self.api, reopened, [self.row], self.args)
            self.assertEqual(len(self.api.posts), 1)
            order = next(iter(self.api.orders.values()))
            order.update(status='filled', filled_qty='1', filled_avg_price='.35')
            result = bot.seguimiento(self.api, reopened)
            self.assertEqual(result[0]['filled_qty'], '1')
            self.assertEqual(result[0]['estado'], 'filled')
            self.assertFalse(self.api.deletes)
        finally:
            reopened.db.close()

    def test_reintenta_mismo_contrato_tras_intentos_terminados_sin_tope_diario(self):
        self.args.max_ordenes=None;self.args.presupuesto=None
        # Incluye un intento de la version anterior con id fijo por dia.
        anterior,costo=preparar(self.row,self.api.request('/v2/options/contracts/'+self.row['contrato']),
            self.api.request('/v1beta1/options/quotes/latest',{'symbols':self.row['contrato']})['quotes'][self.row['contrato']],bot.ahora())
        self.reg.reservar(anterior,costo,None,None)
        self.reg.actualizar(anterior['client_order_id'],dict(status='canceled',filled_qty='0'))
        self.api.orders[anterior['client_order_id']]=dict(anterior,id='anterior',status='canceled',filled_qty='0')
        ids={anterior['client_order_id']}
        for estado in ('canceled','rejected','expired'):
            resultado=bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
            self.assertEqual(resultado[0]['estado'],'new')
            orden=self.api.posts[-1]
            self.assertNotIn(orden['client_order_id'],ids)
            self.assertLessEqual(len(orden['client_order_id']),48)
            ids.add(orden['client_order_id'])
            self.api.orders[orden['client_order_id']].update(status=estado,filled_qty='0')
            bot.seguimiento(self.api,self.reg,permitir_cancelar=False)
        self.assertEqual(len(self.api.posts),3)
        self.assertEqual(len(self.reg.filas()),4)

    def test_no_duplica_orden_pendiente_aunque_no_aparezca_en_listado_remoto(self):
        self.args.max_ordenes=None;self.args.presupuesto=None
        bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
        resultado=bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
        self.assertEqual(len(self.api.posts),1)
        self.assertIn('pendiente',resultado[0]['motivo'])

    def test_paquete_cop_remoto_no_bloquea_una_compra_vlo(self):
        self.row['contrato']=self.row['contrato'].replace('COP','VLO')
        self.args.enviar=False;self.args.max_ordenes=None;self.args.presupuesto=None
        original=self.api.request
        def request(path,params=None,**kwargs):
            if path=='/v2/orders' and not kwargs.get('payload'):
                return [dict(id='pkg-cop',status='new',symbol='COP',order_class='mleg',
                             legs=[dict(symbol='COP261120C00145000')])]
            return original(path,params,**kwargs)
        self.api.request=request
        resultado=bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
        self.assertEqual(resultado[0]['estado'],'vista_previa')
        self.assertFalse(self.api.posts)

    def test_pata_del_mismo_contrato_si_bloquea_y_muestra_id(self):
        self.args.enviar=False;self.args.max_ordenes=None;self.args.presupuesto=None
        original=self.api.request
        def request(path,params=None,**kwargs):
            if path=='/v2/orders' and not kwargs.get('payload'):
                return [dict(id='paquete-real',status='new',symbol=None,order_class='mleg',legs=[dict(symbol=self.row['contrato'])])]
            return original(path,params,**kwargs)
        self.api.request=request
        resultado=bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
        self.assertEqual(resultado[0]['estado'],'omitida')
        self.assertIn(self.row['contrato'],resultado[0]['motivo'])
        self.assertIn('paquete-real',resultado[0]['motivo'])
        self.assertFalse(self.api.posts)

    def test_rechazo_422_permite_otro_intento_en_el_siguiente_ciclo(self):
        self.args.max_ordenes=None;self.args.presupuesto=None
        original=self.api.request
        def request(path,params=None,**kwargs):
            resultado=original(path,params,**kwargs)
            if kwargs.get('payload') and len(self.api.posts)==1:
                resultado.update(status='rejected')
                raise HTTPError('',422,'precio no aceptado',{},None)
            return resultado
        self.api.request=request
        resultado=bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
        self.assertEqual(resultado[0]['estado'],'rejected')
        resultado=bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
        self.assertEqual(resultado[0]['estado'],'new')
        self.assertEqual(len(self.api.posts),2)
        self.assertNotEqual(self.api.posts[0]['client_order_id'],self.api.posts[1]['client_order_id'])

    def preparar_pendiente_antigua(self):
        self.args.max_ordenes=None;self.args.presupuesto=None
        self.row.update(modelo_precio='bs',modelo_confiable=True,riesgo_aprobado=True)
        bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
        self.reg.db.execute('UPDATE ordenes SET creado=?',((bot.ahora()-timedelta(seconds=120)).isoformat(),))
        self.reg.db.commit()
        self.args.configuracion={'modelo':dict(reevaluar_pendientes_segundos=90,limite_ejecutable=True,max_edad_modelo_segundos=1200)}

    def test_reevalua_y_cancela_solo_entrada_propia_sin_fills(self):
        self.preparar_pendiente_antigua()
        resultado=bot.reevaluar_pendientes(self.api,self.reg,[self.row],self.args)
        self.assertEqual(resultado[0]['estado'],'cancelada_para_reevaluar')
        self.assertEqual(self.reg.filas()[0]['estado'],'canceled')
        self.assertEqual(len(self.api.posts),1)
        self.assertEqual(len(self.api.deletes),1)

    def test_reevaluacion_acepta_quote_actualizada_durante_consulta(self):
        self.preparar_pendiente_antigua()
        reloj=[bot.ahora()]
        original=self.api.request
        def request(path,*args,**kwargs):
            if 'quotes/latest' in path:reloj[0]+=timedelta(seconds=1)
            return original(path,*args,**kwargs)
        with patch.object(bot,'ahora',side_effect=lambda:reloj[0]),patch.object(self.api,'request',side_effect=request):
            resultado=bot.reevaluar_pendientes(self.api,self.reg,[self.row],self.args)
        self.assertEqual(resultado[0]['estado'],'cancelada_para_reevaluar')
        self.assertEqual(len(self.api.deletes),1)

    def test_reevaluacion_preview_no_cancela(self):
        self.preparar_pendiente_antigua();self.args.enviar=False
        resultado=bot.reevaluar_pendientes(self.api,self.reg,[self.row],self.args)
        self.assertEqual(resultado[0]['estado'],'propuesta_cancelar_entrada')
        self.assertFalse(self.api.deletes)
        self.assertEqual(self.reg.filas()[0]['estado'],'new')

    def test_reevaluacion_conserva_parciales_y_modelo_viejo(self):
        self.preparar_pendiente_antigua()
        cid=self.reg.filas()[0]['client_id']
        self.reg.actualizar(cid,dict(id='fake-order',status='partially_filled',filled_qty='1'))
        self.assertEqual(bot.reevaluar_pendientes(self.api,self.reg,[self.row],self.args),[])
        self.reg.actualizar(cid,dict(id='fake-order',status='new',filled_qty='0'))
        vieja=dict(self.row,quote_timestamp=(bot.ahora()-timedelta(hours=1)).isoformat())
        self.assertEqual(bot.reevaluar_pendientes(self.api,self.reg,[vieja],self.args),[])
        self.assertFalse(self.api.deletes)

    def test_fill_durante_cancelacion_no_abre_otra_compra(self):
        self.preparar_pendiente_antigua()
        original=self.api.request
        def request(path,params=None,**kwargs):
            if kwargs.get('method')=='DELETE':
                orden=next(iter(self.api.orders.values()))
                orden.update(status='filled',filled_qty='1',filled_avg_price='.35')
                raise HTTPError('',422,'already filled',{},None)
            return original(path,params,**kwargs)
        self.api.request=request
        resultado=bot.reevaluar_pendientes(self.api,self.reg,[self.row],self.args)
        self.assertEqual(resultado[0]['estado'],'entrada_ejecutada_durante_cancelacion')
        resultado=bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
        self.assertEqual(resultado[0]['estado'],'omitida')
        self.assertEqual(len(self.api.posts),1)

    def test_timeout_reconciliado_sin_reenviar(self):
        self.api.uncertain = True
        with self.assertRaises(TimeoutError):
            bot.enviar_candidatas(self.api, self.reg, [self.row], self.args)
        self.assertEqual(self.reg.filas()[0]['estado'], 'pendiente_reconciliar')
        with self.assertRaises(ValueError):
            bot.enviar_candidatas(self.api, self.reg, [self.row], self.args)
        bot.seguimiento(self.api, self.reg, caducidad=1000)
        self.assertEqual(self.reg.filas()[0]['estado'], 'new')
        bot.enviar_candidatas(self.api, self.reg, [self.row], self.args)
        self.assertEqual(len(self.api.posts), 1)

    def test_respuesta_ilegible_bloquea_mas_envios(self):
        original = self.api.request
        def corrupta(path, params=None, **kwargs):
            if kwargs.get('payload'):
                original(path, params, **kwargs)
                raise ValueError('JSON incompleto')
            return original(path, params, **kwargs)
        self.api.request = corrupta
        self.args.max_ordenes = 3
        with self.assertRaises(RuntimeError):
            bot.enviar_candidatas(self.api, self.reg, [self.row, self.row], self.args)
        self.assertEqual(len(self.api.posts), 1)
        self.assertEqual(self.reg.filas()[0]['estado'], 'pendiente_reconciliar')

    def test_intento_no_encontrado_permanece_reservado(self):
        self.api.uncertain = True
        with self.assertRaises(TimeoutError):
            bot.enviar_candidatas(self.api, self.reg, [self.row], self.args)
        self.api.orders.clear()
        bot.seguimiento(self.api, self.reg)
        self.assertEqual(self.reg.filas()[0]['estado'], 'pendiente_reconciliar')
        self.assertEqual(self.reg.consumo(bot.ahora().date().isoformat()), (Decimal(35), 1))

    def test_pendiente_antigua_no_se_cancela_ni_se_duplica(self):
        bot.enviar_candidatas(self.api, self.reg, [self.row], self.args)
        with patch.object(bot, 'ahora', return_value=bot.ahora() + timedelta(minutes=10)):
            rows = bot.seguimiento(self.api, self.reg, caducidad=60)
        self.assertEqual(rows[0]['estado'], 'new')
        self.assertFalse(self.api.deletes)
        bot.enviar_candidatas(self.api, self.reg, [self.row], self.args)
        self.assertEqual(len(self.api.posts), 1)

    def test_cancelacion_y_parcial(self):
        bot.enviar_candidatas(self.api, self.reg, [self.row], self.args)
        order = next(iter(self.api.orders.values()))
        order.update(status='partially_filled', filled_qty='1', filled_avg_price='.35')
        rows = bot.seguimiento(self.api, self.reg, cancelar=True)
        self.assertEqual(rows[0]['estado'], 'canceled')
        self.assertEqual(rows[0]['filled_qty'], '1')
        self.assertEqual(self.api.deletes, ['/v2/orders/fake-order'])

    def test_preview_no_reserva_y_presupuesto(self):
        self.args.enviar = False
        bot.enviar_candidatas(self.api, self.reg, [self.row], self.args)
        self.assertFalse(self.reg.filas())
        self.assertFalse(self.api.posts)
        self.args.enviar = True
        self.args.presupuesto = Decimal(20)
        result = bot.enviar_candidatas(self.api, self.reg, [self.row], self.args)
        self.assertEqual(result[0]['estado'], 'omitida')
        self.assertFalse(self.api.posts)

    def test_superficie_antigua_y_feed(self):
        self.row['modelo_cotizacion_mas_antigua'] = (bot.ahora() - timedelta(hours=1)).isoformat()
        result = bot.enviar_candidatas(self.api, self.reg, [self.row], self.args)
        self.assertEqual(result[0]['estado'], 'omitida')
        self.assertFalse(self.api.posts)
        self.row['source_feed'] = 'Alpaca opra'
        result = bot.enviar_candidatas(self.api, self.reg, [self.row], self.args)
        self.assertIn('trazabilidad', result[0]['motivo'])

    def test_descarga_paginada_excluye_antiguas_y_ajustadas(self):
        n = bot.ahora()
        sym = self.row['contrato']
        def request(path, params=None, **kwargs):
            if '/stocks/' in path:
                return {'trades': {'COP': {'p': 135, 't': n.isoformat()}}}
            q = dict(t=n.isoformat(), bp=.33, ap=.38, bs=3, **{'as': 3})
            if 'page_token' not in params:
                return {'snapshots': {sym: {'latestQuote': q}}, 'next_page_token': 'page2'}
            old = dict(q, t=(n - timedelta(days=1)).isoformat())
            return {'snapshots': {sym.replace('C00145000', 'P00145000'): {'latestQuote': old},
                                  sym.replace('COP', 'COP1'): {'latestQuote': q}}}
        rows = bot.descargar(SimpleNamespace(request=request), ['COP'], 'indicative', self.path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['contract_symbol'], sym)

    def test_configuracion_integrada_revalida_liquidez_y_stop(self):
        def defaults():
            return {'modelo':{'liq_spread_exec':.20,'liq_prof_exec':5,'stop_pct_long':.5,'umbral_senal':.02},'paper':{'min_open_interest':100,'max_edad_oi_dias':4}}
        self.args.configuracion = defaults()
        self.row.update(riesgo_aprobado=True, cantidad_plan=5)
        old = self.api.request
        def request(path, params=None, **kwargs):
            result = old(path, params, **kwargs)
            if path.startswith('/v2/options/contracts/'):
                result.update(open_interest=200, open_interest_date=bot.ahora().date().isoformat())
            if 'quotes/latest' in path:
                result['quotes'][self.row['contrato']].update(bs=5, **{'as':5})
            return result
        self.api.request = request
        self.args.configuracion['modelo']['stop_pct_long'] = .01
        result = bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
        self.assertIn('Stop porcentual',result[0]['motivo'])
        self.assertFalse(self.api.posts)
        self.args.configuracion['modelo']['stop_pct_long'] = .5
        bot.enviar_candidatas(self.api,self.reg,[self.row],self.args)
        self.assertEqual(len(self.api.posts),1)

    def test_volumen_paginado_solo_dia_actual(self):
        now=bot.ahora(); symbol=self.row['contrato']
        def request(path, params=None, **kwargs):
            if '/stocks/' in path:
                return {'trades':{'COP':{'p':135,'t':now.isoformat()}}}
            if path.endswith('/bars'):
                if not params.get('page_token'):
                    return {'bars':{symbol:[{'t':(now-timedelta(days=1)).isoformat(),'v':900}]},'next_page_token':'dos'}
                return {'bars':{symbol:[{'t':now.isoformat(),'v':12}]}}
            return {'snapshots':{symbol:{'latestQuote':{'t':now.isoformat(),'bp':.33,'ap':.38,'bs':5,'as':5}}}}
        rows=bot.descargar(SimpleNamespace(request=request),['COP'],'indicative',self.path,con_volumen=True)
        self.assertEqual(rows[0]['daily_volume'],12)

if __name__ == '__main__':
    unittest.main()
