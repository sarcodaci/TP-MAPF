"""Perfil activo y renovacion de paquetes: REST simulado, sin credenciales."""
from pathlib import Path
from datetime import datetime,timedelta,timezone
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
import unittest
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'08_Paper_trading/_api'))
import butterfly as b
import paper_bot as bot
import ibt_mapf_parte2 as p2
from perfiles_paper import aplicar
from riesgo import validar_open_interest
from test_butterfly import Fake


class PerfilTests(unittest.TestCase):
    def test_cli_elige_perfil_sin_activar_red(self):
        for nombre,edge,pbe in [('activo',.005,.85),('conservador',.02,.70)]:
            with self.subTest(nombre=nombre),patch('alpaca_parte2.ejecutar') as ejecutar:
                p2.cli(['--modo','paper','--perfil',nombre,'--no-enviar'])
                cfg=ejecutar.call_args.args[0]
                self.assertEqual(cfg['umbral_senal'],edge)
                self.assertEqual(cfg['p_be_max'],pbe)
                self.assertFalse(ejecutar.call_args.kwargs['enviar'])

    def test_oi_opcional_no_inventa_datos_y_no_acepta_oi_bajo_o_invalido(self):
        now=datetime.now(timezone.utc)
        self.assertFalse(validar_open_interest(dict(open_interest=None,open_interest_date=None),now,20,permitir_desconocido=True))
        self.assertFalse(validar_open_interest(dict(open_interest=200,open_interest_date=None),now,20,permitir_desconocido=True))
        for valor in (0,5,'NaN',-1):
            with self.subTest(valor=valor),self.assertRaises(ValueError):
                validar_open_interest(dict(open_interest=valor,open_interest_date=None),now,20,permitir_desconocido=True)
        with self.assertRaises(ValueError):
            validar_open_interest(dict(open_interest=None,open_interest_date=(now+timedelta(days=1)).date().isoformat()),now,20,permitir_desconocido=True)


class PaquetesActivosTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.reg=bot.Registro(Path(self.tmp.name)/'db.sqlite','test');self.addCleanup(self.reg.db.close)
        self.api=Fake();self.cfg=aplicar(dict(p2.CONFIG,feed_opciones='indicative',max_edad_modelo_segundos=1200,
            freno_riesgo_activo=False,permitir_entradas_modelo=True,
            butterfly_max_paquetes=None,butterfly_max_abiertas=None,butterfly_presupuesto_usd=None,
            cerrar_paquetes_por_perdida=False,paquetes_sin_minimo=True),'activo')
        self.senales=[dict(contrato=s,ticker='COP',tipo='call',venc=self.api.venc,strike=k,
            lado='MANTENER',modelo_precio='bs',modelo_confiable=True,evaluable_paquete=True,
            evaluable_entrada=True,arbol=v,modelo_cotizacion_mas_antigua=self.api.now.isoformat())
            for s,k,v in zip(self.api.symbols,[100,105,110],[5,3,2])]
        self.candidatas=b.detectar_bs(self.api.rows(),self.senales,self.cfg,self.api.now)
        self.deletes=[]
        original=self.api.request
        def request(path,*args,**kwargs):
            if kwargs.get('method')=='DELETE':
                self.deletes.append(path)
                for o in self.api.orders.values():
                    if path.endswith(o['id']):o.update(status='canceled')
                return None
            return original(path,*args,**kwargs)
        self.api.request=request

    def abrir(self,enviar=True):
        return b.abrir(self.api,self.reg,self.candidatas,self.cfg,'indicative',None,None,enviar)

    def pendiente_vieja(self):
        self.abrir();cid=self.api.posts[0]['client_order_id']
        r=self.api.orders[cid];r['created_at']=(self.api.now-timedelta(seconds=120)).isoformat()
        b.Libro(self.reg).actualizar(cid,r)
        self.api.quotes[self.api.symbols[1]].update(bp=.6,ap=.62)
        return cid

    def test_fecha_oi_ausente_permitida_solo_en_activo_y_anotada(self):
        original=self.api.request
        def request(path,*args,**kwargs):
            res=original(path,*args,**kwargs)
            if path.startswith('/v2/options/contracts/'):res.update(open_interest=None,open_interest_date=None)
            return res
        self.api.request=request
        resultado=self.abrir(False)
        self.assertEqual(resultado[0]['estado'],'vista_previa')
        self.assertFalse(resultado[0]['oi_verificado'])
        self.assertTrue(resultado[0]['oi_sin_verificar'])
        self.cfg=aplicar(self.cfg,'conservador')
        resultado=self.abrir(False)
        self.assertEqual(resultado[0]['estado'],'omitida')
        self.assertFalse(self.api.posts)

    def test_paquete_sin_fills_se_cancela_y_confirma_antes_de_reintentar(self):
        cid=self.pendiente_vieja()
        resultado=b.reevaluar_pendientes(self.api,self.reg,self.senales,self.cfg,'indicative',True)
        self.assertEqual(resultado[0]['estado'],'paquete_cancelado_para_reevaluar')
        self.assertEqual(len(self.deletes),1)
        self.assertEqual(self.api.orders[cid]['status'],'canceled')
        self.assertEqual(len(self.api.posts),1)
        # Cancelar no crea edge: solo se reintenta cuando la quote vuelve
        # a ofrecer un paquete economicamente admisible con el mismo stop.
        self.api.quotes[self.api.symbols[1]].update(bp=1.29,ap=1.31)
        nuevas=b.detectar_bs(self.api.rows(),self.senales,self.cfg,datetime.now(timezone.utc))
        resultado=b.abrir(self.api,self.reg,nuevas,self.cfg,'indicative',None,None,True)
        self.assertIn('Conciliacion posterior a cancelacion',resultado[0]['motivo'])
        self.assertEqual(len(self.api.posts),1)
        resultado=b.abrir(self.api,self.reg,nuevas,self.cfg,'indicative',None,None,True)
        self.assertEqual(resultado[0]['estado'],'new')
        self.assertEqual(len(self.api.posts),2)
        self.assertNotEqual(self.api.posts[1]['client_order_id'],cid)

    def test_preview_de_paquete_no_cancela(self):
        self.pendiente_vieja()
        resultado=b.reevaluar_pendientes(self.api,self.reg,self.senales,self.cfg,'indicative',False)
        self.assertEqual(resultado[0]['estado'],'propuesta_cancelar_paquete')
        self.assertFalse(self.deletes)
        self.assertEqual(len(self.api.posts),1)

    def test_parcial_y_falta_de_modelo_no_se_cancelan(self):
        self.pendiente_vieja()
        resultado=b.reevaluar_pendientes(self.api,self.reg,[],dict(self.cfg,max_espera_paquete_segundos=0),'indicative',True)
        self.assertEqual(len(resultado),1)
        self.assertEqual(resultado[0]['estado'],'revision_paquete_bloqueada')
        self.assertIn('Sin referencia actual confiable',resultado[0]['motivo'])
        self.assertFalse(self.deletes)
        self.api.fill(qty=1);b.reconciliar(self.api,b.Libro(self.reg))
        self.assertEqual(b.reevaluar_pendientes(self.api,self.reg,self.senales,self.cfg,'indicative',True),[])
        self.assertFalse(self.deletes)

    def test_fill_durante_cancelacion_de_paquete_no_se_duplica(self):
        self.pendiente_vieja();original=self.api.request
        def request(path,*args,**kwargs):
            if kwargs.get('method')=='DELETE':
                self.api.fill(qty=1)
                raise HTTPError('',422,'already filled',{},None)
            return original(path,*args,**kwargs)
        self.api.request=request
        resultado=b.reevaluar_pendientes(self.api,self.reg,self.senales,self.cfg,'indicative',True)
        self.assertEqual(resultado[0]['estado'],'paquete_ejecutado_durante_cancelacion')
        self.abrir()
        self.assertEqual(len(self.api.posts),1)


if __name__=='__main__':unittest.main()
