"""Economia de apertura/salida, estructuras protegidas y persistencia, sin red."""
import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
sys.path.insert(0,str(BASE/'08_Paper_trading/_api'))
import butterfly as b
import paper_bot as bot
from test_butterfly import Fake


class Mercado(Fake):
    def rows(self):
        return [dict(contract_symbol=s,underlying=s[:-15],expiration_date=self.venc,
            option_type='call' if s[-9]=='C' else 'put',strike=int(s[-8:])/1000,
            bid=q['bp'],ask=q['ap'],bid_size=q['bs'],ask_size=q['as'],quote_timestamp=q['t'])
            for s,q in self.quotes.items()]

    def request(self,path,*args,**kwargs):
        if path.startswith('/v2/options/contracts/'):
            s=path.split('/')[-1]
            return dict(symbol=s,underlying_symbol=s[:-15],tradable=True,status='active',
                type='call' if s[-9]=='C' else 'put',expiration_date=self.venc,
                strike_price=str(int(s[-8:])/1000),size=100,open_interest=1000,
                open_interest_date=self.now.date().isoformat())
        return super().request(path,*args,**kwargs)


class MejorasPaquetesTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.reg=bot.Registro(Path(self.tmp.name)/'pruebas.sqlite','cuenta_prueba')
        self.addCleanup(self.reg.db.close)
        self.api=Mercado();self.cfg=dict(butterfly_presupuesto_usd=None,butterfly_max_abiertas=None,
            butterfly_max_paquetes=None,butterfly_ganancia_min_usd=5)

    def simple(self,spread_usd=4):
        d=Decimal(str(spread_usd))/200
        qs=[dict(bp=10,ap=Decimal(10)+d,bs=20,**{'as':20},t=self.api.now.isoformat()),
            dict(bp=8,ap=Decimal(8)+d,bs=20,**{'as':20},t=self.api.now.isoformat())]
        p=dict(symbols=self.api.symbols[:2],strikes=['100','105'],signos=[-1,1],
               piso_payoff='-5',tipo='call',limite=str(-Decimal(10)+Decimal(8)+d))
        return p,qs

    def test_seis_costos_historicos_no_pueden_abrir_dentro_del_stop(self):
        for spread in [70,67,131,109,214,160]:
            with self.subTest(spread=spread):
                p,qs=self.simple(spread)
                with self.assertRaisesRegex(ValueError,'Liquidacion inicial'):
                    b.validar_liquidacion_inicial(p,qs,b.configuracion(self.cfg))

    def test_comision_tick_y_holgura_entran_en_la_guardia(self):
        p,qs=self.simple(41.4)
        # 41.40 spread + 2.60 comision + 1 tick monetario + 5 holgura = 50.
        with self.assertRaisesRegex(ValueError,'consumen stop'):
            b.validar_liquidacion_inicial(p,qs,b.configuracion(self.cfg))
        p,qs=self.simple(4)
        d=b.validar_liquidacion_inicial(p,qs,b.configuracion(self.cfg))
        self.assertEqual(Decimal(d['perdida_liquidacion_inicial_usd']),Decimal('7.60'))
        self.assertEqual(Decimal(d['politica_salida_paquete']['stop_usd']),50)

    def test_tamano_apertura_limitado_por_salida_y_ratio_central(self):
        ps=b.detectar(self.api.rows(),self.cfg,self.api.now)
        self.api.quotes[self.api.symbols[0]]['bs']=4
        self.api.quotes[self.api.symbols[1]]['as']=6
        self.api.quotes[self.api.symbols[2]]['bs']=8
        out=b.abrir(self.api,self.reg,ps,self.cfg,'indicative',None,None,False)
        self.assertEqual(out[0]['orden']['qty'],'3')
        self.assertEqual(out[0]['profundidad_salida'],3)
        self.assertFalse(self.api.posts)

    def test_detecta_verticales_call_y_put_sin_modelo(self):
        cfg=dict(self.cfg,verticales_arbitraje=True)
        for tipo in ['call','put']:
            with self.subTest(tipo=tipo):
                api=Mercado()
                if tipo=='put':
                    prev=list(api.symbols);api.symbols=[s[:-9]+'P'+s[-8:] for s in prev]
                    api.quotes={s:api.quotes[v] for s,v in zip(api.symbols,prev)}
                # Call increasing / put decreasing en precio: monotonicidad rota.
                bids=[1,2,3] if tipo=='call' else [3,2,1]
                for s,bid in zip(api.symbols,bids):api.quotes[s].update(bp=bid,ap=bid+.02)
                ps=b.detectar(api.rows(),cfg,api.now)
                vs=[p for p in ps if p['estructura']=='vertical']
                self.assertTrue(vs)
                for p in vs:
                    self.assertEqual(p['tipo'],tipo);self.assertEqual(p['familia'],'inconsistencia_vertical')
                    self.assertEqual(sum(p['signos']),0)
                    self.assertGreater(Decimal(p['piso_neto_usd']),0)
                    o=b.payload(p,1,p['limite'],'apertura','prueba')
                    self.assertEqual(o['order_class'],'mleg');self.assertEqual(len(o['legs']),2)

    def test_cota_ancho_call_y_put(self):
        c=b.configuracion(self.cfg)
        for tipo,bids in [('call',[8,1]),('put',[1,8])]:
            qs=[dict(bp=x,ap=x+.02,bs=10,**{'as':10},t=self.api.now.isoformat()) for x in bids]
            ps=b.construir_vertical('COP',self.api.venc,tipo,[100,105],self.api.symbols[:2],qs,c,self.api.now)
            self.assertTrue(any(p['condicion_payoff']=='cota_ancho' for p in ps))
            self.assertTrue(all(Decimal(p['piso_neto_usd'])>0 for p in ps))

    def test_butterfly_put_recotiza_con_tipo_y_atomicidad(self):
        prev=list(self.api.symbols);self.api.symbols=[s[:-9]+'P'+s[-8:] for s in prev]
        self.api.quotes={s:self.api.quotes[v] for s,v in zip(self.api.symbols,prev)}
        ps=b.detectar(self.api.rows(),self.cfg,self.api.now)
        self.assertEqual(ps[0]['familia'],'inconsistencia_butterfly')
        out=b.abrir(self.api,self.reg,ps,self.cfg,'indicative',None,None,True)
        self.assertEqual(out[0]['estado'],'new')
        self.assertEqual(len(self.api.posts),1)
        self.assertEqual(len(self.api.posts[0]['legs']),3)
        self.assertTrue(all(x['symbol'][-9]=='P' for x in self.api.posts[0]['legs']))

    def test_catalogo_tipo_incorrecto_bloquea_antes_post(self):
        ps=b.detectar(self.api.rows(),self.cfg,self.api.now)
        original=self.api.request
        def request(path,*args,**kwargs):
            res=original(path,*args,**kwargs)
            if path.startswith('/v2/options/contracts/'):res['type']='put'
            return res
        self.api.request=request
        out=b.abrir(self.api,self.reg,ps,self.cfg,'indicative',None,None,True)
        self.assertEqual(out[0]['estado'],'omitida');self.assertIn('Contrato',out[0]['motivo'])
        self.assertFalse(self.api.posts)

    def test_payload_no_admite_naked_ni_fracciones_de_paquete(self):
        p=b.detectar(self.api.rows(),self.cfg,self.api.now)[0]
        for mal in [dict(p,signos=[1,-3,1]),dict(p,symbols=p['symbols'][:1],signos=[-1],strikes=['100'])]:
            with self.assertRaises(ValueError):b.payload(mal,1,p['limite'],'apertura','invalida')
        with self.assertRaises(ValueError):b.payload(p,.5,p['limite'],'apertura','fraccion')

    def test_familias_y_tickers_alternados_sin_duplicar_bs_payoff(self):
        p=b.detectar(self.api.rows(),self.cfg,self.api.now)[0]
        muchos=[dict(p,id='COP'+str(i),symbols=[s+str(i) for s in p['symbols']]) for i in range(5)]
        otro=dict(p,id='EOG',ticker='EOG',symbols=[s.replace('COP','EOG') for s in p['symbols']])
        bs=dict(p,id='BS',modelo_precio='bs',ventaja_bs_usd='999')
        out=b.ordenar_candidatas(muchos+[otro,bs,p])
        self.assertEqual(len(out),7)
        self.assertIn('EOG',[x['ticker'] for x in out[:2]])
        self.assertNotIn('BS',[x['id'] for x in out])

    def paquete_bs(self,ventaja_bruta=100,margen=0):
        # Quotes generan debito 0.02−0.29x2+1.02 = -0.54 para butterfly.
        p=b.detectar(self.api.rows(),self.cfg,self.api.now)[0]
        qs=[self.api.quotes[s] for s in p['symbols']]
        teorico=(Decimal(str(ventaja_bruta))+Decimal('5.20'))/100-Decimal('.54')
        p={k:v for k,v in p.items() if k!='politica_salida_paquete'}
        p.update(modelo_precio='bs',precios_bs=[str(teorico+2),'1','0'],
            margenes_modelo=[str(margen),'0','0'],modelo_timestamp=self.api.now.isoformat())
        return p,qs

    def test_incertidumbre_modelo_se_suma_por_ratios_y_no_se_pierde(self):
        p,qs=self.paquete_bs(20,.20)
        self.assertIsNone(b.construir_bs(p,qs,b.configuracion(self.cfg),self.api.now))
        p['margenes_modelo']=['0','.10','0']
        self.assertIsNone(b.construir_bs(p,qs,b.configuracion(self.cfg),self.api.now))

    def test_politica_unificada_pbe_y_tp_no_son_edge_de_entrada(self):
        cfg=dict(self.cfg,politica_salida_unificada=True,p_be_max=.70,paquete_edge_min_usd=5,
                 paquete_take_profit_usd=5,paquete_tp_fraccion_edge=.6,umbral_senal=0)
        p,qs=self.paquete_bs(100)
        actual=b.construir_bs(p,qs,b.configuracion(cfg),self.api.now)
        self.assertAlmostEqual(float(actual['objetivo_neto_usd_por_unidad']),60)
        self.assertLess(float(actual['pbe_neto_nominal']),.7)
        self.assertEqual(actual['politica_salida_paquete']['version'],2)
        p,qs=self.paquete_bs(10)
        with self.assertRaisesRegex(ValueError,'pBE neto nominal'):
            b.construir_bs(p,qs,b.configuracion(cfg),self.api.now)

    def test_politica_y_motivo_cierre_se_preservan_al_actualizar_respuesta(self):
        cfg=dict(self.cfg,paquete_take_profit_usd=80,butterfly_max_paquetes=1)
        ps=b.detectar(self.api.rows(),cfg,self.api.now)
        b.abrir(self.api,self.reg,ps,cfg,'indicative',None,None,True);self.api.fill(qty=1)
        self.api.quotes[self.api.symbols[1]].update(bp=.8,ap=.82)
        cambiada=dict(cfg,paquete_take_profit_usd=1000,butterfly_comision_contrato=90)
        with patch('plazos_opciones.debe_cerrar',return_value=False):
            out=b.supervisar(self.api,self.reg,cambiada,'indicative',True)
        self.assertEqual(out[0]['motivo_cierre'],'beneficio_neto')
        self.assertEqual(out[0]['take_profit_usd_por_unidad'],'80')
        self.api.fill(index=1,qty=1)
        out=b.supervisar(self.api,self.reg,cambiada,'indicative',False)
        self.assertAlmostEqual(float(out[0]['pnl_realizado_usd']),84.8)
        rs=b.Libro(self.reg).ordenes()
        close=json.loads(rs[-1]['respuesta'])
        self.assertEqual(close['_motivo_cierre'],'beneficio_neto')
        self.assertEqual(close['_politica_salida_paquete']['comision_contrato'],'0.65')

    def test_reserva_hedge_sin_respuesta_bloquea_solo_su_ticker(self):
        self.reg.db.execute('CREATE TABLE hedge_ordenes (cuenta TEXT,cid TEXT,payload TEXT,respuesta TEXT)')
        self.reg.db.execute('INSERT INTO hedge_ordenes VALUES (?,?,?,?)',
            (self.reg.account,'incierta',json.dumps(dict(symbol='COP',qty='727',side='buy')),'{}'))
        self.reg.db.commit()
        ps=b.detectar(self.api.rows(),self.cfg,self.api.now)
        extra=Mercado();prev=list(extra.quotes)
        extra.quotes={s.replace('COP','EOG'):q for s,q in extra.quotes.items()}
        self.api.quotes.update(extra.quotes)
        ps+=b.detectar(extra.rows(),self.cfg,extra.now)
        out=b.abrir(self.api,self.reg,ps,self.cfg,'indicative',None,None,True)
        cop=next(x for x in out if x['ticker']=='COP');eog=next(x for x in out if x['ticker']=='EOG')
        self.assertIn('Hedge del ticker',cop['motivo']);self.assertEqual(eog['estado'],'new')
        self.assertEqual(len(self.api.posts),1)

    def test_callback_detectores_no_se_serializa_en_cfg(self):
        llamados=[]
        rows=self.api.rows()*15
        b.detectar(rows,self.cfg,self.api.now,revisar=lambda:llamados.append(1))
        self.assertTrue(llamados)
        json.dumps(self.cfg)

    def test_patas_bs_no_mezclan_referencias_de_calibracion(self):
        cfg=dict(self.cfg,butterfly_habilitada=True,ventas_cubiertas=False,umbral_senal=0)
        fs=[dict(contrato=s,ticker='COP',tipo='call',strike=k,venc=self.api.venc,
            modelo_precio='bs',modelo_confiable=True,evaluable_paquete=True,lado='MANTENER',
            arbol=v,modelo_cotizacion_mas_antigua=self.api.now.isoformat(),margen_modelo_precio=0,
            modelo_vol='smile_cruzada_por_strike',version_modelo='BS_smile_cruzada_v1',
            grupo_validacion=g,F=105) for s,k,v,g in zip(self.api.symbols,[100,105,110],[5,3,2],[0,1,0])]
        self.assertEqual(b.detectar_bs(self.api.rows(),fs,cfg,self.api.now),[])
        self.assertEqual(cfg['diagnostico_paquetes_bs']['descartes']['referencias de calibracion distintas'],2)
        for f in fs:f['grupo_validacion']=0
        ps=b.detectar_bs(self.api.rows(),fs,cfg,self.api.now)
        self.assertTrue(ps)
        self.assertEqual(ps[0]['referencia_calibracion']['version_modelo'],'BS_smile_cruzada_v1')
        fs[-1]['F']=106
        self.assertEqual(b.detectar_bs(self.api.rows(),fs,cfg,self.api.now),[])

    def test_desactivar_butterfly_no_desactiva_verticales_independientes(self):
        cfg=dict(self.cfg,butterfly_habilitada=False,verticales_arbitraje=True)
        ps=b.detectar(self.api.rows(),cfg,self.api.now)
        self.assertTrue(ps)
        self.assertTrue(all(p['estructura']=='vertical' for p in ps))
        cfg['verticales_arbitraje']=False
        self.assertEqual(b.detectar(self.api.rows(),cfg,self.api.now),[])


if __name__=='__main__':unittest.main()
