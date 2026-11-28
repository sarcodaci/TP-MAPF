"""Recotizar primero evita metadatos de paquetes que dejaron de tener ventaja."""
from datetime import datetime,timedelta
from pathlib import Path
import sys
from threading import Barrier,Lock,get_ident
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'08_Paper_trading/_api'),str(ROOT/'pruebas')]
import butterfly as b
from test_butterfly import Fake


class ConsultasPaquetesTests(unittest.TestCase):
    def setUp(self):
        self.api=Fake();self.c=b.configuracion({});self.calls=[]
        self.p=b.detectar(self.api.rows(),{},self.api.now)[0]
        self.original=self.api.request
        def request(path,*args,**kwargs):
            self.calls.append(path)
            return self.original(path,*args,**kwargs)
        self.api.request=request

    def cotizar(self):
        return b.cotizar(self.api,self.p,'indicative',self.c,self.api.now)

    def contratos(self):
        return [p for p in self.calls if p.startswith('/v2/options/contracts/')]

    def test_oportunidad_desaparecida_no_consulta_metadatos(self):
        self.api.quotes[self.api.symbols[1]].update(bp=.6,ap=.62)
        self.assertIsNone(self.cotizar())
        self.assertEqual(self.calls,['/v1beta1/options/quotes/latest'])
        self.assertEqual(self.contratos(),[])
        self.assertFalse(self.api.posts)

    def test_oportunidad_valida_verifica_todos_los_contratos(self):
        result=self.cotizar()
        self.assertEqual(result['symbols'],self.p['symbols'])
        self.assertEqual(result['limite'],self.p['limite'])
        self.assertEqual(self.contratos(),['/v2/options/contracts/'+s for s in self.p['symbols']])
        self.assertFalse(self.api.posts)

    def test_contrato_no_estandar_sigue_bloqueado(self):
        original=self.api.request
        def request(path,*args,**kwargs):
            result=original(path,*args,**kwargs)
            if path.startswith('/v2/options/contracts/'):
                result['size']='10'
            return result
        self.api.request=request
        with self.assertRaisesRegex(ValueError,'no estandar'):
            self.cotizar()
        self.assertFalse(self.api.posts)

    def test_quote_antigua_no_consulta_metadatos(self):
        self.api.quotes[self.api.symbols[0]]['t']=(self.api.now-timedelta(seconds=61)).isoformat()
        with self.assertRaisesRegex(ValueError,'antigua'):
            self.cotizar()
        self.assertEqual(self.contratos(),[])

    def test_quote_ausente_no_consulta_metadatos(self):
        self.api.quotes.pop(self.api.symbols[0])
        with self.assertRaises(KeyError):
            self.cotizar()
        self.assertEqual(self.contratos(),[])

    def test_demora_de_metadatos_no_admite_quote_vencida(self):
        class Reloj(datetime):
            actual=self.api.now
            @classmethod
            def now(cls,tz=None):return cls.actual
        original=self.api.request
        def request(path,*args,**kwargs):
            result=original(path,*args,**kwargs)
            if path.startswith('/v2/options/contracts/'):
                Reloj.actual=self.api.now+timedelta(seconds=61)
            return result
        self.api.request=request
        with patch.object(b,'datetime',Reloj),self.assertRaisesRegex(ValueError,'antigua'):
            self.cotizar()
        self.assertEqual(len(self.contratos()),3)
        self.assertFalse(self.api.posts)

    def comprobar_concurrencia(self,hilos,esperados):
        self.c['cfg']['hilos_datos']=hilos
        barrera=Barrier(esperados,timeout=3)
        lock=Lock();entradas=0;activos=0;maximo=0;threads=set()
        original=self.api.request
        def request(path,*args,**kwargs):
            nonlocal entradas,activos,maximo
            if not path.startswith('/v2/options/contracts/'):
                return original(path,*args,**kwargs)
            with lock:
                indice=entradas;entradas+=1;activos+=1
                maximo=max(maximo,activos);threads.add(get_ident())
            try:
                # Las primeras consultas deben coincidir: no depende de sleeps
                # ni de que el equipo termine una llamada en un tiempo dado.
                if indice<esperados:barrera.wait()
                return original(path,*args,**kwargs)
            finally:
                with lock:activos-=1
        self.api.request=request
        validados=[]
        original_oi=b.validar_open_interest
        def validar(contract,*args,**kwargs):
            validados.append(contract['symbol'])
            return original_oi(contract,*args,**kwargs)
        with patch.object(b,'validar_open_interest',validar):
            actual=self.cotizar()
        self.assertIsNotNone(actual)
        self.assertEqual(maximo,esperados)
        self.assertEqual(entradas,len(self.p['symbols']))
        self.assertEqual(validados,self.p['symbols'])
        self.assertNotIn(get_ident(),threads)
        self.assertFalse(self.api.posts)

    def test_tres_patas_consultan_en_paralelo_y_validan_en_orden(self):
        self.comprobar_concurrencia(4,3)

    def test_respeta_los_dos_hilos_configurados(self):
        self.comprobar_concurrencia(2,2)


if __name__=='__main__':unittest.main()
