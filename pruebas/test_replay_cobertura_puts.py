"""Replay: calls sin acciones, puts cubiertas y neteo correcto por ticker."""
from pathlib import Path
import sys
import unittest
import pandas as pd

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
import ibt_mapf as m
import test_validacion_temporal as fixtures


class ReplayCoberturaPutsTests(unittest.TestCase):
    def test_call_conserva_pnl_opcion_sin_acciones_y_sin_exigir_delta_posterior(self):
        panel=fixtures.ValidacionTests().panel()
        panel['contract_symbol']='COP261218C00100000'
        panel['underlying']='COP'
        panel['underlying_bid']=99.99;panel['underlying_ask']=100.01
        panel['dividendo_intervalo']=0.
        plan=dict(contrato='COP261218C00100000',ticker='COP',tipo='call',operar=True,
            accion='COMPRAR',arbol=1.5,contratos=1,stop_loss=.7,
            cerrar_antes_de='2026-10-01',delta_ibt=.5)
        cfg=dict(m.CONFIG,capital_paper=10000,riesgo_total_max=.5,
                 tipos_opcion_cobertura=['put'])
        metrics,events,curve=m.simular_validacion(panel,{panel.snapshot_timestamp.iloc[0]:[plan]},
            cfg,dict(m.VALIDACION,cubrir_delta=True))
        self.assertEqual(metrics['compras'],1)
        self.assertEqual(metrics['pnl_neto_marcado'],metrics['pnl_sin_cobertura'])
        self.assertEqual(metrics['costos_carry_y_acciones'],0.)
        self.assertEqual(curve.acciones_negociadas.tolist(),[0.,0.,0.])
        self.assertEqual(curve.valor_acciones.tolist(),[0.,0.,0.])
        self.assertEqual(metrics['tipos_opcion_cobertura'],['put'])

    def mixed(self):
        times=pd.date_range('2026-09-01T14:00Z',periods=4,freq='5min')
        call='COP261218C00100000';put='COP261218P00100000'
        panel=pd.DataFrame([dict(snapshot_timestamp=t,dia=t.strftime('%Y-%m-%d'),
            underlying='COP',underlying_bid=99.99,underlying_ask=100.01,dividendo_intervalo=0.,
            contract_symbol=s) for t in times for s in (call,put)])
        plans={times[0]:[dict(contrato=call,ticker='COP',tipo='call',delta_ibt=.6),
                         dict(contrato=put,ticker='COP',tipo='put',delta_ibt=-.4)],
               times[2]:[dict(contrato=call,ticker='COP',tipo='call',delta_ibt=.7),
                         dict(contrato=put,ticker='COP',tipo='put',delta_ibt=-.2)]}
        events=pd.DataFrame([dict(fecha=str(times[1]),contrato=s,evento='compra_simulada',cantidad=1)
            for s in (call,put)]+[dict(fecha=str(times[3]),contrato=put,evento='venta_simulada',cantidad=1)])
        curve=pd.DataFrame([dict(fecha=str(t),patrimonio=10000.,caja_opciones=10000.) for t in times])
        metrics=dict(pnl_neto_marcado=0.,pnl_realizado=0.)
        return panel,plans,events,curve,metrics

    def test_call_y_put_mismo_ticker_solo_put_aporta_objetivo_y_se_desarma_al_cerrar(self):
        args=self.mixed()
        cfg=dict(m.CONFIG,tipos_opcion_cobertura=['put'])
        metrics,curve=m.evaluar_cobertura_historica(*args,m.VALIDACION,cfg=cfg)
        self.assertEqual(curve.acciones_negociadas.tolist(),[0.,40.,20.,20.])
        self.assertAlmostEqual(curve.valor_acciones.iloc[1],40*99.99)
        self.assertAlmostEqual(curve.valor_acciones.iloc[2],20*99.99)
        self.assertEqual(curve.valor_acciones.iloc[-1],0.)
        self.assertAlmostEqual(metrics['costos_carry_y_acciones'],80*m.VALIDACION['comision_accion'])
        self.assertLess(metrics['pnl_neto_marcado'],0.)

    def test_caller_legacy_sin_cfg_conserva_ambos_tipos(self):
        args=self.mixed()
        metrics,curve=m.evaluar_cobertura_historica(*args,m.VALIDACION)
        self.assertEqual(metrics['tipos_opcion_cobertura'],['call','put'])
        # Call +0.6 y put -0.4: objetivo -20, no +40 del selector puts.
        self.assertAlmostEqual(curve.valor_acciones.iloc[1],-20*100.01)

    def test_call_excluida_no_necesita_delta_del_dia_pero_put_si(self):
        panel,plans,events,curve,metrics=self.mixed()
        for ps in plans.values():
            for p in ps:
                if p['tipo']=='call':p.pop('delta_ibt')
        m.evaluar_cobertura_historica(panel,plans,events,curve,metrics,m.VALIDACION,
            cfg=dict(m.CONFIG,tipos_opcion_cobertura=['put']))
        for ps in plans.values():
            for p in ps:
                if p['tipo']=='put':p.pop('delta_ibt')
        with self.assertRaisesRegex(ValueError,'Falta delta'):
            m.evaluar_cobertura_historica(panel,plans,events,curve,metrics,m.VALIDACION,
                cfg=dict(m.CONFIG,tipos_opcion_cobertura=['put']))


if __name__=='__main__':unittest.main()
