"""Pruebas de los tres ejecutores con freno real y brokers exclusivamente falsos."""
import copy
import json
import sys
import unittest
from decimal import Decimal as D
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '08_Paper_trading' / '_api'))
import freno_riesgo as freno
import paper_bot as bot
import ventas_garantizadas as ventas
import butterfly as butterfly
import test_api_bot as long_helpers
import test_ventas_garantizadas as short_helpers
import test_butterfly as package_helpers


def completar_cuenta(api):
    original = api.request
    def request(path, *args, **kwargs):
        value = original(path, *args, **kwargs)
        if path == '/v2/account':
            return dict(value, equity='100000', last_equity='100000')
        if path == '/v1beta1/options/quotes/latest':
            for q in value['quotes'].values():
                q.setdefault('bs', 10)
        return value
    api.request = request


class LongIntegrationTests(unittest.TestCase):
    def setUp(self):
        long_helpers.PaperTests.setUp(self)
        self.addCleanup(lambda: long_helpers.PaperTests.tearDown(self))
        self.addCleanup(patch.stopall)
        patch.object(freno, 'PAUSA', self.path / 'PAUSAR_ENTRADAS').start()
        patch.object(bot, 'STOP', self.path / 'DETENER').start()
        self.row.update(ticker='COP', source_feed='Alpaca opra', riesgo_aprobado=True, cantidad_plan=1)
        self.args.feed = 'opra'
        self.args.configuracion = dict(modelo=dict(freno_riesgo_activo=True, stop_pct_long=.5,
            liq_spread_exec=.25, liq_prof_exec=2), paper=dict(min_open_interest=0))
        completar_cuenta(self.api)

    def ejecutar(self, rows=None):
        return bot.enviar_candidatas(self.api, self.reg, rows or [self.row], self.args)

    def test_long_preview_usa_freno_y_reserva_riesgo_no_stop(self):
        self.args.enviar = False
        r = self.ejecutar()[0]
        self.assertEqual(r['estado'], 'vista_previa')
        self.assertEqual(D(r['perdida_maxima_usd']), D('36.30'))
        self.assertEqual(self.args.riesgo_reservado_preview_usd, D('36.30'))
        self.assertEqual(D(self.args.riesgo_reservado_ticker_preview_usd['COP']), D('36.30'))
        self.assertFalse(self.api.posts)

    def test_long_indicative_y_modelo_pausado_no_envian(self):
        self.args.feed = 'indicative'
        self.row['source_feed'] = 'Alpaca indicative'
        self.assertIn('OPRA', self.ejecutar()[0]['motivo'])
        self.args.configuracion['modelo']['permitir_entradas_modelo'] = False
        self.assertIn('modelo pausadas', self.ejecutar()[0]['motivo'])
        self.assertFalse(self.api.posts)
        self.assertFalse(self.reg.filas())

    def test_quote_exacta_queda_en_decision_y_atribucion(self):
        r = self.ejecutar()[0]
        self.assertEqual(r['estado'], 'new')
        self.assertEqual(r['quote_ejecucion']['bp'], '.33')
        self.assertEqual(r['quote_ejecucion']['ap'], '.38')
        cid = r['orden']['client_order_id']
        self.assertEqual(self.reg.atribuciones()[cid]['quote_ejecucion'], r['quote_ejecucion'])
        self.assertEqual(self.reg.atribuciones()[cid]['freno_riesgo'], r['freno_riesgo'])

    def test_pausa_que_aparece_despues_de_reservar_impide_post(self):
        original = self.reg.atribuir
        def atribuir(cid, fila):
            original(cid, fila)
            freno.PAUSA.touch()
        self.reg.atribuir = atribuir
        r = self.ejecutar()[0]
        self.assertEqual(r['estado'], 'omitida')
        self.assertFalse(self.api.posts)
        self.assertEqual(self.reg.filas()[0]['estado'], 'rejected')
        self.assertEqual(json.loads(self.reg.filas()[0]['respuesta'])['filled_qty'], '0')

    def test_reservas_preview_impiden_exceso_en_segunda_senal(self):
        self.args.enviar = False
        self.args.max_ordenes = None
        self.args.presupuesto = None
        self.args.configuracion['modelo']['riesgo_total_max_pct'] = '.0005'
        segunda = dict(self.row, ticker='VLO', contrato=self.row['contrato'].replace('COP', 'VLO'))
        results = self.ejecutar([self.row, segunda])
        self.assertEqual([r['estado'] for r in results], ['vista_previa', 'omitida'])
        self.assertIn('agregada', results[1]['motivo'])

    def test_guard_lento_no_permita_enviar_quote_ya_vencida(self):
        original = freno.validar_apertura
        instante = bot.ahora()
        def validar(*a, **k):
            r = original(*a, **k)
            patch.object(bot, 'ahora', return_value=instante + timedelta(seconds=70)).start()
            return r
        with patch.object(freno, 'validar_apertura', validar):
            r = self.ejecutar()[0]
        self.assertIn('Quote de entrada antigua', r['motivo'])
        self.assertFalse(self.api.posts)
        self.assertFalse(self.reg.filas())

    def test_perdida_diaria_bloquea_antes_de_reservar(self):
        original = self.api.request
        def request(path, *a, **k):
            r = original(path, *a, **k)
            return dict(r, equity='98000') if path == '/v2/account' else r
        self.api.request = request
        self.assertIn('pérdida diaria', self.ejecutar()[0]['motivo'])
        self.assertFalse(self.api.posts)
        self.assertFalse(self.reg.filas())


