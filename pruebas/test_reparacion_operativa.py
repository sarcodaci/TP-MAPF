"""Regresiones de la auditoría: permisos, atribución, rutas y datos reales de esquema."""
import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch
import sys
import pandas as pd

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE/'08_Paper_trading'/'_api'))
import cobertura
import paper_bot
import ibt_mapf as modelo
import test_api_validacion as fixture_entrada
from comprar_alpaca import preparar
from test_replica import HedgeAPI


class PermisosTests(unittest.TestCase):
    def setUp(self):
        self.api=HedgeAPI()
        self.fila=dict(modelo_confiable=True,ticker='COP',delta_ibt=.5)
        self.cuenta=dict(buying_power='100000',shorting_enabled=True)
        self.config=dict(no_shorting=False)
        original=self.api.request
        def request(path,*args,**kwargs):
            if path=='/v2/account': return self.cuenta
            if path=='/v2/account/configurations': return self.config
            return original(path,*args,**kwargs)
        self.api.request=request

    def test_cuenta_sin_short_rechaza_antes_de_abrir_call(self):
        for flag in (False,None):
            self.cuenta['shorting_enabled']=flag
            with self.assertRaisesRegex(ValueError,'cuenta no tiene habilitado short'):
                cobertura.validar_entrada(self.api,self.fila,1,100,{})
        self.assertFalse(self.api.posts)

    def test_configuracion_no_shorting_y_ausente_rechazan(self):
        for flag in (True,None):
            self.config['no_shorting']=flag
            with self.assertRaisesRegex(ValueError,'no_shorting'):
                cobertura.validar_entrada(self.api,self.fila,1,100,{})

    def test_call_permitida_con_ambos_permisos(self):
        cobertura.validar_entrada(self.api,self.fila,1,100,{})

    def test_put_larga_no_requiere_short_acciones(self):
        self.cuenta['shorting_enabled']=False
        self.config['no_shorting']=True
        cobertura.validar_entrada(self.api,dict(self.fila,delta_ibt=-.5),1,100,{})

    def test_acciones_ejercicio_bloquean_entrada(self):
        self.api.positions=[dict(symbol='COP',qty='200')]
        with self.assertRaisesRegex(ValueError,'acciones existentes'):
            cobertura.validar_entrada(self.api,self.fila,1,100,{})

    def test_recomprar_hedge_short_sigue_permitido(self):
        self.cuenta['shorting_enabled']=False
        cobertura.validar_permiso_acciones(self.api,self.cuenta,0)
        cobertura.validar_permiso_acciones(self.api,self.cuenta,-20,actual=-50)

    def test_no_acumula_opciones_del_mismo_subyacente(self):
        self.api.positions=[dict(symbol='COP261218C00100000',qty='1')]
        with self.assertRaisesRegex(ValueError,'ya hay opcion o pendiente'):
            cobertura.validar_entrada(self.api,self.fila,1,100,{})


