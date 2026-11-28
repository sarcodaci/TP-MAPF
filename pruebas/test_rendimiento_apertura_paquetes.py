"""Aperturas: descartar garantias imposibles antes de consultar cotizaciones."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'08_Paper_trading/_api'),str(ROOT/'pruebas')]
import butterfly as b
import paper_bot as bot
from test_butterfly import Fake


class AperturaRapidaTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.reg=bot.Registro(Path(self.tmp.name)/'registro.sqlite','prueba')
        self.addCleanup(self.reg.db.close)
        self.api=Fake();self.calls=[];self.bp='100000'
        self.cfg=dict(butterfly_presupuesto_usd=None,butterfly_max_abiertas=None,
                      butterfly_max_paquetes=1)
        self.candidatas=b.detectar(self.api.rows(),self.cfg,self.api.now)
        original=self.api.request
        def request(path,*args,**kwargs):
            self.calls.append(path)
            result=original(path,*args,**kwargs)
            if path=='/v2/account':result['options_buying_power']=self.bp
            return result
        self.api.request=request

    def abrir(self,**kwargs):
        return b.abrir(self.api,self.reg,self.candidatas,self.cfg,'indicative',None,None,False,**kwargs)

    def consultas_precio_contrato(self):
        return [p for p in self.calls if p.startswith('/v2/options/contracts/') or
                p=='/v1beta1/options/quotes/latest']

    def test_garantia_no_alcanza_no_consulta_precios_ni_contratos(self):
        # Ancho5 exige al menos USD505.20 por unidad, conocidos sin recotizar.
        self.bp='505.19'
        result=self.abrir()
        self.assertEqual(result[0]['estado'],'omitida')
        self.assertIn('Presupuesto',result[0]['motivo'])
        self.assertEqual(self.consultas_precio_contrato(),[])
        self.assertFalse(self.api.posts)

    def test_frontera_suficiente_conserva_todas_las_validaciones(self):
        self.bp='505.20'
        result=self.abrir()
        self.assertEqual(result[0]['estado'],'vista_previa')
        self.assertEqual(result[0]['orden']['qty'],'1')
        self.assertEqual(result[0]['orden']['order_class'],'mleg')
        self.assertEqual(result[0]['garantia_reservada_usd'],'505.20')
        self.assertEqual(len(self.consultas_precio_contrato()),4)
        self.assertFalse(self.api.posts)

    def test_callback_supervisa_sin_alterar_orden_aprobada(self):
        self.bp='505.20'
        before=self.abrir()[0]
        revisar=Mock()
        after=self.abrir(revisar=revisar)[0]
        self.assertGreaterEqual(revisar.call_count,5)
        expected=deepcopy(before['orden']);actual=deepcopy(after['orden'])
        expected.pop('client_order_id');actual.pop('client_order_id')
        self.assertEqual(actual,expected)
        self.assertEqual(before['garantia_reservada_usd'],after['garantia_reservada_usd'])

    def test_riesgo_recotizado_mayor_sigue_bloqueando(self):
        self.bp='505.20'
        candidate=dict(self.candidatas[0],perdida_maxima_usd='10000',paquetes_profundidad=20)
        with patch.object(b,'cotizar',return_value=candidate) as cotizar:
            result=self.abrir()
        cotizar.assert_called_once()
        self.assertEqual(result[0]['estado'],'omitida')
        self.assertIn('Presupuesto',result[0]['motivo'])
        self.assertFalse(self.api.posts)


if __name__=='__main__':unittest.main()
