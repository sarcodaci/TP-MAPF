"""Pruebas funcionales offline: coherencia de reglas y carreras de cierre."""
from pathlib import Path
from datetime import timedelta
from decimal import Decimal
import json
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'08_Paper_trading/_api'))
import pandas as pd
import ibt_mapf as modelo
import paper_bot as bot
from riesgo import supervisar
from politica_salida import construir_politica_long, evaluar_politica_long
from test_api_bot import FakeAPI
import test_api_bot as fixtures_bot
import test_validacion_temporal as fixtures_validacion


class PoliticaTests(unittest.TestCase):
    def cfg(self, **changes):
        return dict(modelo.CONFIG, politica_salida_unificada=True, tomar_ganancia_long=True,
                    ganancia_min_long_usd=2, ganancia_min_long_pct=.05,
                    comision_opcion_contrato=.65, **changes)

    def test_stop_fuera_spread_y_pbe_neto_con_objetivo_ejecutable(self):
        policy = construir_politica_long(2, 1.9, 2, 3, self.cfg())
        self.assertLessEqual(Decimal(policy['stop_loss']), Decimal('1.85'))
        loss = (Decimal(2)-Decimal(policy['stop_loss']))*100+Decimal('1.30')
        gain = (Decimal(policy['take_profit'])-Decimal(2))*100-Decimal('1.30')
        self.assertEqual(Decimal(policy['p_breakeven_neto']), loss/(loss+gain))
        self.assertEqual(evaluar_politica_long(2, policy['take_profit'], policy)['motivo'], 'beneficio_neto')
        self.assertEqual(evaluar_politica_long(2, policy['stop_loss'], policy)['motivo'], 'stop_loss')

    def test_stop_cap_no_puede_quedar_dentro_spread(self):
        with self.assertRaisesRegex(ValueError, 'holgura'):
            construir_politica_long('.10', '.01', '.10', '.30', self.cfg())

    def test_objetivo_real_no_infla_pbe_con_un_tp_fuera_del_modelo(self):
        with self.assertRaisesRegex(ValueError, 'convergencia'):
            construir_politica_long(2, 1.9, 2, 2.04, self.cfg())

    def test_plan_persistible_y_replay_cierran_por_mismo_tp(self):
        cfg = self.cfg()
        fila = dict(contrato='X', tipo='call', strike=100, venc='2026-12-18',
            lado='COMPRAR', ask=2., bid=1.9, arbol=3., edge=.5, profundidad=2)
        plan = modelo.plan_operativo(pd.DataFrame([fila]), 'X', cfg).iloc[0].to_dict()
        self.assertTrue(plan['operar'])
        policy = json.loads(plan['politica_salida'])
        self.assertAlmostEqual(plan['p_breakeven'], float(policy['p_breakeven_neto']), places=3)
        panel = fixtures_validacion.ValidacionTests().panel((2., 1.95, 2.65))
        panel['bid'] = [1.9, 1.9, 2.6]
        metrics, events, _ = modelo.simular_validacion(panel,
            {panel.snapshot_timestamp.iloc[0]: [plan]}, cfg, modelo.VALIDACION)
        ventas = events[events.evento == 'venta_simulada']
        self.assertEqual(metrics['cerradas'], 1)
        self.assertEqual(ventas.motivo_cierre.iloc[0], 'beneficio_neto')
        self.assertAlmostEqual(ventas.pnl.iloc[0], float(policy['objetivo_neto_usd'])*2)

    def test_replay_reduce_riesgo_por_tamano_disponible_y_conserva_costo(self):
        cfg = self.cfg()
        fila = dict(contrato='X', tipo='call', strike=100, venc='2026-12-18',
            lado='COMPRAR', ask=2., bid=1.9, arbol=3., edge=.5, profundidad=2)
        plan = modelo.plan_operativo(pd.DataFrame([fila]), 'X', cfg).iloc[0].to_dict()
        panel = fixtures_validacion.ValidacionTests().panel((2., 1.95, .85, .85))
        panel['bid'] = [1.9, 1.9, .80, .80]
        panel['bid_size'] = [10, 10, 1, 10]
        metrics, events, _ = modelo.simular_validacion(panel,
            {panel.snapshot_timestamp.iloc[0]: [plan]}, cfg, modelo.VALIDACION)
        ventas = events[events.evento == 'venta_simulada']
        self.assertEqual(ventas.cantidad.tolist(), [1, 1])
        self.assertEqual(ventas.cierre_completo.tolist(), [False, True])
        self.assertEqual(metrics['cerradas'], 1)
        self.assertAlmostEqual(metrics['pnl_realizado'], -242.6)

    def test_preview_reserva_fondos_de_paquetes_antes_de_individuales(self):
        helper = fixtures_bot.PaperTests()
        helper.setUp()
        try:
            args = SimpleNamespace(max_ordenes=None, presupuesto=None, cantidad=None,
                feed='indicative', enviar=False, reserva_preview_usd=Decimal('9999.99'))
            decisiones = bot.enviar_candidatas(helper.api, helper.reg, [helper.row], args)
            self.assertEqual(decisiones[0]['estado'], 'omitida')
            self.assertIn('fondos', decisiones[0]['motivo'])
            self.assertFalse(helper.api.posts)
        finally:
            helper.tearDown()


