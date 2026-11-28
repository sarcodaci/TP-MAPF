"""Pausas acotadas tras cierres propios, con SQLite temporal y REST simulado."""
import copy
import sys
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
sys.path.insert(0,str(BASE/'08_Paper_trading/_api'))
import butterfly as b
import paper_bot as bot
from reentradas import validar_reentrada
from test_butterfly import Fake


class ReentradasTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'db.sqlite'
        self.reg=bot.Registro(self.path,'cuenta-A')
        self.addCleanup(self.reg.db.close)
        self.ahora=datetime(2026,10,30,15,tzinfo=timezone.utc)
        self.cfg=dict(pausa_reentrada_segundos=60)
        self.simbolo='COP261120C00150000'

    def cierre(self,*,cantidad='1',fecha=None,estado='filled',cid='cierre-1'):
        orden=dict(symbol=self.simbolo,qty='2',side='sell',position_intent='sell_to_close',client_order_id=cid)
        self.reg.reservar_salida(orden)
        respuesta=dict(status=estado,filled_qty=cantidad)
        if fecha is not None:
            respuesta['filled_at']=fecha.isoformat()
        self.reg.actualizar(cid,respuesta)

    def validar(self,*,ahora=None,simbolos=None,registro=None,cfg=None):
        validar_reentrada(registro or self.reg,simbolos or [self.simbolo],self.cfg if cfg is None else cfg,
                          ahora or self.ahora)

    def test_fill_fechado_bloquea_solo_hasta_fin_de_pausa(self):
        self.cierre(fecha=self.ahora-timedelta(seconds=10))
        with self.assertRaisesRegex(ValueError,'esperar 50s'):
            self.validar()
        self.validar(ahora=self.ahora+timedelta(seconds=50))
        self.validar(simbolos=['EOG261120C00150000'])

    def test_fill_sin_fecha_persiste_primera_observacion_tras_reinicio(self):
        self.cierre()
        with self.assertRaisesRegex(ValueError,'esperar 60s'):
            self.validar()
        otro=bot.Registro(self.path,'cuenta-A')
        try:
            with self.assertRaisesRegex(ValueError,'esperar 30s'):
                self.validar(ahora=self.ahora+timedelta(seconds=30),registro=otro)
            self.validar(ahora=self.ahora+timedelta(seconds=60),registro=otro)
            self.validar(ahora=self.ahora+timedelta(seconds=90),registro=otro)
        finally:
            otro.db.close()

    def test_fill_parcial_adicional_inicia_pausa_solo_para_nueva_cantidad(self):
        self.cierre(cantidad='1',estado='partially_filled')
        with self.assertRaises(ValueError):
            self.validar()
        self.reg.actualizar('cierre-1',dict(status='filled',filled_qty='2'))
        with self.assertRaisesRegex(ValueError,'esperar 60s'):
            self.validar(ahora=self.ahora+timedelta(seconds=30))
        with self.assertRaisesRegex(ValueError,'esperar 30s'):
            self.validar(ahora=self.ahora+timedelta(seconds=60))
        self.validar(ahora=self.ahora+timedelta(seconds=90))

    def test_rechazos_cancelaciones_y_aperturas_sin_cierre_no_activan_pausa(self):
        for estado in ('rejected','canceled','expired'):
            self.cierre(cantidad='0',estado=estado,cid='cierre-'+estado)
        orden=dict(symbol=self.simbolo,qty='1',side='buy',position_intent='buy_to_open',client_order_id='apertura')
        self.reg.reservar(orden,Decimal(100),None,None)
        self.reg.actualizar('apertura',dict(status='filled',filled_qty='1',filled_avg_price='1'))
        self.validar()

    def test_pausa_aislada_por_cuenta(self):
        self.cierre()
        with self.assertRaises(ValueError):
            self.validar()
        otra=bot.Registro(self.path,'cuenta-B')
        try:
            self.validar(registro=otra)
        finally:
            otra.db.close()

    def test_pausa_ausente_no_cambia_comportamiento_anterior(self):
        self.cierre()
        self.validar(cfg={})
        self.assertIsNone(self.reg.db.execute("SELECT name FROM sqlite_master WHERE name='reentradas_cierres'").fetchone())

    def test_cierre_paquete_protege_todas_sus_patas_para_entradas_individuales(self):
        api=Fake()
        p=b.detectar(api.rows(),{},api.now)[0]
        libro=b.Libro(self.reg)
        apertura=b.payload(p,1,p['limite'],'apertura','apertura-bf')
        libro.registrar(p,apertura,'apertura',self.ahora)
        cierre=b.payload(p,1,'0.01','cierre','cierre-bf')
        libro.registrar(p,cierre,'cierre',self.ahora)
        libro.actualizar('cierre-bf',dict(status='filled',filled_qty='1',filled_at=self.ahora.isoformat()))
        for simbolo in p['symbols']:
            with self.subTest(simbolo=simbolo),self.assertRaisesRegex(ValueError,'Pausa de reentrada'):
                self.validar(simbolos=[simbolo])
        self.validar(simbolos=p['symbols'],ahora=self.ahora+timedelta(seconds=60))

    def test_entrada_individual_aplica_pausa_antes_de_pedir_contrato_o_enviar(self):
        self.cierre(fecha=self.ahora)
        api=Fake()
        args=SimpleNamespace(configuracion={'modelo':self.cfg},presupuesto=None,max_ordenes=None,
                             feed='indicative',cantidad=1,enviar=True)
        fila=dict(lado='COMPRAR',edge=.1,contrato=self.simbolo)
        with patch.object(bot,'ahora',return_value=self.ahora),patch.object(bot,'STOP',Path(self.tmp.name)/'STOP'):
            salida=bot.enviar_candidatas(api,self.reg,[fila],args)
        self.assertEqual(salida[0]['estado'],'omitida')
        self.assertIn('Pausa de reentrada',salida[0]['motivo'])
        self.assertFalse(api.posts)

    def test_paquete_cerrado_no_se_reabre_inmediatamente(self):
        api=Fake()
        originales=copy.deepcopy(api.quotes)
        candidatas=b.detectar(api.rows(),{},api.now)
        cfg=dict(butterfly_max_paquetes=1)
        b.abrir(api,self.reg,candidatas,cfg,'indicative',None,None,True)
        api.fill()
        api.quotes[api.symbols[1]].update(bp=.8,ap=.82)
        self.assertTrue(b.supervisar(api,self.reg,cfg,'indicative',True)[0]['enviado'])
        api.fill(index=1)
        api.quotes=originales
        salida=b.abrir(api,self.reg,candidatas,dict(cfg,**self.cfg),'indicative',None,None,True)
        self.assertEqual(salida[0]['estado'],'omitida')
        self.assertIn('Pausa de reentrada',salida[0]['motivo'])
        self.assertEqual(len(api.posts),2)

    def test_cierre_individual_tambien_impide_reabrir_en_un_paquete(self):
        api=Fake()
        self.simbolo=api.symbols[0]
        self.cierre(fecha=api.now)
        candidatas=b.detectar(api.rows(),{},api.now)
        salida=b.abrir(api,self.reg,candidatas,self.cfg,'indicative',None,None,True)
        self.assertEqual(salida[0]['estado'],'omitida')
        self.assertIn('Pausa de reentrada',salida[0]['motivo'])
        self.assertFalse(api.posts)


if __name__=='__main__':
    unittest.main()