class AtribucionTests(unittest.TestCase):
    def test_identificadores_modelos_distintos_e_idempotentes(self):
        datos=fixture_entrada.Integracion(); datos.setUp()
        ids={m:preparar(dict(datos.row,modelo_precio=m),datos.contract,datos.quote,datos.now)[0]['client_order_id'] for m in ('bs','ibt')}
        self.assertNotEqual(ids['bs'],ids['ibt'])
        self.assertTrue(ids['bs'].startswith('fer-bs-'))
        self.assertTrue(all(len(cid)<=48 for cid in ids.values()))
        self.assertEqual(ids['bs'],preparar(dict(datos.row,modelo_precio='bs'),datos.contract,datos.quote,datos.now)[0]['client_order_id'])

    def test_modelo_original_no_es_reemplazado_por_modelo_nueva_corrida(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg=paper_bot.Registro(Path(tmp)/'reg.db','test')
            try:
                order=dict(symbol='OPT',qty='1',side='buy',position_intent='buy_to_open',client_order_id='fer-bs-x')
                reg.reservar_salida(order)
                reg.atribuir('fer-bs-x',dict(modelo_precio='bs',contrato='OPT'))
                reg.actualizar('fer-bs-x',dict(status='filled',filled_qty='1'))
                f=dict(contrato='OPT',ticker='COP',modelo_precio='ibt',modelo_confiable=True,
                       quote_timestamp=datetime.now(timezone.utc).isoformat(),delta_ibt=.9,B_ibt=-80,replica_ejercicio=False,
                       modelos_por_precio={'bs':dict(delta_ibt=.4,B_ibt=-35,replica_ejercicio=False,modelo_confiable=True)})
                cobertura.guardar_modelos(reg,[f])
                api=HedgeAPI(); api.positions=[dict(symbol='OPT',qty='1')]
                r=cobertura.revisar(api,reg,{})
                self.assertEqual(r[0]['orden']['qty'],'40')
                self.assertEqual(r[0]['orden']['side'],'sell')
            finally: reg.db.close()

    def test_fifo_modelos_no_incluye_lote_ya_cerrado(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg=paper_bot.Registro(Path(tmp)/'reg.db','test')
            try:
                for cid,intent,m in [('a','buy_to_open','bs'),('b','sell_to_close',None),('c','buy_to_open','ibt')]:
                    reg.reservar_salida(dict(symbol='OPT',qty='1',side='buy' if intent=='buy_to_open' else 'sell',position_intent=intent,client_order_id=cid))
                    reg.atribuir(cid,dict(modelo_precio=m))
                    reg.actualizar(cid,dict(status='filled',filled_qty='1'))
                self.assertEqual(cobertura.modelos_propietarios(reg),{'OPT':{'ibt'}})
                reg.account='otra'
                self.assertEqual(reg.atribuciones(),{})
            finally: reg.db.close()


class RutasTests(unittest.TestCase):
    def test_snapshot_en_detalle_y_formato_anterior(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for stamp,detalle in [('20260909T150000_000001Z',False),('20260910T150000_000001Z',True)]:
                carpeta=root/'08_Paper_trading'/'corridas_api'/stamp
                if detalle: carpeta=carpeta/'detalle'
                carpeta.mkdir(parents=True)
                fecha=stamp[:4]+'-'+stamp[4:6]+'-'+stamp[6:8]
                pd.DataFrame([dict(contract_symbol='X',underlying='X',expiration_date='2026-12-18',option_type='call',
                    strike=100,bid=1,ask=1.1,bid_size=5,ask_size=5,underlying_close=100,
                    quote_timestamp=fecha+'T14:59:00Z',underlying_price_date=fecha)]).to_csv(carpeta/'snapshot_modelo.csv',index=False)
                if not detalle:
                    f=pd.read_csv(carpeta/'snapshot_modelo.csv').drop(columns='underlying_price_date')
                    f['underlying_timestamp']=fecha+'T14:59:00Z'
                    f.to_csv(carpeta/'snapshot_modelo.csv',index=False)
            with patch.object(modelo,'_AQUI',str(root)):
                p=modelo.cargar_panel_validacion(modelo.VALIDACION)
            self.assertEqual(p.dia.nunique(),2)
            self.assertEqual(len(p),2)
            self.assertEqual(p.fecha_spot_derivada_timestamp.sum(),1)

    def test_legado_conserva_verificacion_de_identidad_y_api_existe(self):
        # ENVIAR_ORDENES es editable; la identidad PAPER sigue siendo obligatoria.
        import importlib.util
        spec=importlib.util.spec_from_file_location('api_identidad_test',BASE/'08_Paper_trading/api_alpaca.py')
        api=importlib.util.module_from_spec(spec);spec.loader.exec_module(api)
        for esperada in ('','otra-cuenta'):
            with self.subTest(esperada=esperada),self.assertRaises(ValueError):
                api.verificar_identidad({'id':'cuenta-autenticada'},esperada,enviar=True)
        self.assertTrue((BASE/'08_Paper_trading'/'api_alpaca.py').is_file())
        self.assertGreaterEqual(modelo.CONFIG['venc_objetivo'],'2026-12-01')


if __name__=='__main__': unittest.main()
