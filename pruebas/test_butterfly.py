import sys
import copy
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from datetime import datetime,timezone,timedelta
from urllib.error import HTTPError
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'08_Paper_trading/_api'))
import butterfly as b
import paper_bot as bot

class Fake:
    def __init__(self):
        self.now=datetime.now(timezone.utc);self.venc=(self.now+timedelta(days=20)).date().isoformat()
        self.symbols=['COP'+self.venc.replace('-','')[2:]+'C'+f'{k*1000:08}' for k in (100,105,110)]
        self.quotes={s:dict(bp=bid,ap=ask,bs=20,**{'as':20},t=self.now.isoformat()) for s,bid,ask in zip(self.symbols,[1,1.29,1],[1.02,1.31,1.02])}
        self.orders={};self.posts=[];self.positions=[];self.level=3;self.uncertain=False
    def rows(self):
        return [dict(contract_symbol=s,underlying='COP',expiration_date=self.venc,option_type='call',strike=k,
                     bid=self.quotes[s]['bp'],ask=self.quotes[s]['ap'],bid_size=20,ask_size=20,quote_timestamp=self.quotes[s]['t'],viol_alguna=True) for s,k in zip(self.symbols,[100,105,110])]
    def request(self,path,params=None,payload=None,data=False,method=None):
        if method in ('DELETE','PATCH'):raise AssertionError('No cancelar ni reemplazar')
        if path=='/v2/account':return dict(status='ACTIVE',options_trading_level=self.level,options_buying_power='100000')
        if path=='/v2/clock':return dict(is_open=True)
        if path=='/v2/positions':return self.positions
        if path=='/v2/orders:by_client_order_id':
            cid=params['client_order_id']
            if cid not in self.orders:raise HTTPError('',404,'not found',{},None)
            return copy.deepcopy(self.orders[cid])
        if path.startswith('/v2/orders/'):
            return copy.deepcopy(next(o for o in self.orders.values() if o['id']==path.split('/')[-1]))
        if path=='/v2/orders':
            if payload:
                self.posts.append(copy.deepcopy(payload))
                o=dict(payload,id=str(len(self.posts)),status='new',filled_qty='0')
                self.orders[payload['client_order_id']]=o
                if self.uncertain:raise TimeoutError('POST incierto')
                return copy.deepcopy(o)
            return [copy.deepcopy(o) for o in self.orders.values() if o['status'] not in b.TERMINALES]
        if path=='/v1beta1/options/quotes/latest':return dict(quotes=self.quotes)
        if path.startswith('/v2/options/contracts/'):
            s=path.split('/')[-1];k=[100,105,110][self.symbols.index(s)]
            return dict(symbol=s,underlying_symbol='COP',tradable=True,status='active',type='call',expiration_date=self.venc,strike_price=str(k),size='100',open_interest=1000,open_interest_date=self.now.date().isoformat())
        raise AssertionError(path)
    def fill(self,index=0,qty=1):
        order=self.orders[self.posts[index]['client_order_id']]
        order.update(status='filled' if qty==int(order['qty']) else 'partially_filled',filled_qty=str(qty))
        order['legs']=[dict(l,filled_qty=str(int(l['ratio_qty'])*qty),filled_avg_price=str(self.quotes[l['symbol']]['ap' if l['side']=='buy' else 'bp'])) for l in order['legs']]
        by={p['symbol']:int(p['qty']) for p in self.positions}
        for l in order['legs']:
            by[l['symbol']]=by.get(l['symbol'],0)+(1 if l['side']=='buy' else -1)*int(l['filled_qty'])
        self.positions=[dict(symbol=s,qty=str(q),asset_class='us_option',avg_entry_price='1') for s,q in by.items() if q]

class ButterflyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.reg=bot.Registro(Path(self.tmp.name)/'test.sqlite','test')
        self.api=Fake();self.cfg={};self.candidates=b.detectar(self.api.rows(),self.cfg,self.api.now)
    def tearDown(self):self.reg.db.close();self.tmp.cleanup()
    def abrir(self,enviar=True):return b.abrir(self.api,self.reg,self.candidates,self.cfg,'indicative',1000,3,enviar)
    def test_detecta_credito_no_filtra_violacion(self):
        self.assertEqual(len(self.candidates),1)
        p=self.candidates[0]
        self.assertEqual(p['sentido'],'larga')
        self.assertEqual(p['signos'],[1,-2,1])
        self.assertLess(float(p['limite']),0)
        self.assertGreater(float(p['piso_neto_usd']),0)
    def test_butterfly_debito_no_es_arbitraje(self):
        rows=self.api.rows();rows[1].update(bid=.6,ask=.62)
        self.assertEqual(b.detectar(rows,self.cfg,self.api.now),[])
    def test_inversa_solo_si_credito_supera_ancho_y_costos(self):
        rows=self.api.rows()
        for r in (rows[0],rows[2]):r.update(bid=4,ask=4.02)
        rows[1].update(bid=1,ask=1.02)
        ps=b.detectar(rows,self.cfg,self.api.now)
        self.assertEqual(ps[0]['sentido'],'inversa')
        self.assertLess(float(ps[0]['limite']),-5)
    def test_quote_antigua_y_desfase(self):
        rows=self.api.rows();rows[0]['quote_timestamp']=(self.api.now-timedelta(seconds=10)).isoformat()
        self.assertEqual(b.detectar(rows,self.cfg,self.api.now),[])
    def test_preview_no_post_ni_reserva(self):
        result=self.abrir(False)
        self.assertEqual(result[0]['estado'],'vista_previa')
        self.assertFalse(self.api.posts);self.assertFalse(b.Libro(self.reg).ordenes())
    def test_envia_tres_patas_en_un_post_no_duplica(self):
        self.abrir();self.abrir()
        self.assertEqual(len(self.api.posts),1)
        o=self.api.posts[0]
        self.assertEqual(o['order_class'],'mleg')
        self.assertEqual([l['ratio_qty'] for l in o['legs']],['1','2','1'])
        self.assertNotIn('symbol',o);self.assertNotIn('side',o)

    def test_orden_abierta_alpaca_con_patas_mleg_no_interrumpe_abrir(self):
        self.abrir()
        original=self.api.request
        def request(path,*args,**kwargs):
            res=original(path,*args,**kwargs)
            if path=='/v2/orders' and not kwargs.get('payload'):
                for padre in res:
                    for pata in padre.get('legs') or []:pata.update(order_class='mleg',legs=None)
            return res
        self.api.request=request
        resultado=self.abrir()
        self.assertEqual(resultado[0]['estado'],'omitida')
        self.assertIn('orden abierta',resultado[0]['motivo'])
        self.assertEqual(len(self.api.posts),1)

    def test_listado_no_verificable_bloquea_apertura_sin_romper_proceso(self):
        original=self.api.request
        def request(path,*args,**kwargs):
            if path=='/v2/orders' and not kwargs.get('payload'):
                return [dict(id='incompleta',order_class='mleg',status='new',symbol=None,legs=None)]
            return original(path,*args,**kwargs)
        self.api.request=request
        resultado=self.abrir()
        self.assertEqual(resultado[0]['estado'],'bloqueado_verificacion_ordenes')
        self.assertFalse(self.api.posts)
    def test_reintenta_paquete_cancelado_o_rechazado_con_id_nuevo(self):
        self.cfg.update(butterfly_presupuesto_usd=None,butterfly_max_abiertas=None)
        ids=set()
        for estado in ('canceled','rejected','expired'):
            resultado=b.abrir(self.api,self.reg,self.candidates,self.cfg,'indicative',None,None,True)
            self.assertEqual(resultado[0]['estado'],'new')
            orden=self.api.posts[-1];cid=orden['client_order_id']
            self.assertNotIn(cid,ids);ids.add(cid)
            self.api.orders[cid].update(status=estado,filled_qty='0')
        self.assertEqual(len(self.api.posts),3)
    def test_reabre_paquete_cerrado_y_refresca_cantidad_y_reserva(self):
        self.cfg.update(butterfly_presupuesto_usd=None,butterfly_max_abiertas=None)
        b.abrir(self.api,self.reg,self.candidates,self.cfg,'indicative',None,None,True)
        self.api.fill()
        originales=copy.deepcopy(self.api.quotes)
        self.api.quotes[self.api.symbols[1]].update(bp=.8,ap=.82)
        b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.api.fill(index=1)
        self.api.quotes=originales
        self.cfg['butterfly_max_paquetes']=2
        resultado=b.abrir(self.api,self.reg,self.candidates,self.cfg,'indicative',None,None,True)
        self.assertEqual(resultado[0]['estado'],'new')
        self.assertEqual(len(self.api.posts),3)
        self.assertEqual(self.api.posts[2]['qty'],'2')
        self.assertNotEqual(self.api.posts[0]['client_order_id'],self.api.posts[2]['client_order_id'])
        paquete=b.Libro(self.reg).paquetes()[self.candidates[0]['id']]
        self.assertEqual(paquete['qty'],2)
        reserva,_,n=b.reserva_y_contratos(self.reg)
        self.assertEqual(reserva,b.numero(paquete['reserva_usd'])/2*3)
        self.assertEqual(n,2)
    def test_revalida_si_edge_desaparece_no_envia(self):
        self.api.quotes[self.api.symbols[1]].update(bp=.6,ap=.62)
        result=self.abrir();self.assertFalse(self.api.posts)
        self.assertIn('desaparecio',result[0]['motivo'])
    def test_candidata_duplicada_no_reintenta_para_eludir_oi_invalido(self):
        original=self.api.request;consultas=[]
        def request(path,*args,**kwargs):
            res=original(path,*args,**kwargs)
            if path.startswith('/v2/options/contracts/'):
                consultas.append(path)
                if len(consultas)==1:res['open_interest_date']=None
            return res
        self.api.request=request
        result=b.abrir(self.api,self.reg,self.candidates*2,self.cfg,'indicative',1000,3,True)
        self.assertEqual(result[0]['estado'],'omitida')
        self.assertIn('fecha de open interest ausente',result[0]['motivo'])
        self.assertEqual(len(result),1)
        self.assertFalse(self.api.posts)
        self.assertEqual(len(consultas),1)

    def test_open_interest_nulo_no_envia_ni_reserva(self):
        original=self.api.request
        def request(path,*args,**kwargs):
            res=original(path,*args,**kwargs)
            if path.startswith('/v2/options/contracts/'):res['open_interest']=None
            return res
        self.api.request=request
        result=self.abrir()
        self.assertEqual(result[0]['estado'],'omitida')
        self.assertIn('open interest desconocido',result[0]['motivo'])
        self.assertFalse(self.api.posts)
        self.assertFalse(b.Libro(self.reg).ordenes())
    def test_nivel2_no_envia(self):
        self.api.level=2
        self.assertEqual(self.abrir()[0]['estado'],'bloqueado_cuenta_o_nivel_3')
        self.assertFalse(self.api.posts)
    def test_presupuesto_no_aumenta_por_credito(self):
        self.cfg['butterfly_presupuesto_usd']=100
        result=self.abrir();self.assertFalse(self.api.posts)
        self.assertIn('Presupuesto',result[0]['motivo'])
    def test_post_incierto_no_se_repite(self):
        self.api.uncertain=True
        with self.assertRaises(TimeoutError):self.abrir()
        self.api.uncertain=False;self.abrir()
        self.assertEqual(len(self.api.posts),1)
    def test_fills_parciales_por_paquete(self):
        self.cfg.update(butterfly_max_paquetes=2,butterfly_presupuesto_usd=2000)
        b.abrir(self.api,self.reg,self.candidates,self.cfg,'indicative',2000,3,True)
        self.api.fill(qty=1)
        status=b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertEqual(status[0]['neto'],1)
        self.assertEqual(status[0]['estado'],'orden_pendiente')
        self.assertEqual(len(self.api.posts),1)
    def test_cierra_paquete_y_calcula_pnl(self):
        self.abrir();self.api.fill()
        self.api.quotes[self.api.symbols[1]].update(bp=.8,ap=.82)
        result=b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertTrue(result[0]['enviado']);self.assertEqual(len(self.api.posts),2)
        close=self.api.posts[1]
        self.assertEqual([l['position_intent'] for l in close['legs']],['sell_to_close','buy_to_close','sell_to_close'])
        self.api.fill(index=1)
        result=b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertEqual(result[0]['estado'],'sin_posicion')
        self.assertGreater(float(result[0]['pnl_realizado_usd']),0)
        self.assertEqual(len(self.api.posts),2)

    def test_stop_paquete_desactivado_deja_correr_perdida(self):
        self.abrir();self.api.fill()
        self.api.quotes[self.api.symbols[1]].update(bp=2,ap=2.02)
        self.cfg['cerrar_por_perdida']=False
        with patch('plazos_opciones.debe_cerrar',return_value=False):
            result=b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
            self.assertLess(float(result[0]['pnl_liquidacion_usd']),-50)
            self.assertEqual(result[0]['estado'],'vigilando')
            self.assertEqual(len(self.api.posts),1)
            self.cfg['cerrar_por_perdida']=True
            result=b.supervisar(self.api,self.reg,self.cfg,'indicative',False)
            self.assertEqual(result[0]['estado'],'stop_paquete')

    def test_sin_stop_paquete_conserva_toma_ganancia(self):
        self.cfg['cerrar_por_perdida']=False
        self.abrir();self.api.fill()
        self.api.quotes[self.api.symbols[1]].update(bp=.8,ap=.82)
        with patch('plazos_opciones.debe_cerrar',return_value=False):
            result=b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertTrue(result[0]['enviado'])
        self.assertGreater(float(result[0]['pnl_liquidacion_usd']),0)
        self.assertEqual(len(self.api.posts),2)
    def test_asignacion_no_cierra_patas_sueltas(self):
        self.abrir();self.api.fill();self.api.positions.pop()
        result=b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertEqual(result[0]['estado'],'bloqueado_asignacion_o_posicion_ajena')
        self.assertEqual(len(self.api.posts),1)
    def test_patas_fill_inconsistente_bloquea(self):
        self.abrir();self.api.fill()
        next(iter(self.api.orders.values()))['legs'][1]['filled_qty']='1'
        result=b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertEqual(result[0]['estado'],'fills_inconsistentes')
    def test_reserva_compartida_no_es_cero_por_credito(self):
        self.abrir()
        reserva,symbols,n=b.reserva_y_contratos(self.reg)
        self.assertGreater(float(reserva),500)
        self.assertEqual(symbols,set(self.api.symbols));self.assertEqual(n,1)



