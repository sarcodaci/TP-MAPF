import sys
import unittest
from pathlib import Path
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
import ibt_mapf as m

class ValidacionTests(unittest.TestCase):
    def panel(self, asks=(1.05,.95,.90), days=None):
        timestamps=pd.date_range('2026-09-01T14:00:00Z',periods=len(asks),freq='5min') if days is None else pd.to_datetime(days,utc=True)
        return pd.DataFrame([dict(snapshot_timestamp=t, quote_timestamp=t, dia=t.strftime('%Y-%m-%d'),quote_date=t.strftime('%Y-%m-%d'),contract_symbol='X',bid=a-.05,ask=a,ask_size=10,bid_size=10) for t,a in zip(timestamps,asks)])
    def run_sim(self,panel):
        plan=dict(contrato='X',operar=True,accion='COMPRAR',arbol=1.5,contratos=1,stop_loss=.7,cerrar_antes_de='2026-10-01')
        return m.simular_validacion(panel,{panel.snapshot_timestamp.iloc[0]:[plan]},dict(m.CONFIG,capital_paper=10000,riesgo_total_max=.5),m.VALIDACION)
    def test_no_fill_con_misma_quote(self):
        metrics,events,_=self.run_sim(self.panel((1.05,)))
        self.assertEqual(metrics['compras'],0)
        self.assertEqual(metrics['propuestas'],1)
    def test_fill_posterior_y_costos_sin_venta_inventada(self):
        metrics,events,_=self.run_sim(self.panel())
        self.assertEqual(metrics['compras'],1)
        self.assertEqual(metrics['cerradas'],0)
        self.assertEqual(metrics['abiertas'],1)
        self.assertAlmostEqual(metrics['pnl_neto_marcado'],-21.30)
    def test_quote_repetida_no_ejecuta(self):
        p=self.panel()
        p['quote_timestamp']=p.quote_timestamp.iloc[0]
        metrics,_,_=self.run_sim(p)
        self.assertEqual(metrics['compras'],0)
    def test_day_no_se_llena_dia_siguiente(self):
        p=self.panel((1.05,.95),['2026-09-01T14:00Z','2026-09-02T14:00Z'])
        metrics,events,_=self.run_sim(p)
        self.assertEqual(metrics['compras'],0)
        self.assertIn('expirada_DAY',events.evento.tolist())
    def test_depth_insuficiente(self):
        p=self.panel();p['ask_size']=0
        metrics,_,_=self.run_sim(p)
        self.assertEqual(metrics['compras'],0)
    def test_corte_por_dia_sin_overlap(self):
        p=pd.DataFrame({'dia':[f'2026-09-{i:02}' for i in range(1,11) for _ in range(2)]})
        train,test=m.separar_validacion(p,.7,10)
        self.assertEqual(len(train),14)
        self.assertLess(train.dia.max(),test.dia.min())
    def test_pocas_fechas_bloquea(self):
        with self.assertRaises(ValueError):m.separar_validacion(self.panel(),.7,10)



class OrquestacionTests(unittest.TestCase):
    def test_oos_se_procesa_despues_de_congelar(self):
        import tempfile
        import json
        from unittest.mock import patch
        frames=[]
        helper=ValidacionTests()
        for day in range(1,11):
            dates=[f'2026-09-{day:02}T14:{minute:02}:00Z' for minute in (0,5,10)]
            frames.append(helper.panel((1.05,.95,.50), dates))
        panel=pd.concat(frames,ignore_index=True)
        seen=[]
        with tempfile.TemporaryDirectory() as tmp:
            opts=dict(m.VALIDACION,salida=tmp)
            def procesar(ticker,cfg,verbose=False):
                day=pd.read_csv(cfg['csv_snapshot']).dia.iloc[0]
                seen.append(day)
                if day >= '2026-09-08':
                    self.assertEqual(len(list(Path(tmp).glob('*/parametros_congelados.json'))),1)
                return dict(fuente_r='T-bill historico',confiable=True,motivo_calidad='',senales=pd.DataFrame([dict(lado='COMPRAR',edge=.2)]))
            def plan(*args,**kwargs):
                return pd.DataFrame([dict(contrato='X',operar=True,accion='COMPRAR',arbol=1.5,contratos=1,stop_loss=.7,cerrar_antes_de='2026-10-01')])
            with patch.object(m,'cargar_panel_validacion',return_value=panel),patch.object(m,'procesar',side_effect=procesar),patch.object(m,'plan_operativo',side_effect=plan),patch.object(m,'aplicar_tope_cartera',side_effect=lambda p,c:p):
                out=m.ejecutar_validacion(dict(m.CONFIG,tickers=['X'],capital_paper=10000,riesgo_total_max=.5),opts)
            estado=json.loads((out/'estado.json').read_text())
            self.assertEqual(estado['estado'],'simulacion_completada')
            result=json.loads((out/'comparacion.json').read_text())
            self.assertEqual(result['IS']['compras'],7)
            self.assertEqual(result['OOS']['compras'],3)
            self.assertEqual(seen,sorted(set(seen)))

if __name__=='__main__':unittest.main()
