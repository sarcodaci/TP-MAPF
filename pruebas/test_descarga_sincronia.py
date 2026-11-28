"""Timestamps intradiarios de la descarga PAPER; broker y reloj simulados."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import descargar_datos as datos


NOW = datetime(2026, 10, 14, 16, 0, tzinfo=timezone.utc)
CONTRATO = 'COP261120C00100000'
CFG = dict(tickers=['COP'], T_max=.5, moneyness_min=.5, moneyness_max=1.5)


class RelojFijo(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


class BrokerSimulado:
    def __init__(self, edad_spot=10, edad_quote=5):
        self.spot_t = (NOW - timedelta(seconds=edad_spot)).isoformat()
        self.quote_t = (NOW - timedelta(seconds=edad_quote)).isoformat()
        self.consultas = []

    def request(self, path, params=None, payload=None, data=False, method=None):
        if payload is not None or (method and method != 'GET'):
            raise AssertionError('Solo consultas simuladas; ninguna mutacion REST')
        self.consultas.append(path)
        if path == '/v2/stocks/trades/latest':
            return {'trades': {'COP': {'t': self.spot_t, 'p': 100}}}
        if path == '/v1beta1/options/snapshots/COP':
            return {'snapshots': {CONTRATO: {'latestQuote': {
                't': self.quote_t, 'bp': 2., 'ap': 2.2, 'bs': 10, 'as': 10}}}}
        if path == '/v1beta1/options/bars':
            return {'bars': {CONTRATO: [{'t': '2026-10-14T04:00:00Z', 'v': 300}]}}
        raise AssertionError(f'Consulta inesperada: {path}')


class DescargaSincroniaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.destino = Path(self.tmp.name) / 'corrida'
        self.destino.mkdir()
        self.addCleanup(patch.stopall)
        patch.object(datos, 'CARPETA', self.tmp.name).start()
        patch.object(datos, 'bajar_tasa').start()
        patch.object(datos, 'datetime', RelojFijo).start()
        self.now = patch.object(pd.Timestamp, 'now', return_value=pd.Timestamp(NOW)).start()

    def descargar(self, api, feed):
        with contextlib.redirect_stdout(io.StringIO()):
            return datos.descargar_para_paper(api, CFG, feed, self.destino)

    def test_opra_rechaza_stock_de_90_segundos_antes_de_calibrar(self):
        api = BrokerSimulado(edad_spot=90)
        with self.assertRaisesRegex(ValueError, 'subyacente viejo'):
            self.descargar(api, 'opra')
        self.assertEqual(api.consultas, ['/v2/stocks/trades/latest'])
        self.assertFalse((self.destino / 'snapshot_modelo.csv').exists())

    def test_indicative_admite_demora_acotada_y_conserva_desfase(self):
        api = BrokerSimulado(edad_spot=900, edad_quote=5)
        filas = self.descargar(api, 'indicative')
        self.assertEqual(len(filas), 1)
        self.assertEqual(filas[0]['underlying_timestamp'], api.spot_t)
        self.assertEqual(filas[0]['quote_underlying_lag_seconds'], 895.)
        self.assertEqual(filas[0]['source_feed'], 'Alpaca indicative')

    def test_opra_conserva_timestamps_y_desfase_negativo_en_archivos(self):
        api = BrokerSimulado(edad_spot=5, edad_quote=15)
        filas = self.descargar(api, 'opra')
        self.assertEqual(filas[0]['underlying_timestamp'], api.spot_t)
        self.assertEqual(filas[0]['quote_underlying_lag_seconds'], -10.)
        for nombre in ('cadena_cruda.csv', 'snapshot_modelo.csv'):
            df = pd.read_csv(self.destino / nombre)
            self.assertEqual(df.underlying_timestamp.iloc[0], api.spot_t)
            self.assertEqual(df.quote_underlying_lag_seconds.iloc[0], -10.)

    def test_revalida_edad_stock_despues_de_bajar_opciones(self):
        # Stock valido al iniciar (10s), pero vence durante la descarga (65s).
        api = BrokerSimulado(edad_spot=10, edad_quote=2)
        self.now.side_effect = [pd.Timestamp(NOW), pd.Timestamp(NOW + timedelta(seconds=55))]
        with self.assertRaisesRegex(ValueError, 'recientes/sincronizados'):
            self.descargar(api, 'opra')
        self.assertFalse((self.destino / 'snapshot_modelo.csv').exists())

    def test_quote_demasiado_antigua_se_descarta(self):
        api = BrokerSimulado(edad_spot=5, edad_quote=80)
        with self.assertRaisesRegex(ValueError, 'recientes/sincronizados'):
            self.descargar(api, 'opra')
        self.assertFalse((self.destino / 'snapshot_modelo.csv').exists())

    def test_timestamp_stock_sin_zona_se_rechaza(self):
        api = BrokerSimulado()
        api.spot_t = '2026-10-14T15:59:50'
        with self.assertRaisesRegex(ValueError, 'sin zona horaria'):
            self.descargar(api, 'opra')

    def test_todas_paginas_y_volumen_en_lotes_de_hasta_100(self):
        prueba=self
        symbols=[f'COP261120C{k*1000:08}' for k in range(1,253)]
        class Paginado(BrokerSimulado):
            def __init__(self):
                super().__init__();self.lotes=[];self.paginas=[]
            def request(self,path,params=None,**kwargs):
                if path=='/v1beta1/options/snapshots/COP':
                    prueba.assertNotIn('strike_price_gte',params)
                    prueba.assertNotIn('strike_price_lte',params)
                    prueba.assertEqual(params['expiration_date_gte'],'2026-10-14')
                    prueba.assertEqual(params['expiration_date_lte'],'2026-11-20')
                    page=int(params.get('page_token',0));self.paginas.append(page)
                    lote=symbols[page*101:(page+1)*101]
                    res={'snapshots':{s:{'latestQuote':{'t':self.quote_t,'bp':2.,'ap':2.2,'bs':10,'as':10}} for s in lote}}
                    if page<2:res['next_page_token']=str(page+1)
                    return res
                if path=='/v1beta1/options/bars':
                    lote=params['symbols'].split(',')
                    prueba.assertLessEqual(len(lote),100)
                    mitad=len(lote)//2
                    if not params.get('page_token'):
                        self.lotes.append(lote); elegidos=lote[:mitad]
                        token='resto'
                    else:elegidos=lote[mitad:];token=None
                    return {'bars':{s:[{'t':'2026-10-14T04:00:00Z','v':7}] for s in elegidos},'next_page_token':token}
                return super().request(path,params,**kwargs)
        api=Paginado()
        cfg=dict(CFG,descargar_todos_strikes=True,todos_vencimientos=True,vencimiento_maximo='2026-11-20',hilos_datos=4)
        with contextlib.redirect_stdout(io.StringIO()):
            filas=datos.descargar_para_paper(api,cfg,'indicative',self.destino)
        self.assertEqual(len(filas),252)
        self.assertEqual(api.paginas,[0,1,2])
        self.assertEqual(sorted(map(len,api.lotes)),[52,100,100])
        self.assertTrue(all(f['daily_volume']==7 for f in filas))
        auditoria=json.loads((self.destino/'auditoria_descarga.json').read_text())
        self.assertEqual(auditoria['contratos_recibidos'],252)
        self.assertEqual(auditoria['volumen_observado'],252)

    def test_volumen_ausente_no_se_inventa_a_partir_del_ultimo_trade(self):
        api=BrokerSimulado();original=api.request
        def request(path,params=None,**kwargs):
            if path=='/v1beta1/options/bars':return {'bars':{}}
            res=original(path,params,**kwargs)
            if 'snapshots' in res:
                res['snapshots'][CONTRATO]['latestTrade']={'t':api.quote_t,'s':100,'p':2.1}
            return res
        api.request=request
        filas=self.descargar(api,'indicative')
        self.assertTrue(pd.isna(filas[0]['daily_volume']))
        auditoria=json.loads((self.destino/'auditoria_descarga.json').read_text())
        self.assertEqual(auditoria['volumen_desconocido'],1)


if __name__ == '__main__':
    unittest.main()
