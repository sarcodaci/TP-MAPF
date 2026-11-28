"""Aperturas MLeg sin fills: retiro seguro y nueva conciliacion antes de reabrir."""
import copy
from datetime import timedelta
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

BASE=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(BASE),str(BASE/'08_Paper_trading/_api')]
import butterfly as b
import paper_bot as bot
from test_butterfly import Fake


class AperturasPaquetesTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.reg=bot.Registro(Path(self.tmp.name)/'journal.sqlite','test')
        self.addCleanup(self.reg.db.close)
        self.api=Fake();self.deletes=[]
        self.cfg=dict(reevaluar_pendientes_segundos=30,max_espera_paquete_segundos=120,
            butterfly_max_paquetes=3,butterfly_presupuesto_usd=None,butterfly_max_abiertas=None)
        self.ps=b.detectar(self.api.rows(),self.cfg,self.api.now)

    def abrir(self):
        return b.abrir(self.api,self.reg,self.ps,self.cfg,'indicative',None,None,True)

    def preparar(self,segundos=90):
        self.abrir();self.assertEqual(len(self.api.posts),1)
        self.cid=self.api.posts[0]['client_order_id']
        order=self.api.orders[self.cid]
        order['created_at']=(self.api.now-timedelta(seconds=segundos)).isoformat()
        b.Libro(self.reg).actualizar(self.cid,order)

    def instalar_cancelacion(self,modo='canceled'):
        original=self.api.request
        def request(path,*args,**kwargs):
            if kwargs.get('method')=='DELETE':
                self.deletes.append(path)
                if modo=='timeout':raise TimeoutError('cancelacion sin respuesta')
                if modo=='fill':
                    self.api.fill(qty=1)
                    raise HTTPError('',422,'fill durante cancelacion',{},None)
                self.api.orders[self.cid]['status']=modo
                return None
            return original(path,*args,**kwargs)
        self.api.request=request

    def revisar(self,enviar=True,detenido=False):
        return b.reevaluar_pendientes(self.api,self.reg,[],self.cfg,'indicative',enviar,detenido)

    def test_payoff_desaparecido_se_cancela_sin_necesitar_modelos_bs(self):
        self.preparar();self.instalar_cancelacion()
        self.api.quotes[self.api.symbols[1]].update(bp=.6,ap=.62)
        result=self.revisar()
        self.assertEqual(result[0]['estado'],'paquete_cancelado_para_reevaluar')
        self.assertIn('payoff',result[0]['motivo'])
        self.assertEqual(result[0]['modelo_precio'],'payoff')
        self.assertEqual(len(self.deletes),1);self.assertEqual(len(self.api.posts),1)

    def test_payoff_valido_con_mejor_credito_actual_no_se_cancela_antes_del_maximo(self):
        self.preparar();self.instalar_cancelacion()
        self.api.quotes[self.api.symbols[1]].update(bp=1.30,ap=1.32)
        self.assertEqual(self.revisar(),[])
        self.assertFalse(self.deletes)

    def test_precio_actual_menos_favorable_aun_con_edge_cancela_limite_obsoleto(self):
        self.preparar();self.instalar_cancelacion()
        self.api.quotes[self.api.symbols[1]].update(bp=1.28,ap=1.30)
        result=self.revisar()
        self.assertEqual(result[0]['estado'],'paquete_cancelado_para_reevaluar')
        self.assertIn('precio ejecutable actual',result[0]['motivo'])

    def test_menor_profundidad_retira_qty_grande_sin_desarmar_ratios(self):
        self.preparar();self.instalar_cancelacion()
        self.api.quotes[self.api.symbols[1]].update(bs=2,**{'as':2})
        result=self.revisar()
        self.assertIn('profundidad actual',result[0]['motivo'])
        self.assertEqual(result[0]['cantidad_anterior'],'3')
        self.assertEqual([l['ratio_qty'] for l in self.api.posts[0]['legs']],['1','2','1'])
        self.assertEqual(len(self.api.posts),1)

    def test_tiempo_maximo_cancela_aunque_quote_permanezca_valida(self):
        self.preparar(121);self.instalar_cancelacion()
        with patch.object(b,'cotizar',wraps=b.cotizar) as cotizar:
            result=self.revisar()
        self.assertIn('Espera maxima sin fills',result[0]['motivo'])
        self.assertEqual(result[0]['estado'],'paquete_cancelado_para_reevaluar')
        cotizar.assert_not_called();self.assertEqual(len(self.api.posts),1)

    def test_maximo_cero_permite_conservar_entrada_valida(self):
        self.preparar(3600);self.instalar_cancelacion()
        self.cfg['max_espera_paquete_segundos']=0
        self.assertEqual(self.revisar(),[]);self.assertFalse(self.deletes)

    def test_preview_y_detener_no_envian_cancelaciones(self):
        self.preparar(121);self.instalar_cancelacion()
        self.assertEqual(self.revisar(False)[0]['estado'],'propuesta_cancelar_paquete')
        self.assertEqual(self.revisar(True,True),[])
        self.assertFalse(self.deletes)

    def test_fill_previo_o_parcial_no_se_cancela(self):
        self.preparar(121);self.instalar_cancelacion()
        self.api.fill(qty=1)
        # El journal aun dice new/0; el GET nested final detecta el fill.
        result=self.revisar()
        self.assertEqual(result[0]['estado'],'conservado_por_cambio_de_estado')
        self.assertFalse(self.deletes)
        self.assertEqual(self.revisar(),[])
        self.assertEqual(len(self.api.posts),1)

    def test_fill_durante_cancelacion_bloquea_reapertura(self):
        self.preparar(121);self.instalar_cancelacion('fill')
        result=self.revisar()
        self.assertEqual(result[0]['estado'],'paquete_ejecutado_durante_cancelacion')
        self.abrir();self.abrir()
        self.assertEqual(len(self.api.posts),1)

    def test_cancelacion_pendiente_o_incierta_no_duplica_delete_ni_apertura(self):
        for modo in ('pending_cancel','timeout'):
            with self.subTest(modo=modo):
                # Instancias independientes para no compartir posiciones ni ordenes.
                otra=AperturasPaquetesTests();otra.setUp()
                try:
                    otra.preparar(121);otra.instalar_cancelacion(modo)
                    otra.revisar();otra.revisar();otra.abrir()
                    self.assertEqual(len(otra.deletes),1)
                    self.assertEqual(len(otra.api.posts),1)
                finally:otra.doCleanups()

    def test_confirmacion_cancelacion_exige_pasada_de_conciliacion_y_posiciones(self):
        self.preparar(121);self.instalar_cancelacion()
        self.revisar()
        # El marcador sobrevive una respuesta posterior sin metadatos locales.
        b.Libro(self.reg).actualizar(self.cid,copy.deepcopy(self.api.orders[self.cid]))
        row=b.Libro(self.reg).ordenes()[0]
        self.assertTrue(json.loads(row['respuesta'])['_cancelacion_apertura_revisar'])
        consultas=[];original=self.api.request
        def request(path,*args,**kwargs):
            consultas.append(path);return original(path,*args,**kwargs)
        self.api.request=request
        result=self.abrir()
        self.assertIn('Conciliacion posterior a cancelacion',result[0]['motivo'])
        self.assertIn('/v2/positions',consultas);self.assertIn('/v2/orders',consultas)
        self.assertEqual(len(self.api.posts),1)
        result=self.abrir()
        self.assertEqual(result[0]['estado'],'new')
        self.assertEqual(len(self.api.posts),2)
        self.assertNotEqual(self.api.posts[-1]['client_order_id'],self.cid)

    def test_estado_incierto_sin_id_no_se_cancela(self):
        self.preparar(121);self.instalar_cancelacion()
        b.Libro(self.reg).actualizar(self.cid,{'_intento_creado_utc':self.api.now.isoformat()})
        self.assertEqual(self.revisar(),[]);self.assertFalse(self.deletes)

    def test_get_previo_en_pending_cancel_o_replace_no_duplica_delete(self):
        self.preparar(121);self.instalar_cancelacion()
        for estado in ('pending_cancel','pending_replace'):
            with self.subTest(estado=estado):
                # La foto del journal puede seguir new cuando el GET ya indica cancelacion.
                self.api.orders[self.cid]['status']='new'
                b.Libro(self.reg).actualizar(self.cid,self.api.orders[self.cid])
                self.api.orders[self.cid]['status']=estado
                result=self.revisar()
                self.assertEqual(result[0]['estado'],'cancelacion_paquete_pendiente')
                self.assertFalse(self.deletes)

    def test_get_previo_incompleto_bloquea_cancelacion_y_apertura(self):
        self.preparar(121);self.instalar_cancelacion()
        original=self.api.request
        def request(path,*args,**kwargs):
            if path.startswith('/v2/orders/'):
                return {'id':self.api.orders[self.cid]['id']}  # Sin status verificable.
            return original(path,*args,**kwargs)
        self.api.request=request
        result=self.revisar()
        self.assertEqual(result[-1]['estado'],'revision_paquete_bloqueada')
        self.assertIn('incompleto',result[-1]['motivo'])
        self.assertFalse(self.deletes)
        self.abrir();self.assertEqual(len(self.api.posts),1)

    def test_timeout_tambien_retira_bs_sin_modelo_actual(self):
        self.preparar(121);self.instalar_cancelacion()
        libro=b.Libro(self.reg);p=libro.paquetes()[self.ps[0]['id']]
        p['modelo_precio']='bs'
        with self.reg.db:self.reg.db.execute('UPDATE bf_paquetes SET datos=?',(json.dumps(p),))
        result=self.revisar()
        self.assertEqual(result[0]['estado'],'paquete_cancelado_para_reevaluar')
        self.assertEqual(result[0]['modelo_precio'],'bs')
        self.assertEqual(len(self.deletes),1)

    def test_posicion_inesperada_impide_consumir_marca_postcancelacion(self):
        self.preparar(121);self.instalar_cancelacion();self.revisar()
        self.api.positions=[dict(symbol=self.api.symbols[0],qty='1',asset_class='us_option',avg_entry_price='1')]
        self.abrir()
        self.assertTrue(json.loads(b.Libro(self.reg).ordenes()[0]['respuesta'])['_cancelacion_apertura_revisar'])
        self.api.positions=[]
        result=self.abrir()
        self.assertIn('Conciliacion posterior a cancelacion',result[0]['motivo'])
        self.assertEqual(len(self.api.posts),1)
        self.abrir();self.assertEqual(len(self.api.posts),2)


if __name__=='__main__':unittest.main()
