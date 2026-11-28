from pathlib import Path
from unittest.mock import patch
import tempfile
import unittest
import json
import pandas as pd
import ibt_mapf as m
import comparar_backtests as comparar
import alpaca_parte2 as adaptador
import test_validacion_temporal as datos_validacion


class ComparacionTests(unittest.TestCase):
    def test_dos_modelos_misma_muestra_y_circuito(self):
        # Las observaciones y fills son sintéticos; la prueba verifica el flujo
        # completo, no sustituye un resultado financiero con historia de mercado.
        helper=datos_validacion.ValidacionTests()
        partes=[]
        for dia in range(1,11):
            fechas=[f'2026-09-{dia:02}T14:{minuto:02}:00Z' for minuto in (0,5,10)]
            p=helper.panel((1.05,.95,.50),fechas)
            p['underlying']='X'; p['underlying_bid']=99.99; p['underlying_ask']=100.01; p['dividendo_intervalo']=0.
            partes.append(p)
        panel=pd.concat(partes,ignore_index=True)
        vistos=[]
        def procesar(ticker,cfg,verbose=False):
            vistos.append(cfg['modelo_precio'])
            return dict(fuente_r='T-bill historico',confiable=True,motivo_calidad='')
        def filas(res,cfg):
            return [dict(contrato='X',ticker='X',lado='COMPRAR',arbol=1.5,ask=1.05,edge=.4,
                margen_numerico=.01,delta_ibt=.5,modelo_confiable=True,replica_ejercicio=False)]
        def plan(*args,**kwargs):
            return pd.DataFrame([dict(contrato='X',ticker='X',operar=True,accion='COMPRAR',arbol=1.5,
                contratos=1,stop_loss=.7,cerrar_antes_de='2026-10-01',delta_ibt=.5)])
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(m,'cargar_panel_validacion',return_value=panel),patch.object(m,'procesar',side_effect=procesar),\
                 patch.object(adaptador,'elegir_vencimiento',return_value='2026-12-18'),patch.object(adaptador,'filas_modelo',side_effect=filas),\
                 patch.object(m,'plan_operativo',side_effect=plan),patch.object(m,'aplicar_tope_cartera',side_effect=lambda p,c:p),\
                 patch.dict(comparar.parte2.CONFIG,tickers=['X'],tipos_opcion_cobertura=['call','put']):
                out=comparar.ejecutar(salida=tmp)
            estado=json.loads((out/'estado.json').read_text())
            self.assertEqual(estado['estado'],'completado')
            self.assertEqual(set(estado['modelos']),{'bs','ibt'})
            self.assertEqual(vistos,['bs']*10+['ibt']*10)
            for modelo in ('bs','ibt'):
                d=Path(estado['modelos'][modelo]['carpeta'])
                self.assertTrue((d/'parametros_congelados.json').is_file())
                self.assertEqual(json.loads((d/'comparacion.json').read_text())['OOS']['compras'],3)

    def test_stop_no_se_afloja_respecto_del_plan(self):
        p=datos_validacion.ValidacionTests().panel((1.05,.95,.65))
        plan=dict(contrato='X',operar=True,accion='COMPRAR',arbol=1.5,contratos=1,stop_loss=.7,cerrar_antes_de='2026-10-01')
        metrics,events,_=m.simular_validacion(p,{p.snapshot_timestamp.iloc[0]:[plan]},dict(m.CONFIG,capital_paper=10000),m.VALIDACION)
        self.assertEqual(metrics['cerradas'],1)
        self.assertIn('venta_simulada',events.evento.to_list())


if __name__=='__main__': unittest.main()