class MonitorV2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)/'journal.db'
        self.reg = bot.Registro(self.path, 'cuenta')
        self.symbol = 'COP261218C00145000'
        self.now = bot.ahora()
        self.entry = dict(symbol=self.symbol, qty='2', side='buy', type='limit', limit_price='1',
            position_intent='buy_to_open', client_order_id='entry')
        self.reg.reservar(self.entry, Decimal(200), None, None)
        self.reg.actualizar('entry', dict(id='entry', status='filled', filled_qty='2', filled_avg_price='1'))
        self.api = FakeAPI()
        self.quote = dict(t=self.now.isoformat(), bp='.45', ap='.50', bs=10, **{'as': 10})
        self.positions = [dict(symbol=self.symbol, side='long', qty='2')]
        old = self.api.request
        def request(path, params=None, **kw):
            if path == '/v2/positions':
                return self.positions
            if path == '/v2/orders' and not kw.get('payload'):
                return [o for o in self.api.orders.values() if o['status'] not in bot.TERMINALES]
            if 'quotes/latest' in path:
                return {'quotes': {self.symbol: self.quote}}
            return old(path, params, **kw)
        self.api.request = request
        self.cfg = dict(stop_pct_long=.5, dias_min_venc=3, politica_salida_unificada=True,
            filtros_salida=True, confirmar_stop=2, confirmaciones_stop=2,
            max_edad_quote_salida=60, liq_prof_exec=2, liq_spread_exec=.25,
            salida_riesgo_parcial=True, stop_emergencia_pct=.10, reevaluar_cierres_segundos=30)

    def tearDown(self):
        self.reg.db.close()
        self.tmp.cleanup()

    def run_monitor(self, enviar=True, ahora=None):
        return supervisar(self.api, self.reg, self.cfg, 'opra', ahora or self.now, enviar)

    def test_riesgo_spread_ancho_y_profundidad_parcial_no_bloquean_reduccion(self):
        self.quote.update(ap='2.0', bs=1)
        result = self.run_monitor()[0]
        self.assertTrue(result['emergencia'])
        self.assertEqual(self.api.posts[0]['qty'], '1')
        self.assertEqual(result['remanente_previsto'], '1')
        detail = self.reg.db.execute('SELECT datos FROM salidas_detalle').fetchone()[0]
        self.assertEqual(json.loads(detail)['motivo'], 'stop_loss')

    def test_dos_quotes_distintas_y_recuperacion_reinicia_confirmacion(self):
        self.quote.update(bp='.49', ap='.51')
        self.assertEqual(self.run_monitor(False)[0]['estado'], 'stop_pendiente_confirmacion')
        self.assertEqual(self.run_monitor(False)[0]['confirmaciones'], 1)
        self.quote['bp'] = '.6'
        self.quote['ap'] = '.62'
        self.quote['t'] = (self.now+timedelta(seconds=1)).isoformat()
        self.assertEqual(self.run_monitor(False, self.now+timedelta(seconds=1))[0]['estado'], 'vigilando')
        self.quote.update(bp='.49', ap='.51', t=(self.now+timedelta(seconds=2)).isoformat())
        self.assertEqual(self.run_monitor(False, self.now+timedelta(seconds=2))[0]['confirmaciones'], 1)
        self.quote['t'] = (self.now+timedelta(seconds=3)).isoformat()
        self.assertIn('orden', self.run_monitor(False, self.now+timedelta(seconds=3))[0])

    def test_politica_persiste_y_tp_no_depende_de_configuracion_posterior(self):
        policy = dict(version=2, stop_loss='.5', take_profit='1.2', objetivo_neto_usd='18.7',
            comision_por_lado='.65', multiplicador='100', tp_habilitado=True)
        self.reg.guardar_politica('entry', policy)
        self.reg.db.close()
        self.reg = bot.Registro(self.path, 'cuenta')
        self.cfg.update(tomar_ganancia_long=True, ganancia_min_long_usd=0, ganancia_min_long_pct=0)
        self.quote.update(bp='1.15', ap='1.20')
        self.assertEqual(self.run_monitor(False)[0]['estado'], 'vigilando')
        self.quote.update(bp='1.20', ap='1.25')
        self.assertEqual(self.run_monitor(False)[0]['motivo_cierre'], 'beneficio_neto')

    def test_cancel_confirm_reprice_difiere_post_y_resta_fill_parcial(self):
        self.run_monitor()
        order = next(iter(self.api.orders.values()))
        order.update(created_at=(self.now-timedelta(seconds=120)).isoformat(),
                     filled_qty='1', filled_avg_price='.45')
        self.positions[0]['qty'] = '1'
        self.quote.update(bp='.30', ap='.35')
        result = self.run_monitor()[0]
        self.assertEqual(result['estado'], 'cancelada_revisar_posicion')
        self.assertEqual(len(self.api.posts), 1)
        self.assertEqual(len(self.api.deletes), 1)
        self.run_monitor()
        self.assertEqual(len(self.api.posts), 2)
        self.assertEqual(self.api.posts[-1]['qty'], '1')
        self.assertNotEqual(self.api.posts[0]['client_order_id'], self.api.posts[1]['client_order_id'])

    def test_fill_durante_cancelacion_no_reabre_short(self):
        self.run_monitor()
        order = next(iter(self.api.orders.values()))
        order['created_at'] = (self.now-timedelta(seconds=120)).isoformat()
        old = self.api.request
        def request(path, *a, **kw):
            if kw.get('method') == 'DELETE':
                order.update(status='filled', filled_qty='2', filled_avg_price='.45')
                self.positions.clear()
                return {}
            return old(path, *a, **kw)
        self.api.request = request
        self.quote.update(bp='.30', ap='.35')
        self.run_monitor()
        self.run_monitor()
        self.assertEqual(len(self.api.posts), 1)

    def test_post_incierto_reservado_bloquea_otra_salida(self):
        self.api.uncertain = True
        with self.assertRaises(TimeoutError):
            self.run_monitor()
        self.assertEqual(self.run_monitor()[0]['estado'], 'bloqueado')
        self.assertEqual(len(self.api.posts), 1)


if __name__ == '__main__':
    unittest.main()