class ShortIntegrationTests(unittest.TestCase):
    def setUp(self):
        short_helpers.VentasTests.setUp(self)
        self.addCleanup(patch.stopall)
        patch.object(freno, 'PAUSA', Path(self.temp.name) / 'PAUSAR_ENTRADAS').start()
        self.cfg.update(freno_riesgo_activo=True, riesgo_max_entrada_pct='.2',
                        riesgo_total_max_pct='.4', riesgo_max_ticker_pct='.4')
        self.args.feed = 'opra'
        completar_cuenta(self.api)

    def signal(self):
        return dict(short_helpers.VentasTests.signal(self), source_feed='Alpaca opra')

    def ejecutar(self):
        return ventas.enviar(self.api, self.reg, [self.signal()], self.args)[0]

    def test_short_put_maxloss_y_snapshot_en_preview(self):
        r = self.ejecutar()
        self.assertEqual(r['estado'], 'vista_previa')
        self.assertEqual(D(r['perdida_maxima_usd']), D('9801.30'))
        self.assertEqual(r['quote_ejecucion'], self.api.quote)
        self.assertEqual(self.args.riesgo_reservado_preview_usd, D('9801.30'))

    def test_short_gate_modelo_y_limite_maxloss(self):
        self.cfg['permitir_entradas_modelo'] = False
        self.assertIn('modelo pausadas', self.ejecutar()['motivo'])
        self.cfg['permitir_entradas_modelo'] = True
        self.cfg['riesgo_max_entrada_pct'] = '.0025'
        self.assertIn('entrada', self.ejecutar()['motivo'])
        self.assertFalse(self.api.posts)

    def test_short_quote_atribuida_y_marker_ultimo_instante(self):
        self.args.enviar = True
        original = self.reg.atribuir
        def atribuir(cid, fila):
            original(cid, fila)
            freno.PAUSA.touch()
        self.reg.atribuir = atribuir
        r = self.ejecutar()
        self.assertEqual(r['estado'], 'omitida')
        self.assertFalse(self.api.posts)
        row = self.reg.filas()[0]
        self.assertEqual(row['estado'], 'rejected')
        self.assertEqual(self.reg.atribuciones()[row['client_id']]['quote_ejecucion'], self.api.quote)


