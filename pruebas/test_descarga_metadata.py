"""ppind solo desde metadata GET; cache diario y fallback sin tocar precios."""
from contextlib import redirect_stdout
from datetime import datetime,timezone,timedelta
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import get_ident
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import descargar_datos as datos
from supervision_ciclo import ErrorSupervision
from test_descarga_sincronia import BrokerSimulado,RelojFijo,NOW,CFG,CONTRATO


class MetadataTests(unittest.TestCase):
    def consultar(self,api,ref=NOW,tickers=('COP','DVN'),revisar=None):
        return datos._ppind_para_paper(api,tickers,'2026-10-14','2026-12-18',ref,revisar)

    def test_paginas_y_cache_diario_sin_ppind_inferido(self):
        prueba=self;llamadas=[];revisiones=[];principal=get_ident()
        class Cliente:
            def request(self,path,params):
                llamadas.append((path,dict(params)))
                prueba.assertEqual(path,'/v2/options/contracts')
                prueba.assertEqual(params['underlying_symbols'],'COP,DVN')
                prueba.assertEqual(params['status'],'active')
                prueba.assertEqual(params['limit'],10000)
                if not params.get('page_token'):
                    return {'option_contracts':[{'symbol':'A','ppind':True},{'symbol':'B','ppind':False},
                        {'symbol':'C','ppind':'true'},{'symbol':'D','ppind':1}], 'next_page_token':'otra'}
                return {'option_contracts':[{'symbol':'E'},{'symbol':'F','ppind':None}]}
        api=Cliente();ppind,audit=self.consultar(api,revisar=lambda:revisiones.append(get_ident()))
        self.assertEqual(ppind,{'A':True,'B':False})
        self.assertTrue(audit['completa']);self.assertFalse(audit['cache'])
        self.assertEqual(audit['ppind_observados'],2);self.assertEqual(audit['paginas'],2)
        again,cached=self.consultar(api)
        self.assertEqual(again,ppind);self.assertTrue(cached['cache']);self.assertEqual(len(llamadas),2)
        self.assertEqual(set(revisiones),{principal})
        self.assertNotIn('page_token',llamadas[0][1]);self.assertEqual(llamadas[1][1]['page_token'],'otra')

    def test_dia_de_nueva_york_no_se_invalida_a_medianoche_utc(self):
        class Cliente:
            calls=0
            def request(self,*args):self.calls+=1;return {'option_contracts':[]}
        api=Cliente();ref=datetime(2026,10,14,23,59,tzinfo=timezone.utc)
        self.consultar(api,ref);_,cached=self.consultar(api,ref+timedelta(minutes=2))
        self.assertTrue(cached['cache']);self.assertEqual(api.calls,1)
        _,nuevo=self.consultar(api,ref+timedelta(hours=5))
        self.assertFalse(nuevo['cache']);self.assertEqual(api.calls,2)

    def test_falla_metadata_cachea_fallback_sin_inventar_ppind(self):
        class Cliente:
            calls=0
            def request(self,*args):
                self.calls+=1;raise HTTPError('https://broker.invalid',403,'sin permiso',None,None)
        api=Cliente();ppind,audit=self.consultar(api)
        self.assertEqual(ppind,{})
        self.assertFalse(audit['completa']);self.assertIn('403',audit['error'])
        self.consultar(api);self.assertEqual(api.calls,1)

    def test_metadata_invalida_no_se_convierte_en_booleano(self):
        class Cliente:
            def request(self,*args):return None
        ppind,audit=self.consultar(Cliente())
        self.assertEqual(ppind,{});self.assertIn('ausente o invalida',audit['error'])

    def test_error_supervision_no_se_oculta_como_fallback(self):
        class Cliente:
            def request(self,*args):raise AssertionError('No se debe consultar')
        def revisar():raise ErrorSupervision('seguimiento fallido')
        with self.assertRaisesRegex(ErrorSupervision,'seguimiento fallido'):
            self.consultar(Cliente(),revisar=revisar)

    def test_token_repetido_conserva_metadata_observada_y_no_reintenta_en_cada_ciclo(self):
        class Cliente:
            calls=0
            def request(self,*args):
                self.calls+=1;return {'option_contracts':[{'symbol':'A','ppind':False}],
                                     'next_page_token':'repetido'}
        api=Cliente();ppind,audit=self.consultar(api)
        self.assertEqual(ppind,{'A':False});self.assertFalse(audit['completa'])
        self.assertIn('Token repetido',audit['error']);self.consultar(api)
        self.assertEqual(api.calls,2)


class MetadataIntegracionTests(unittest.TestCase):
    def test_snapshot_recibe_booleano_y_segunda_descarga_no_reconsulta_metadata(self):
        class Cliente(BrokerSimulado):
            consultas_metadata=0
            def request(self,path,params=None,**kwargs):
                if path=='/v2/options/contracts':
                    self.consultas_metadata+=1
                    return {'option_contracts':[{'symbol':CONTRATO,'ppind':True}]}
                return super().request(path,params,**kwargs)
        self.descargar(Cliente(),esperado=True)

    def test_metadata_sin_permiso_no_impide_quotes_y_fallback_queda_etiquetado(self):
        class Cliente(BrokerSimulado):
            consultas_metadata=0
            def request(self,path,params=None,**kwargs):
                if path=='/v2/options/contracts':
                    self.consultas_metadata+=1;raise ConnectionError('metadata sin conexion')
                return super().request(path,params,**kwargs)
        self.descargar(Cliente(),esperado=None)

    def descargar(self,api,esperado):
        with TemporaryDirectory() as temp:
            destino=Path(temp)
            with patch.object(datos,'CARPETA',temp),patch.object(datos,'bajar_tasa'),\
                 patch.object(datos,'datetime',RelojFijo),\
                 patch.object(pd.Timestamp,'now',return_value=pd.Timestamp(NOW)),\
                 redirect_stdout(io.StringIO()):
                for _ in range(2):
                    filas=datos.descargar_para_paper(api,dict(CFG,usar_ticks_contrato=True),'indicative',destino)
            self.assertEqual(api.consultas_metadata,1)
            self.assertEqual(len(filas),1)
            self.assertIs(filas[0]['ppind'],esperado)
            self.assertEqual(filas[0]['ppind_fecha'],'2026-10-14')
            audit=json.loads((destino/'auditoria_descarga.json').read_text())['metadata_contratos']
            self.assertTrue(audit['cache'])
            self.assertEqual(audit['ppind_desconocidos'],int(esperado is None))
            if esperado is None:
                self.assertEqual(filas[0]['ppind_fuente'],'no_disponible')
                self.assertIn('metadata sin conexion',audit['error'])
            else:self.assertEqual(filas[0]['ppind_fuente'],'Alpaca /v2/options/contracts')
            snapshot=pd.read_csv(destino/'snapshot_modelo.csv')
            self.assertIn('ppind',snapshot)
            self.assertEqual(float(filas[0]['bid']),2.)
            self.assertEqual(float(filas[0]['ask']),2.2)


if __name__=='__main__':unittest.main()
