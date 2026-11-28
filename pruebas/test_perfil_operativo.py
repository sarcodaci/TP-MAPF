"""Perfil operativo PAPER: selección más amplia con costos y riesgo coherentes."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import ibt_mapf as base
from perfiles_paper import PERFILES,aplicar
import pandas as pd


class PerfilOperativoTests(unittest.TestCase):
    def test_no_hereda_pisos_de_paquetes_ni_retorno_fijo_de_otros_perfiles(self):
        for previo in ('revisado','activo','conservador'):
            cfg=aplicar(aplicar(base.CONFIG,previo),'operativo')
            self.assertEqual(cfg['p_be_max'],.80)
            self.assertEqual(cfg['ganancia_min_long_pct'],0.)
            self.assertEqual(cfg['paquete_edge_min_usd'],2.)
            self.assertEqual(cfg['paquete_take_profit_usd'],2.)
            self.assertEqual(cfg['ganancia_min_entrada_usd'],2.)
            self.assertEqual(cfg['liq_prof_exec'],2)
            self.assertEqual(cfg['liq_spread_exec'],.25)
            self.assertEqual(cfg['paquete_holgura_entrada_ticks'],1)
            self.assertIs(cfg['usar_ticks_contrato'],True)

    def test_volver_a_revisado_recupera_sus_umbrales(self):
        cfg=aplicar(aplicar(base.CONFIG,'operativo'),'revisado')
        for campo in ('umbral_senal','p_be_max','liq_spread_exec','liq_prof_exec',
                      'ganancia_min_entrada_usd','paquete_edge_min_usd','paquete_take_profit_usd'):
            self.assertEqual(cfg[campo],PERFILES['revisado'][campo])
        self.assertEqual(cfg['p_be_max'],.70)
        self.assertEqual(cfg['paquete_edge_min_usd'],5.)

    def test_historicos_no_heredan_holgura_de_entrada_del_operativo(self):
        for nombre in ('revisado','activo','conservador'):
            cfg=aplicar(aplicar(base.CONFIG,'operativo'),nombre)
            self.assertEqual(cfg['paquete_holgura_entrada_ticks'],0)
            self.assertIs(cfg['usar_ticks_contrato'],False)

    def test_preserva_costos_y_limites_del_sistema(self):
        antes=dict(base.CONFIG,politica_salida_unificada=True,tipos_opcion_cobertura=['put'],
                   bs_margen_modelo_min=.01,butterfly_stop_usd=50.,holgura_stop_ticks=1,
                   paquete_holgura_stop_usd=5.,stop_pct_long=.5)
        despues=aplicar(antes,'operativo')
        for campo in ('politica_salida_unificada','tipos_opcion_cobertura','bs_margen_modelo_min',
                      'butterfly_stop_usd','holgura_stop_ticks','paquete_holgura_stop_usd','stop_pct_long'):
            self.assertEqual(despues[campo],antes[campo])
        self.assertEqual(despues['comision_opcion_contrato'],.65)
        self.assertEqual(PERFILES['activo']['p_be_max'],.85)
        self.assertEqual(PERFILES['activo']['ganancia_min_long_pct'],.05)

    def test_plan_neto_viable_pasa_operativo_y_sigue_rechazado_por_revisado(self):
        # Economía de un candidato del replay: un mayor pBE habilita un plan
        # existente sin modificar el stop, el objetivo ni los costos de salida.
        fila=dict(contrato='COP261120C00160000',tipo='call',strike=160,venc='2026-11-20',
                  lado='COMPRAR',arbol=1.548,bid=1.18,ask=1.33,edge=.16,
                  margen_modelo_precio=.0333,profundidad=6,delta_ibt=.2,B_ibt=-27.8)
        cfg=dict(base.CONFIG,politica_salida_unificada=True,exigir_vida_min=False,
                 tipos_opcion_cobertura=['put'],riesgo_por_trade=None,riesgo_total_max=None,max_contratos=None)
        planes={nombre:base.plan_operativo(pd.DataFrame([fila]),'COP',aplicar(cfg,nombre))
                for nombre in ('revisado','operativo')}
        revisado,operativo=(planes[n].iloc[0] for n in ('revisado','operativo'))
        self.assertFalse(revisado.operar)
        self.assertTrue(operativo.operar)
        self.assertIn('breakeven',revisado.motivo_no)
        self.assertEqual(operativo.politica_salida,revisado.politica_salida)
        p=json.loads(operativo.politica_salida)
        self.assertLess(float(p['p_breakeven_neto']),.80)
        self.assertGreater(float(p['p_breakeven_neto']),.70)
        self.assertGreater(float(p['objetivo_neto_usd']),0)
        self.assertLessEqual(float(p['take_profit']),fila['arbol']-fila['margen_modelo_precio'])


if __name__=='__main__':unittest.main()
