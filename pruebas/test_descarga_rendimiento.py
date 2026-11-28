"""Concurrencia GET sin perder paginas ni ejecutar vigilancia desde workers."""
from pathlib import Path
from threading import Barrier, Lock, get_ident
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import descargar_datos as datos


class DescargaRendimientoTests(unittest.TestCase):
    def test_tickers_concurrentes_paginas_secuenciales_y_revision_en_principal(self):
        tickers=['COP','DVN','EQT','VLO']
        consultas={tk:{'feed':'indicative'} for tk in tickers}
        barrera=Barrier(len(tickers));lock=Lock();paginas={tk:[] for tk in tickers}
        revisiones=[];principal=get_ident()
        class Cliente:
            def request(self,path,params,data=False):
                self_tk=path.rsplit('/',1)[-1]
                pagina=params.get('page_token','primera')
                with lock:paginas[self_tk].append(pagina)
                if pagina=='primera':barrera.wait(timeout=3)
                resultado={'snapshots':{self_tk+pagina:{'pagina':pagina}}}
                if pagina=='primera':resultado['next_page_token']='segunda'
                return resultado
        fotos=datos._fotos_para_paper(Cliente(),consultas,4,
                                    lambda:revisiones.append(get_ident()))
        self.assertEqual(list(fotos),tickers)
        self.assertTrue(revisiones)
        self.assertEqual(set(revisiones),{principal})
        for tk in tickers:
            self.assertEqual(paginas[tk],['primera','segunda'])
            self.assertEqual(list(fotos[tk]),[tk+'primera',tk+'segunda'])
        self.assertEqual(consultas,{tk:{'feed':'indicative'} for tk in tickers})

    def test_contenido_identico_con_un_hilo_y_cuatro(self):
        consultas={tk:{'feed':'opra'} for tk in ['COP','DVN','EQT','VLO']}
        class Cliente:
            def request(self,path,params,data=False):
                pagina=params.get('page_token','primera')
                res={'snapshots':{path+pagina:{'valor':pagina}}}
                if pagina=='primera':res['next_page_token']='segunda'
                return res
        self.assertEqual(datos._fotos_para_paper(Cliente(),consultas,1),
                         datos._fotos_para_paper(Cliente(),consultas,4))

    def test_rechaza_token_repetido_por_ticker(self):
        class Cliente:
            def request(self,*args,**kwargs):
                return {'snapshots':{},'next_page_token':'repetido'}
        with self.assertRaisesRegex(ValueError,'Token repetido en cadena'):
            datos._fotos_para_paper(Cliente(),{'COP':{}},4)

    def test_error_get_no_se_convierte_en_cadena_parcial(self):
        class Cliente:
            def request(self,path,params,data=False):
                if path.endswith('COP'):return {'snapshots':{'dato':{}}}
                raise ConnectionError('red simulada')
        with self.assertRaisesRegex(ConnectionError,'red simulada'):
            datos._fotos_para_paper(Cliente(),{'COP':{},'DVN':{}},4)

    def test_error_supervision_interrumpe_descarga(self):
        class Cliente:
            def request(self,*args,**kwargs):return {'snapshots':{}}
        def revisar():raise RuntimeError('supervision fallida')
        with self.assertRaisesRegex(RuntimeError,'supervision fallida'):
            datos._fotos_para_paper(Cliente(),{'COP':{}},4,revisar)


if __name__=='__main__':unittest.main()