class PackageIntegrationTests(unittest.TestCase):
    def setUp(self):
        package_helpers.ButterflyTests.setUp(self)
        self.addCleanup(lambda: package_helpers.ButterflyTests.tearDown(self))
        self.addCleanup(patch.stopall)
        self.stop = Path(self.tmp.name) / 'DETENER'
        patch.object(bot, 'STOP', self.stop).start()
        patch.object(freno, 'PAUSA', Path(self.tmp.name) / 'PAUSAR_ENTRADAS').start()
        self.cfg.update(freno_riesgo_activo=True, permitir_entradas_modelo=False)
        completar_cuenta(self.api)

    def abrir(self, enviar=True, revisar=None):
        return butterfly.abrir(self.api, self.reg, self.candidates, self.cfg, 'opra',
                               1000, 3, enviar, revisar=revisar)

    def test_payoff_permitido_aunque_modelo_este_pausado(self):
        r = self.abrir(False)[0]
        self.assertEqual(r['estado'], 'vista_previa')
        self.assertEqual(D(r['perdida_maxima_usd']), D('5.20'))
        self.assertIsNotNone(r['freno_riesgo'])
        self.assertFalse(self.api.posts)

    def test_bs_pausado_e_indicative_bloqueados(self):
        self.candidates[0]['modelo_precio'] = 'bs'
        self.assertIn('modelo pausadas', self.abrir()[0]['motivo'])
        self.candidates[0].pop('modelo_precio')
        r = butterfly.abrir(self.api, self.reg, self.candidates, self.cfg, 'indicative', 1000, 3, True)
        self.assertIn('OPRA', r[0]['motivo'])
        self.assertFalse(self.api.posts)

    def test_bs_pbe_nominal_sobre_65_bloquea_aunque_perfil_admita_85(self):
        self.cfg.update(permitir_entradas_modelo=True,p_be_max='.85')
        actual=dict(self.candidates[0],modelo_precio='bs',pbe_neto_nominal='.80')
        self.candidates=[actual]
        with patch.object(butterfly,'cotizar',return_value=actual):
            r=self.abrir(False)[0]
        self.assertIn('pBE',r['motivo'])
        self.assertEqual(r['estado'],'omitida')
        self.assertFalse(self.api.posts)

    def test_stop_durante_loop_bloquea_sin_guard_habilitado(self):
        self.cfg['freno_riesgo_activo'] = False
        llamadas = []
        def revisar():
            llamadas.append(1)
            if len(llamadas) == 4:
                self.stop.touch()
        r = self.abrir(revisar=revisar)[0]
        self.assertIn('Detención', r['motivo'])
        self.assertFalse(self.api.posts)

    def test_pausa_entre_registro_y_post_de_paquete_no_deja_intento_incierto(self):
        original = butterfly.Libro.registrar
        def registrar(libro, *a, **k):
            original(libro, *a, **k)
            freno.PAUSA.touch()
        with patch.object(butterfly.Libro, 'registrar', registrar):
            r=self.abrir()[0]
        self.assertEqual(r['estado'], 'rejected')
        self.assertFalse(self.api.posts)
        rows = butterfly.Libro(self.reg).ordenes()
        self.assertEqual(json.loads(rows[0]['respuesta'])['status'], 'rejected')

    def test_pausa_tras_actualizar_decision_se_reporta_omitida_sin_reserva(self):
        original=self.api.request
        relojes=[]
        def request(path,*a,**k):
            r=original(path,*a,**k)
            if path=='/v2/clock':
                relojes.append(1)
                if len(relojes)==2:freno.PAUSA.touch()
            return r
        self.api.request=request
        r=self.abrir()[0]
        self.assertEqual(r['estado'],'omitida')
        self.assertFalse(self.api.posts)
        self.assertFalse(butterfly.Libro(self.reg).ordenes())

    def test_quote_vencida_durante_persistencia_no_llega_al_post(self):
        original=butterfly.Libro.registrar
        def registrar(libro,p,*a,**k):
            original(libro,p,*a,**k)
            p['quote_timestamp']=(self.api.now-timedelta(seconds=90)).isoformat()
        with patch.object(butterfly.Libro,'registrar',registrar):
            r=self.abrir()[0]
        self.assertEqual(r['estado'],'rejected')
        self.assertIn('Quote de paquete antigua',r['motivo'])
        self.assertFalse(self.api.posts)

    def test_paquete_antiguo_stop_cero_no_se_interpreta_como_stop_inmediato(self):
        self.cfg['cerrar_paquetes_por_perdida'] = False
        self.abrir()
        self.api.fill()
        self.cfg['cerrar_paquetes_por_perdida'] = True
        s = self.api.symbols[1]
        self.api.quotes[s].update(bp=4, ap=4.02)
        r = butterfly.supervisar(self.api, self.reg, self.cfg, 'opra', False)[0]
        self.assertLess(D(r['pnl_liquidacion_usd']), 0)
        self.assertFalse(r['cierre_por_perdida_activo'])
        self.assertEqual(r['estado'], 'vigilando')


if __name__ == '__main__':
    unittest.main()
