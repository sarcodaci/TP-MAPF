"""Salidas PAPER con quotes sinteticas, costos y confirmacion persistida."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'08_Paper_trading/_api'))
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import patch
import paper_bot as bot
import butterfly as b
import test_api_stops as largos
from test_butterfly import Fake


class SalidasLongFiltradasTests(unittest.TestCase):
    def setUp(self):
        largos.StopTests.setUp(self)
        self.cfg.update(filtros_salida=True,confirmaciones_stop=2,tomar_ganancia_long=True,
                        comision_opcion_contrato=.65,ganancia_min_long_usd=2,
                        ganancia_min_long_pct=.05,max_edad_quote_salida=60,
                        liq_spread_exec=.25,liq_prof_exec=2,stop_fallback=True)
        self.quote['t']=(bot.ahora()-timedelta(seconds=3)).isoformat()
        self.temporal=patch('plazos_opciones.debe_cerrar',return_value=False)
        self.temporal.start();self.addCleanup(self.temporal.stop)

    def tearDown(self):largos.StopTests.tearDown(self)
    def revisar(self,enviar=False):return largos.StopTests.run_stop(self,enviar)

    def test_stop_exige_quotes_distintas_y_persiste_al_reiniciar(self):
        self.assertEqual(self.revisar()[0]['estado'],'stop_pendiente_confirmacion')
        self.assertEqual(self.revisar()[0]['confirmaciones'],1)
        self.reg.db.close();self.reg=bot.Registro(self.path/'ordenes.db','cuenta')
        self.assertEqual(self.revisar()[0]['confirmaciones'],1)
        self.quote['t']=(bot.ahora()-timedelta(seconds=1)).isoformat()
        self.assertEqual(self.revisar(True)[0]['estado'],'new')
        self.assertEqual(len(self.api.posts),1)

    def test_recuperacion_reinicia_confirmacion(self):
        self.revisar()
        self.quote.update(bp=.75,ap=.80,t=bot.ahora().isoformat())
        self.assertEqual(self.revisar()[0]['estado'],'vigilando')
        self.quote.update(bp=.45,ap=.50,t=bot.ahora().isoformat())
        self.assertEqual(self.revisar()[0]['confirmaciones'],1)
        self.assertFalse(self.api.posts)

    def test_quote_fuera_de_orden_no_confirma_stop(self):
        self.revisar()
        self.quote['t']=(bot.ahora()-timedelta(seconds=10)).isoformat()
        salida=self.revisar(True)[0]
        self.assertEqual(salida['estado'],'stop_pendiente_confirmacion')
        self.assertEqual(salida['confirmaciones'],1)
        self.assertFalse(self.api.posts)

    def test_quote_generada_durante_consulta_se_evalua_al_recibirla(self):
        import riesgo
        inicio=bot.ahora()
        self.quote['t']=(inicio+timedelta(seconds=1)).isoformat()
        with patch.object(riesgo.time,'monotonic',side_effect=[100.,102.]):
            salida=riesgo.supervisar(self.api,self.reg,self.cfg,'opra',inicio,False)
        self.assertEqual(salida[0]['estado'],'stop_pendiente_confirmacion')
        self.assertFalse(self.api.posts)

    def test_quote_invalida_reinicia_y_no_usa_fallback_para_stop(self):
        self.revisar()
        self.quote['t']=(bot.ahora()-timedelta(seconds=61)).isoformat()
        # Fake API no admite trades ni bars; consultar fallback fallaria.
        salida=self.revisar(True)
        self.assertEqual(salida[0]['estado'],'stop_no_evaluable')
        self.assertIn('antigua',salida[0]['motivo'])
        self.quote['t']=bot.ahora().isoformat()
        self.assertEqual(self.revisar()[0]['confirmaciones'],1)
        self.assertFalse(self.api.posts)

    def test_spread_y_profundidad_bloquean_stop(self):
        for cambios in (dict(bp=.3,ap=.8),dict(bs=1),dict(ap=.4)):
            with self.subTest(cambios=cambios):
                self.quote.update(bp=.45,ap=.50,bs=10,**{'as':10})
                self.quote.update(cambios)
                self.assertEqual(self.revisar(True)[0]['estado'],'stop_no_evaluable')
        self.assertFalse(self.api.posts)

    def test_ganancia_se_mide_al_limite_redondeado_y_neta_de_costos(self):
        self.quote.update(bp=1.099,ap=1.11)
        salida=self.revisar(True)[0]
        # El bid aparente alcanza, pero el limite a 1.05 deja solo 3.7% neto.
        self.assertEqual(salida['estado'],'vigilando')
        self.assertLess(float(salida['pnl_limite_usd']),float(salida['ganancia_minima_usd']))
        self.assertFalse(self.api.posts)
        self.quote.update(bp=1.11,ap=1.12)
        salida=self.revisar(True)[0]
        self.assertTrue(salida['enviado'])
        self.assertEqual(salida['orden']['limit_price'],'1.10')
        self.assertGreaterEqual(float(salida['pnl_limite_usd']),float(salida['ganancia_minima_usd']))

    def test_vencimiento_no_espera_confirmacion_y_admite_spread_ancho(self):
        self.quote.update(bp=.3,ap=.8)
        with patch('plazos_opciones.debe_cerrar',return_value=True):
            salida=self.revisar(True)[0]
        self.assertTrue(salida['enviado'])
        self.assertEqual(salida['orden']['position_intent'],'sell_to_close')
        self.assertEqual(len(self.api.posts),1)


class SalidasPaqueteFiltradasTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'reg.sqlite'
        self.reg=bot.Registro(self.path,'test');self.addCleanup(lambda:self.reg.db.close())
        self.api=Fake()
        self.cfg=dict(filtros_salida=True,confirmaciones_stop=2,cerrar_por_perdida=True,
                      max_edad_quote_salida=60,liq_spread_exec=.25,liq_prof_exec=2)
        candidatas=b.detectar(self.api.rows(),self.cfg,self.api.now)
        b.abrir(self.api,self.reg,candidatas,self.cfg,'indicative',1000,3,True)
        self.api.fill()
        self.quote=self.api.quotes[self.api.symbols[1]]
        self.quote.update(bp=2,ap=2.02)
        self.temporal=patch('plazos_opciones.debe_cerrar',return_value=False)
        self.temporal.start();self.addCleanup(self.temporal.stop)

    def revisar(self,enviar=False):return b.supervisar(self.api,self.reg,self.cfg,'indicative',enviar)[0]

    def test_cotizar_cierre_valida_frescura_despues_de_la_respuesta(self):
        p=b.Libro(self.reg).paquetes()[next(iter(b.Libro(self.reg).paquetes()))]
        debito,prof=b.cotizar(self.api,p,'indicative',b.configuracion(self.cfg),
                            self.api.now-timedelta(seconds=5),False)
        self.assertGreater(prof,0)

    def test_paquete_stop_confirma_dos_snapshots_y_cierra_todas_las_patas(self):
        # PnL -53.20: stop50 activo sin alcanzar emergencia55.
        self.quote.update(bp=1.49,ap=1.51)
        self.assertEqual(self.revisar()['estado'],'stop_pendiente_confirmacion')
        self.assertEqual(self.revisar()['confirmaciones'],1)
        self.reg.db.close();self.reg=bot.Registro(self.path,'test')
        self.assertEqual(self.revisar()['confirmaciones'],1)
        self.quote['t']=bot.ahora().isoformat()
        salida=self.revisar(True)
        self.assertTrue(salida['enviado'])
        self.assertEqual(len(self.api.posts),2)
        self.assertEqual([l['position_intent'] for l in self.api.posts[-1]['legs']],
                         ['sell_to_close','buy_to_close','sell_to_close'])

    def test_paquete_quote_mala_reinicia_confirmacion(self):
        self.quote.update(bp=1.49,ap=1.51)
        self.revisar()
        # Riesgo admite un spread ancho, pero nunca un bid/ask cruzado.
        self.quote.update(ap=1.40)
        self.assertEqual(self.revisar(True)['estado'],'cierre_bloqueado')
        self.quote.update(ap=1.51,t=bot.ahora().isoformat())
        self.assertEqual(self.revisar()['confirmaciones'],1)
        self.assertEqual(len(self.api.posts),1)

    def test_emergencia_con_spread_ancho_sale_atomicamente_con_quote_valida(self):
        self.quote.update(bp=2,ap=5)
        salida=self.revisar(True)
        self.assertTrue(salida['enviado'])
        self.assertEqual(salida['motivo_cierre'],'stop_paquete')
        self.assertEqual(len(self.api.posts),2)
        self.assertEqual([l['ratio_qty'] for l in self.api.posts[-1]['legs']],['1','2','1'])

    def test_beneficio_conserva_filtro_estricto_de_spread(self):
        self.quote.update(bp=.20,ap=.82)
        salida=self.revisar(True)
        self.assertEqual(salida['estado'],'cierre_bloqueado')
        self.assertIn('spread',salida['motivo'])
        self.assertEqual(len(self.api.posts),1)

    def test_paquete_toma_beneficio_neto_y_vencimiento_prioritario(self):
        self.quote.update(bp=.8,ap=.82)
        salida=self.revisar()
        self.assertEqual(salida['estado'],'beneficio_neto')
        self.assertGreater(float(salida['pnl_liquidacion_usd']),0)
        self.quote.update(bp=2,ap=5)
        with patch('plazos_opciones.debe_cerrar',return_value=True):
            salida=self.revisar()
        self.assertEqual(salida['estado'],'cierre_temporal')
        self.assertIn('orden',salida)

    def test_paquete_vencimiento_conserva_profundidad_y_frescura(self):
        with patch('plazos_opciones.debe_cerrar',return_value=True):
            self.quote['as']=1
            self.assertEqual(self.revisar(True)['estado'],'cierre_bloqueado')
            self.quote.update(**{'as':20},t=(bot.ahora()-timedelta(seconds=61)).isoformat())
            self.assertEqual(self.revisar(True)['estado'],'cierre_bloqueado')
        self.assertEqual(len(self.api.posts),1)

    def reabrir(self):
        self.cfg.update(butterfly_presupuesto_usd=None,butterfly_max_abiertas=None)
        self.quote.update(bp=1.29,ap=1.31,t=bot.ahora().isoformat())
        candidatas=b.detectar(self.api.rows(),self.cfg,bot.ahora())
        salida=b.abrir(self.api,self.reg,candidatas,self.cfg,'indicative',None,3,True)
        self.assertTrue(salida[0]['enviado'])
        self.api.fill(index=2)

    def test_ganancia_anterior_no_cierra_nueva_posicion_perdedora(self):
        self.quote.update(bp=.8,ap=.82)
        self.assertTrue(self.revisar(True)['enviado'])
        self.api.fill(index=1)
        realizado=float(self.revisar()['pnl_realizado_usd'])
        self.assertGreater(realizado,0)
        self.reabrir()
        salida=self.revisar()
        self.assertEqual(salida['estado'],'vigilando')
        self.assertAlmostEqual(float(salida['pnl_liquidacion_usd']),-13.2)
        cuenta=next(iter(b.reconciliar(self.api,b.Libro(self.reg)).values()))
        self.assertEqual(cuenta['operados'],4)
        self.assertEqual(cuenta['operados_total'],12)
        # Al quedar de nuevo flat, el informe conserva ambas ganancias.
        self.quote.update(bp=.8,ap=.82)
        self.revisar(True);self.api.fill(index=3)
        self.assertAlmostEqual(float(self.revisar()['pnl_realizado_usd']),2*realizado)

    def test_perdida_anterior_no_dispara_stop_de_nueva_posicion_ganadora(self):
        self.cfg['confirmaciones_stop']=1
        self.assertTrue(self.revisar(True)['enviado'])
        self.api.fill(index=1)
        self.assertLess(float(self.revisar()['pnl_realizado_usd']),0)
        self.reabrir()
        self.quote.update(bp=1.,ap=1.02)
        salida=self.revisar()
        self.assertEqual(salida['estado'],'beneficio_neto')
        self.assertAlmostEqual(float(salida['pnl_liquidacion_usd']),44.8)


if __name__=='__main__':unittest.main()
