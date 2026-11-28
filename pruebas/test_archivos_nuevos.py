import importlib.util
from pathlib import Path
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
import tempfile
import unittest
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
def cargar(nombre):
    spec=importlib.util.spec_from_file_location(nombre,ROOT/(nombre+'.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module
modelo=cargar('ibt_mapf')
datos=cargar('descargar_datos')

class NuevosArchivos(unittest.TestCase):
    def test_probabilidades_conservan_forward_tras_overrides(self):
        import numpy as np
        f=lambda t:150*np.exp(.04*t)
        v=lambda k,t:max(.1,min(1.5,.3-np.log(k/f(t))))
        b=modelo.construir_ibt(150,f,.04,.1,8,v,modelo.CONFIG)
        self.assertGreater(b['overrides'],0)
        for i,q in enumerate(b['q']):
            esperado=b['S'][i]*f((i+1)*b['dt'])/f(i*b['dt'])
            obtenido=(1-q)*b['S'][i+1][:-1]+q*b['S'][i+1][1:]
            np.testing.assert_allclose(obtenido,esperado,rtol=1e-12,atol=1e-12)

    def test_butterfly_precio_ejecutable_y_ratio_central(self):
        df=pd.DataFrame([dict(option_type='call',liq_exec=True,viol_alguna=False,
            underlying='X',expiration_date='2026-10-16',strike=k,contract_symbol=str(k),
            days_to_expiry=20,ask=ask,bid=bid,ask_size=8,bid_size=5)
            for k,ask,bid in [(90,12,11),(100,5,4),(110,1,.5)]])
        r=modelo.buscar_butterflies(df).iloc[0]
        self.assertEqual(r['debito'],5)
        self.assertEqual(r['perdida_max_usd'],500)
        self.assertEqual(r['ganancia_max_usd'],500)
        self.assertEqual(r['paquetes_profundidad'],2)
        self.assertEqual(r['breakeven_inferior'],95)
        self.assertEqual(r['breakeven_superior'],105)

    def test_credenciales_ventana_prioritaria_sobre_alias_guardado(self):
        headers,origen,_=datos._elegir_par([
            ('ventana',{'ALPACA_API_KEY':'nueva','ALPACA_SECRET_KEY':'secret-nuevo'}),
            ('registro',{'ALPACA_PAPER_API_KEY':'vieja','ALPACA_PAPER_SECRET_KEY':'secret-viejo'})])
        self.assertEqual(origen,'ventana')
        self.assertEqual(headers['APCA-API-KEY-ID'],'nueva')
        self.assertEqual(headers['APCA-API-SECRET-KEY'],'secret-nuevo')

    def test_par_incompleto_no_mezcla_ni_reutiliza_guardado(self):
        for incompleto in ({'ALPACA_PAPER_API_KEY':'nueva'},
                           {'ALPACA_API_KEY':'nueva','APCA_API_SECRET_KEY':'otro'}):
            with self.assertRaisesRegex(RuntimeError,'Par incompleto'):
                datos._elegir_par([('ventana',incompleto),
                    ('registro',{'ALPACA_PAPER_API_KEY':'vieja','ALPACA_PAPER_SECRET_KEY':'viejo'})])

    def test_crr_del_modelo_recibido(self):
        self.assertTrue(modelo.test_unitario(verbose=False))

    def test_calidad_no_acepta_nan(self):
        ok,_=modelo.evaluar_calidad({'pct_override':0,'err_forward_max':float('nan')})
        self.assertFalse(ok)

    def test_callbacks_respetan_plan_y_tope_global(self):
        now=datetime.now(timezone.utc)
        rows=[{'underlying':tk,'quote_timestamp':now.isoformat()} for tk in ['COP','MPC']]
        def procesar(ticker,cfg):
            signal={'contrato':ticker,'lado':'COMPRAR','edge':.2}
            plan={'contrato':ticker,'operar':True,'contratos':1,'riesgo_$':4000,
                  'edge':.2,'motivo_no':'','stop_loss':.7,'cerrar_antes_de':'2026-10-12'}
            return {'tabla_N':pd.DataFrame({'N':[10]}),'df':pd.DataFrame({'dato':[1]}),
                    'confiable':True,'motivo_calidad':'','r':.04,'fuente_r':'prueba',
                    'senales':pd.DataFrame([signal]),'plan':pd.DataFrame([plan])}
        with tempfile.TemporaryDirectory() as tmp,patch.object(modelo,'procesar',side_effect=procesar):
            found=modelo.recalibrar_para_paper(rows,dict(modelo.CONFIG,tickers=['COP','MPC'],
                capital_paper=100000,riesgo_total_max=.06),Path(tmp))
        self.assertEqual(sum(s['riesgo_aprobado'] for s in found),1)
        self.assertEqual(found[0]['stop_loss_plan'],.7)

    def test_descarga_usa_limpieza_recibida_y_volumen_diario(self):
        now=datetime.now(timezone.utc);sym='COP'+(now+timedelta(days=10)).strftime('%y%m%d')+'C00145000'
        class Fake:
            def request(self,path,params=None,**kw):
                if '/stocks/' in path:return {'trades':{'COP':{'p':145,'t':now.isoformat()}}}
                if path.endswith('/bars'):return {'bars':{sym:[{'t':now.isoformat(),'v':12}]}}
                return {'snapshots':{sym:{'latestQuote':{'bp':1,'ap':1.1,'bs':6,'as':8,'t':now.isoformat()}}}}
        with tempfile.TemporaryDirectory() as tmp,patch.object(datos,'bajar_tasa'):
            result=datos.descargar_para_paper(Fake(),dict(modelo.CONFIG,tickers=['COP']),'indicative',Path(tmp))
        self.assertEqual(result[0]['daily_volume'],12)
        self.assertEqual(result[0]['source_feed'],'Alpaca indicative')
        self.assertEqual(result[0]['underlying_close'],145)
