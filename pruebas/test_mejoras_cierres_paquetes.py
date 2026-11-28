"""Reducciones MLeg proporcionales y carreras de cancelación, sin broker real."""
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.error import HTTPError
import unittest
import sys

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE/'08_Paper_trading/_api'))
import butterfly as b
import paper_bot as bot
from test_mejoras_paquetes import Mercado


class CierresPaquetesTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.reg=bot.Registro(Path(self.tmp.name)/'journal.sqlite','test');self.addCleanup(self.reg.db.close)
        self.api=Mercado();self.cfg=dict(butterfly_max_paquetes=3,butterfly_presupuesto_usd=None,
            butterfly_max_abiertas=None,filtros_salida=True,confirmaciones_stop=2,
            salida_riesgo_parcial=True,reevaluar_cierres_segundos=30)
        self.temporal=patch('plazos_opciones.debe_cerrar',return_value=False)
        self.temporal.start();self.addCleanup(self.temporal.stop)
        ps=b.detectar(self.api.rows(),self.cfg,self.api.now)
        b.abrir(self.api,self.reg,ps,self.cfg,'indicative',None,None,True)
        self.api.fill(qty=3)
        self.middle=self.api.quotes[self.api.symbols[1]]
        self.middle.update(bp=2,ap=2.02)
        self.deletes=[]

    def revisar(self,enviar=True):
        return b.supervisar(self.api,self.reg,self.cfg,'indicative',enviar)[0]

    def preparar_cierre_obsoleto(self):
        self.revisar();self.assertEqual(len(self.api.posts),2)
        cid=self.api.posts[1]['client_order_id']
        self.api.orders[cid]['created_at']=(self.api.now-timedelta(seconds=90)).isoformat()
        b.Libro(self.reg).actualizar(cid,self.api.orders[cid])
        self.middle.update(bp=3,ap=3.02)
        return cid

    def instalar_cancelacion(self, *, carrera=False,pendiente=False):
        original=self.api.request
        def request(path,*args,**kwargs):
            if kwargs.get('method')=='DELETE':
                self.deletes.append(path)
                if carrera:
                    self.api.fill(index=1,qty=3)
                    raise HTTPError('',422,'already filled',{},None)
                order=next(o for o in self.api.orders.values() if path.endswith('/'+o['id']))
                order['status']='pending_cancel' if pendiente else 'canceled'
                return None
            return original(path,*args,**kwargs)
        self.api.request=request

    def test_reduce_unidades_completas_y_costo_remanente_no_incluye_perdida_realizada(self):
        for q in self.api.quotes.values():q.update(bs=1,**{'as':1})
        self.middle.update(bs=2,**{'as':2})  # Dos contratos de la pata central por unidad.
        first=self.revisar()
        self.assertEqual(first['cantidad_cierre'],1)
        self.assertEqual(first['remanente_previsto'],2)
        self.assertEqual([l['ratio_qty'] for l in self.api.posts[1]['legs']],['1','2','1'])
        self.revisar();self.assertEqual(len(self.api.posts),2)
        self.api.fill(index=1,qty=1)
        state=next(iter(b.reconciliar(self.api,b.Libro(self.reg)).values()))
        self.assertEqual(state['neto'],2)
        self.assertEqual(state['cash_posicion'],Decimal('108'))
        self.assertEqual(state['costos_posicion'],Decimal('5.20'))
        second=self.revisar()
        self.assertEqual(second['cantidad_cierre'],1)
        self.assertAlmostEqual(float(second['pnl_liquidacion_usd']),-310.4)
        self.assertAlmostEqual(float(second['pnl_ciclo_liquidado_usd']),-465.6)

    def test_cancelacion_confirmada_no_reenvia_hasta_revisar_fills_y_posiciones(self):
        cid=self.preparar_cierre_obsoleto();self.instalar_cancelacion()
        out=self.revisar()
        self.assertEqual(out['estado'],'cierre_cancelado_revisar_posicion')
        self.assertEqual(len(self.api.posts),2)
        self.assertEqual(len(self.deletes),1)
        out=self.revisar()
        self.assertEqual(len(self.api.posts),3)
        self.assertEqual(self.api.posts[-1]['qty'],'3')
        self.assertGreater(Decimal(self.api.posts[-1]['limit_price']),Decimal(self.api.posts[1]['limit_price']))
        self.assertNotEqual(self.api.posts[-1]['client_order_id'],cid)

    def test_fill_durante_cancelacion_no_produce_otro_cierre(self):
        self.preparar_cierre_obsoleto();self.instalar_cancelacion(carrera=True)
        out=self.revisar()
        self.assertEqual(out['estado'],'cierre_terminal_revisar_posicion')
        self.assertEqual(self.revisar()['estado'],'sin_posicion')
        self.assertEqual(len(self.api.posts),2)

    def test_cancelacion_incierta_conserva_bloqueo_sin_duplicar_delete_ni_post(self):
        self.preparar_cierre_obsoleto();self.instalar_cancelacion(pendiente=True)
        self.revisar();out=self.revisar()
        self.assertEqual(out['estado'],'cancelacion_cierre_paquete_pendiente')
        self.assertEqual(len(self.deletes),1)
        self.assertEqual(len(self.api.posts),2)

    def test_preview_no_cancela_ni_genera_orden_nueva(self):
        self.preparar_cierre_obsoleto();self.instalar_cancelacion()
        out=self.revisar(False)
        self.assertEqual(out['estado'],'propuesta_cancelar_cierre_paquete')
        self.assertFalse(self.deletes)
        self.assertEqual(len(self.api.posts),2)


if __name__=='__main__':unittest.main()
