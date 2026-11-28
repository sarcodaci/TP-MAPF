"""Ticks confirmados: selección, ejecución y salida conservan la misma economía."""
from datetime import timedelta
from decimal import Decimal
import json
from pathlib import Path
import sys
import unittest

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE), str(BASE/'08_Paper_trading/_api')]
import pandas as pd
import ibt_mapf as base
import paper_bot as bot
from comprar_alpaca import preparar
from perfiles_paper import aplicar
from politica_salida import tick_opcion, limite_opcion, construir_politica_long, evaluar_politica_long
import test_mejoras_politica_salida as fixtures
import test_validacion_temporal as validacion


class TicksPoliticaTests(unittest.TestCase):
    def cfg(self):
        return aplicar(dict(base.CONFIG, politica_salida_unificada=True,
                            exigir_vida_min=False, limite_ejecutable=True), 'operativo')

    def fila(self, ppind):
        return dict(contrato='COP261120C00160000', tipo='call', strike=160, venc='2026-11-20',
                    lado='COMPRAR', bid=1.18, ask=1.33, arbol=1.467,
                    margen_modelo_precio=.0318578, edge=.103, profundidad=6, ppind=ppind)

    def test_penny_confirmado_y_fallback_de_incrementos(self):
        self.assertEqual(tick_opcion('1.33', True), Decimal('.01'))
        self.assertEqual(tick_opcion('3.01', True), Decimal('.05'))
        self.assertEqual(limite_opcion('1.331', comprar=True, ppind=True), Decimal('1.34'))
        self.assertEqual(limite_opcion('3.019', ppind=True), Decimal('3.00'))
        for desconocido in (None, False, 'true', 1):
            self.assertEqual(limite_opcion('1.33', comprar=True, ppind=desconocido), Decimal('1.35'))
            self.assertEqual(tick_opcion('3.01', desconocido), Decimal('.10'))

    def test_plan_real_viable_con_penny_no_inventa_el_indicador(self):
        planes = {ppind:base.plan_operativo(pd.DataFrame([self.fila(ppind)]), 'COP', self.cfg()).iloc[0]
                  for ppind in (True, False, None)}
        self.assertTrue(planes[True]['operar'])
        self.assertFalse(planes[False]['operar'])
        self.assertFalse(planes[None]['operar'])
        politica=json.loads(planes[True]['politica_salida'])
        self.assertIs(politica['ppind'], True)
        self.assertLessEqual(Decimal(politica['take_profit']), Decimal('1.467')-Decimal('.0318578'))
        self.assertLessEqual(Decimal(politica['p_breakeven_neto']), Decimal('.80'))
        self.assertGreaterEqual(Decimal(politica['objetivo_neto_usd']), Decimal(2))
        self.assertEqual(evaluar_politica_long('1.33', politica['take_profit'], politica)['motivo'], 'beneficio_neto')

    def test_ejecutor_usa_metadato_del_contrato_recotizado(self):
        ahora=bot.ahora()
        venc=(ahora+timedelta(days=20)).date().isoformat()
        simbolo='COP'+venc.replace('-','')[2:]+'C00160000'
        fila=dict(self.fila(True), contrato=simbolo,venc=venc,source_feed='Alpaca indicative',
                  modelo_cotizacion_mas_antigua=ahora.isoformat(), quote_timestamp=ahora.isoformat(),
                  modelo_fecha=ahora.date().isoformat(), modelo_confiable=True, modelo_precio='bs',
                  viol_estatica=False, margen_numerico=0.)
        contrato=dict(symbol=simbolo,type='call',strike_price='160',expiration_date=venc,
                      tradable=True,status='active',size=100)
        quote=dict(bp='1.18',ap='1.33',bs=6,**{'as':6},t=ahora.isoformat())
        for ppind,precio in ((True,'1.33'),(False,'1.35'),(None,'1.35')):
            with self.subTest(ppind=ppind):
                orden,_=preparar(fila,dict(contrato,ppind=ppind),quote,ahora,1,'indicative',self.cfg())
                self.assertEqual(Decimal(orden['limit_price']),Decimal(precio))

    def test_monitor_recupera_tick_verificado_al_evaluar_objetivo_persistido(self):
        helper=fixtures.MonitorV2Tests()
        helper.setUp()
        self.addCleanup(helper.tearDown)
        helper.cfg['usar_ticks_contrato']=True
        helper.reg.guardar_politica('entry',dict(version=2,stop_loss='.5',take_profit='1.24',
            objetivo_neto_usd='22.70',comision_por_lado='.65',multiplicador='100',tp_habilitado=True,ppind=True))
        helper.quote.update(bp='1.24',ap='1.25')
        original=helper.api.request
        def request(path,*args,**kwargs):
            resultado=original(path,*args,**kwargs)
            return dict(resultado,ppind=True) if path.startswith('/v2/options/contracts/') else resultado
        helper.api.request=request
        resultado=helper.run_monitor(False)[0]
        self.assertEqual(resultado['motivo_cierre'],'beneficio_neto')
        self.assertEqual(Decimal(resultado['pnl_limite_usd']),Decimal('45.40'))
        self.assertFalse(helper.api.posts)

    def test_configuracion_desactivada_no_usa_ticks_penny_de_una_fila(self):
        cfg=dict(self.cfg(),usar_ticks_contrato=False,ppind=True)
        with self.assertRaisesRegex(ValueError,'convergencia'):
            construir_politica_long('1.35','1.18','1.33','1.467',dict(cfg,margen_modelo_precio=.0318578))

    def test_replay_recotiza_con_el_margen_del_plan_y_no_inventa_ventaja(self):
        cfg=self.cfg()
        fila=dict(self.fila(True),bid=1.30)
        plan=base.plan_operativo(pd.DataFrame([fila]),'COP',cfg).iloc[0].to_dict()
        self.assertTrue(plan['operar'])
        self.assertEqual(plan['margen_modelo_precio'],fila['margen_modelo_precio'])
        panel=validacion.ValidacionTests().panel((1.40,),['2026-11-02T20:00:00Z'])
        panel['contract_symbol']=plan['contrato']
        panel['bid']=1.38
        ts=panel.snapshot_timestamp.iloc[0]
        correcto,_,_=base.simular_validacion(panel,{ts:[plan]},cfg,base.VALIDACION)
        sin_margen,_,_=base.simular_validacion(panel,{ts:[dict(plan,margen_modelo_precio=0)]},cfg,base.VALIDACION)
        self.assertEqual(correcto['propuestas'],0)
        self.assertEqual(sin_margen['propuestas'],1)


if __name__=='__main__':
    unittest.main()