class IntegracionButterflyTests(unittest.TestCase):
    def test_entrada_butterfly_independiente_del_arbol(self):
        import importlib.util
        from unittest.mock import patch,Mock
        path=Path(__file__).resolve().parents[1]/'08_Paper_trading/api_alpaca.py'
        spec=importlib.util.spec_from_file_location('entrada_bf',path)
        api=importlib.util.module_from_spec(spec);spec.loader.exec_module(api)
        fake=Fake();original=fake.request
        def request(path,*args,**kw):
            res=original(path,*args,**kw)
            if path=='/v2/account':res.update(id='test-id',account_number='test-id')
            return res
        fake.request=request
        modelo=Mock(side_effect=AssertionError('No deberia calibrar el arbol'))
        cfg=dict(estrategia_paper='butterfly',butterfly_habilitada=True,cobertura_delta=False,tickers=['COP'])
        with tempfile.TemporaryDirectory() as tmp,patch.object(api,'BASE',Path(tmp)/'08_Paper_trading'),patch.object(api.bot,'BASE',Path(tmp)),patch.object(api.bot,'STOP',Path(tmp)/'DETENER'),patch.object(api,'ClientePaper',return_value=fake):
            api.BASE.mkdir()
            api.ejecutar(cfg,modo='paper',enviar=False,cuenta_esperada='test-id',feed='indicative',presupuesto=1000,max_trades=3,contratos=1,ciclos=1,intervalo=1,descargar=lambda *a:fake.rows(),recalibrar=modelo)
            import json
            result=json.loads(next(api.BASE.glob('corridas_api/*/resultado.json')).read_text())
            self.assertEqual(result['butterflies'][0]['estado'],'vista_previa')
            self.assertEqual(result['decisiones'],[])
            modelo.assert_not_called();self.assertFalse(fake.posts)

if __name__=='__main__':unittest.main()
