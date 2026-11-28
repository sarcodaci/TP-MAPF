"""Protocolo Heston de Alpaca, paquetes y lotes; brokers exclusivamente falsos."""
import copy
import json
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
sys.path.insert(0,str(BASE/'08_Paper_trading'/'_api'))
import butterfly as b
import cobertura
import paper_bot as bot
from comprar_alpaca import preparar
from referencia_paquetes import ReferenciasPaquetesBS
from test_butterfly import Fake
from test_replica import HedgeAPI
import test_api_validacion as entrada


class PaquetesHestonTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.reg=bot.Registro(self.root/'reg.db','test');self.addCleanup(self.reg.db.close)
        self.api=Fake()
        self.cfg=dict(modelo_precio='heston',butterfly_habilitada=True,ventas_cubiertas=False,
            liq_prof_exec=5,umbral_senal=0,permitir_entradas_modelo=True,
            freno_riesgo_activo=False,cerrar_paquetes_por_perdida=False,
            paquetes_sin_minimo=True,politica_salida_unificada=False,oi_obligatorio=False,
            butterfly_presupuesto_usd=None)
        self.senales=[dict(contrato=s,ticker='COP',tipo='call',venc=self.api.venc,strike=k,
            modelo_precio='heston',modelo_confiable=True,evaluable_paquete=True,lado='MANTENER',
            arbol=v,modelo_cotizacion_mas_antigua=self.api.now.isoformat())
            for s,k,v in zip(self.api.symbols,[100,105,110],[5,3,2])]
        self.stop=patch.object(bot,'STOP',self.root/'DETENER');self.stop.start();self.addCleanup(self.stop.stop)

    def candidatas(self):return b.detectar_bs(self.api.rows(),self.senales,self.cfg,self.api.now)

    def test_detecta_heston_identifica_modelo_y_preserva_precios(self):
        p=self.candidatas()[0]
        self.assertEqual(p['modelo_precio'],'heston')
        self.assertIn('Heston',p['etiqueta_estrategia'])
        self.assertEqual(p['valor_modelo'],p['valor_bs'])
        self.assertEqual(p['ventaja_modelo_usd'],p['ventaja_bs_usd'])
        self.assertIn('Heston',p['clasificacion'])
        bs=b.detectar_bs(self.api.rows(),[dict(f,modelo_precio='bs') for f in self.senales],dict(self.cfg,modelo_precio='bs'),self.api.now)[0]
        self.assertNotEqual(p['id'],bs['id'])

    def test_no_mezcla_una_pata_bs_con_heston(self):
        self.senales[1]['modelo_precio']='bs'
        self.assertEqual(self.candidatas(),[])

    def test_payoff_tiene_prioridad_sin_duplicar_patas_heston(self):
        h=self.candidatas()[0]
        payoff=b.detectar(self.api.rows(),self.cfg,self.api.now)[0]
        self.assertEqual(b.ordenar_candidatas([h,payoff]),[payoff])

    def test_preview_revalida_heston_sin_enviar_ni_reservar(self):
        p=self.candidatas()
        r=b.abrir(self.api,self.reg,p,self.cfg,'indicative',10000,3,False)[0]
        self.assertEqual(r['estado'],'vista_previa')
        self.assertEqual(r['busqueda'],'modelo_heston')
        self.assertEqual(r['modelo_precio'],'heston')
        self.assertFalse(self.api.posts)
        self.assertFalse(b.Libro(self.reg).ordenes())

    def test_pausa_del_modelo_alcanza_heston(self):
        ps=self.candidatas();self.cfg['permitir_entradas_modelo']=False
        r=b.abrir(self.api,self.reg,ps,self.cfg,'indicative',10000,3,True)[0]
        self.assertIn('modelo pausadas',r['motivo'])
        self.assertFalse(self.api.posts)

    def test_cambio_quote_revalida_con_heston_en_vez_de_payoff(self):
        ps=self.candidatas()
        # Este paquete sigue dentro de los limites de payoff pero pierde su
        # ventaja de convergencia al recotizar.
        self.api.quotes[self.api.symbols[0]].update(bp=8,ap=8.02)
        r=b.abrir(self.api,self.reg,ps,self.cfg,'indicative',10000,3,False)[0]
        self.assertIn('desaparecio',r['motivo'])
        self.assertFalse(self.api.posts)

    def test_margen_numerico_heston_se_suma_por_ratio_sin_cambiar_bs(self):
        for f in self.senales:f.update(margen_modelo_precio=.01,margen_numerico=.02)
        heston=self.candidatas()[0]
        bs=b.detectar_bs(self.api.rows(),[dict(f,modelo_precio='bs') for f in self.senales],
            dict(self.cfg,modelo_precio='bs'),self.api.now)[0]
        self.assertAlmostEqual(float(heston['margen_modelo_usd']),12.)
        self.assertAlmostEqual(float(bs['margen_modelo_usd']),4.)
        self.assertAlmostEqual(float(bs['ventaja_bs_usd'])-float(heston['ventaja_modelo_usd']),8.)

    def test_pendiente_heston_retira_ventaja_consumida_por_margen_numerico(self):
        p=self.candidatas()[0]
        b.abrir(self.api,self.reg,[p],self.cfg,'indicative',10000,3,True)
        cid=self.api.posts[0]['client_order_id'];resp=self.api.orders[cid]
        resp['created_at']=(self.api.now-timedelta(seconds=45)).isoformat()
        b.Libro(self.reg).actualizar(cid,resp)
        for f in self.senales:f['margen_numerico']=1.
        cfg=dict(self.cfg,reevaluar_pendientes_segundos=1,max_espera_paquete_segundos=120)
        r=b.reevaluar_pendientes(self.api,self.reg,self.senales,cfg,'indicative',False)
        self.assertEqual(r[0]['estado'],'propuesta_cancelar_paquete')
        self.assertEqual(r[0]['modelo_precio'],'heston')
        self.assertIn('Heston',r[0]['motivo'])
        self.assertEqual(len(self.api.posts),1)

    def test_referencia_heston_excluye_strikes_completos_call_y_put(self):
        rows=[]
        for k in [80,85,90,95,100,105,110,115,120,125,130]:
            for tipo in ('call','put'):
                s='COP'+self.api.venc.replace('-','')[2:]+('C' if tipo=='call' else 'P')+f'{k*1000:08}'
                rows.append(dict(contract_symbol=s,underlying='COP',expiration_date=self.api.venc,
                    option_type=tipo,strike=k,bid=1,ask=1.02,bid_size=20,ask_size=20,
                    underlying_close=105,quote_date=self.api.now.date().isoformat(),
                    quote_timestamp=self.api.now.isoformat(),underlying_timestamp=self.api.now.isoformat()))
        entrenamientos=[]
        def ajustar(g,*args):
            entrenamientos.append(g.copy())
            return dict(confiable=True,F=105,timestamp=self.api.now.isoformat(),puntos=len(g),
                rmse_precio=.2,params=dict(a=.04,b=1,sigma=.3,rho=-.5,v0=.04))
        with patch('operativa_heston._ajustar',side_effect=ajustar),patch('operativa_heston._evaluar',return_value=dict(soporte=True,precio=2)),patch('ibt_mapf.tasa_libre_riesgo',return_value=(.03,'fixture')):
            ref=ReferenciasPaquetesBS(rows,self.cfg,self.api.now)
            r=ref.valuar(self.api.symbols)
            ref.valuar(self.api.symbols)
        self.assertEqual(len(entrenamientos),1)
        self.assertFalse(set(entrenamientos[0].strike)&{100,105,110})
        self.assertEqual(set(entrenamientos[0].option_type),{'call','put'})
        self.assertEqual(r['referencia_calibracion']['modelo_precio'],'heston')
        self.assertEqual(r['referencia_calibracion']['rmse_precio_entrenamiento'],.2)

    def test_pendiente_bs_recalibra_su_modelo_aunque_corrida_use_heston(self):
        bs_cfg=dict(self.cfg,modelo_precio='bs')
        ps=b.detectar_bs(self.api.rows(),[dict(f,modelo_precio='bs') for f in self.senales],bs_cfg,self.api.now)
        p=dict(ps[0],referencia_calibracion=dict(modelo_vol='smile_excluye_paquete'))
        b.abrir(self.api,self.reg,[p],bs_cfg,'indicative',10000,3,True)
        pedido=self.api.posts[0];cid=pedido['client_order_id']
        resp=self.api.orders[cid]
        resp['created_at']=(self.api.now-timedelta(seconds=45)).isoformat()
        b.Libro(self.reg).actualizar(cid,resp)
        ruta=self.root/'snapshot.csv';pd.DataFrame(self.api.rows()).to_csv(ruta,index=False)
        cfg=dict(self.cfg,reevaluar_pendientes_segundos=1,max_espera_paquete_segundos=120,csv_snapshot=str(ruta))
        usados=[]
        class Ref:
            def __init__(self,rows,cfg,now):usados.append(cfg['modelo_precio'])
            def valuar(self,symbols):return dict(precios_bs=['0','2','0'],margenes_modelo=['0']*3,
                modelo_timestamp=self_api.now.isoformat())
        self_api=self.api
        with patch('referencia_paquetes.ReferenciasPaquetesBS',Ref):
            r=b.reevaluar_pendientes(self.api,self.reg,self.senales,cfg,'indicative',False)
        self.assertEqual(usados,['bs'])
        self.assertEqual(r[0]['modelo_precio'],'bs')
        self.assertEqual(r[0]['estado'],'propuesta_cancelar_paquete')
        self.assertEqual(len(self.api.posts),1)


class AtribucionHestonTests(unittest.TestCase):
    def test_pending_individual_conserva_modelo_propietario(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg=bot.Registro(Path(tmp)/'reg.db','test')
            try:
                now=Fake().now;cid='fer-bs-pendiente'
                reg.reservar_salida(dict(symbol='OPT',qty='1',side='buy',position_intent='buy_to_open',client_order_id=cid,limit_price='1'))
                reg.atribuir(cid,dict(modelo_precio='bs'))
                reg.actualizar(cid,dict(status='new',filled_qty='0',id='pending'))
                f=dict(contrato='OPT',ticker='COP',modelo_precio='heston',modelo_confiable=True,
                    quote_timestamp=now.isoformat(),modelo_cotizacion_mas_antigua=now.isoformat(),
                    lado='MANTENER',riesgo_aprobado=False)
                args=SimpleNamespace(configuracion={'modelo':{'reevaluar_pendientes_segundos':1}},enviar=False,feed='indicative')
                api=Mock()
                with patch.object(bot,'ahora',return_value=now+timedelta(seconds=45)):
                    self.assertEqual(bot.reevaluar_pendientes(api,reg,[f],args),[])
                    # La misma referencia puede revisar una orden cuyo modelo
                    # propietario sea Heston; solo propone, nunca cancela.
                    reg.atribuir(cid,dict(modelo_precio='heston'))
                    r=bot.reevaluar_pendientes(api,reg,[f],args)
                self.assertEqual(r[0]['estado'],'propuesta_cancelar_entrada')
                api.request.assert_not_called()
            finally:reg.db.close()

    def test_client_id_heston_es_distinto_y_valido(self):
        f=entrada.Integracion();f.setUp()
        ids=[preparar(dict(f.row,modelo_precio=m),f.contract,f.quote,f.now)[0]['client_order_id'] for m in ('bs','ibt','heston')]
        self.assertEqual(len(set(ids)),3)
        self.assertTrue(ids[-1].startswith('fer-heston-'))
        self.assertTrue(all(len(x)<=48 for x in ids))

    def test_delta_heston_del_lote_se_conserva_al_cambiar_modelo(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg=bot.Registro(Path(tmp)/'reg.db','test')
            try:
                cid='fer-heston-x'
                reg.reservar_salida(dict(symbol='OPT',qty='1',side='buy',position_intent='buy_to_open',client_order_id=cid))
                reg.atribuir(cid,dict(modelo_precio='heston',parametros_heston={'rho':-.7}))
                reg.actualizar(cid,dict(status='filled',filled_qty='1'))
                f=dict(contrato='OPT',ticker='COP',modelo_precio='bs',modelo_confiable=True,
                    quote_timestamp=Fake().now.isoformat(),delta_ibt=.9,B_ibt=-80,replica_ejercicio=False,
                    modelos_por_precio={'heston':dict(delta_ibt=.4,B_ibt=-35,replica_ejercicio=False,modelo_confiable=True)})
                cobertura.guardar_modelos(reg,[f])
                api=HedgeAPI();api.positions=[dict(symbol='OPT',qty='1')]
                r=cobertura.revisar(api,reg,{})
                self.assertEqual(r[0]['orden']['qty'],'40')
                self.assertEqual(reg.atribuciones()[cid]['parametros_heston'],{'rho':-.7})
            finally:reg.db.close()

    def test_bs_propietario_valido_persiste_si_heston_actual_no_es_confiable(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg=bot.Registro(Path(tmp)/'reg.db','test')
            try:
                cid='fer-bs-anterior'
                reg.reservar_salida(dict(symbol='OPT',qty='1',side='buy',position_intent='buy_to_open',client_order_id=cid))
                reg.atribuir(cid,dict(modelo_precio='bs'))
                reg.actualizar(cid,dict(status='filled',filled_qty='1'))
                now=Fake().now
                f=dict(contrato='OPT',ticker='COP',modelo_precio='heston',modelo_confiable=False,
                    quote_timestamp=now.isoformat(),delta_ibt=None,B_ibt=None,replica_ejercicio=False,
                    modelos_por_precio={'bs':dict(delta_ibt=.4,B_ibt=-35,replica_ejercicio=False,
                        modelo_confiable=True,modelo_cotizacion_mas_antigua=now.isoformat())})
                cobertura.guardar_modelos(reg,[f])
                self.assertEqual(reg.db.execute('SELECT count(*) FROM modelos_delta').fetchone()[0],1)
                api=HedgeAPI();api.positions=[dict(symbol='OPT',qty='1')]
                r=cobertura.revisar(api,reg,{})
                self.assertEqual(r[0]['orden']['qty'],'40')
                self.assertFalse(api.posts)
                # Una alternativa marcada confiable con delta no finita se
                # descarta y jamás hereda la confianza del otro modelo.
                f['modelos_por_precio']['bs']['delta_ibt']=float('nan')
                cobertura.guardar_modelos(reg,[f])
                self.assertEqual(reg.db.execute('SELECT count(*) FROM modelos_delta').fetchone()[0],0)
            finally:reg.db.close()


if __name__=='__main__':unittest.main()
