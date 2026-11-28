"""Límites económicos, datos incompletos y exclusión de mutaciones del guard."""
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '08_Paper_trading' / '_api'))
import freno_riesgo as freno


CALL = 'COP261120C00135000'
PUT = 'EQT261120P00052000'
NOW = datetime(2026, 11, 5, 19, tzinfo=timezone.utc)


def posicion(symbol=CALL, qty='1', precio='1', side='long'):
    return dict(symbol=symbol, qty=qty, avg_entry_price=precio, side=side, asset_class='us_option')


class LimitesTests(unittest.TestCase):
    def evaluar(self, perdida='100', **kwargs):
        datos = dict(cuenta=dict(equity='100000', last_equity='100000'), posiciones=[],
                     cfg={}, perdida_maxima_usd=perdida, ticker='COP', feed='opra')
        datos.update(kwargs)
        return freno.evaluar_limites(**datos)

    def test_punto_de_corte_diario_usa_cierre_anterior(self):
        with self.assertRaisesRegex(ValueError, 'pérdida diaria'):
            self.evaluar(cuenta=dict(equity='99000', last_equity='100000'))
        r = self.evaluar(cuenta=dict(equity='99001', last_equity='100000'))
        self.assertEqual(D(r['limite_diario_usd']), D('1000'))

    def test_equity_incompleta_o_no_finita_falla_cerrado(self):
        for valor in (None, '', 'NaN', 'Infinity', '-1', 0, True):
            with self.subTest(valor=valor), self.assertRaises(ValueError):
                self.evaluar(cuenta=dict(equity=valor, last_equity='100000'))
        with self.assertRaises(ValueError):
            self.evaluar(cuenta=dict(equity='100000'))

    def test_cada_entrada_presupuesta_perdida_maxima_incluyendo_costos(self):
        self.assertEqual(freno.perdida_maxima_long('1', 2), D('202.60'))
        with self.assertRaisesRegex(ValueError, 'entrada'):
            self.evaluar('250.01')
        self.evaluar('250')

    def test_total_y_reservas_preview_no_permiten_sobrepasar_entre_propuestas(self):
        with self.assertRaisesRegex(ValueError, 'agregada'):
            self.evaluar('200', posiciones=[posicion('EQT261120C00052000', '8', '1')])
        with self.assertRaisesRegex(ValueError, 'agregada'):
            self.evaluar('200', cfg=dict(riesgo_reservado_preview_usd='801'))

    def test_limite_por_ticker_y_diccionario_de_reservas(self):
        with self.assertRaisesRegex(ValueError, 'COP'):
            self.evaluar('200', posiciones=[posicion(qty='3')])
        with self.assertRaisesRegex(ValueError, 'COP'):
            self.evaluar('200', cfg=dict(riesgo_reservado_ticker_preview_usd={'COP': '301'}))

    def test_reservas_por_ticker_no_desaparecen_si_el_total_es_menor(self):
        with self.assertRaisesRegex(ValueError, 'agregada'):
            self.evaluar('200', cfg=dict(riesgo_reservado_preview_usd='1',
                                       riesgo_reservado_ticker_preview_usd={'EQT': '801'}))

    def test_opra_requerido_y_override_debe_ser_booleano_explicito(self):
        for cfg in ({}, {'permitir_entradas_indicative': 'true'}):
            with self.assertRaisesRegex(ValueError, 'OPRA'):
                self.evaluar(feed='indicative', cfg=cfg)
        self.evaluar(feed='indicative', cfg={'permitir_entradas_indicative': True})

    def test_pbe_cap_no_se_confunde_con_probabilidad_estimada(self):
        with self.assertRaisesRegex(ValueError, 'pBE'):
            self.evaluar(p_breakeven='.80')
        self.evaluar(p_breakeven='.65')

    def test_limites_invalidos_no_desactivan_control(self):
        for clave in ('riesgo_max_entrada_pct', 'riesgo_total_max_pct', 'riesgo_max_ticker_pct', 'limite_perdida_diaria_pct'):
            for valor in (None, 0, 1, 'NaN'):
                with self.subTest(clave=clave, valor=valor), self.assertRaises(ValueError):
                    self.evaluar(cfg={clave: valor})


class PayoffTests(unittest.TestCase):
    def test_ganancia_abierta_no_subestima_riesgo_desde_equity_actual(self):
        long = dict(posicion(), market_value='500')
        self.assertEqual(freno.perdida_terminal_cartera([long])['total_usd'], D('501.30'))
        short = dict(posicion(PUT, '-1', '1', 'short'), market_value='-50')
        self.assertEqual(freno.perdida_terminal_cartera([short])['total_usd'], D('5151.30'))

    def test_longs_prima_y_costos_ambos_lados(self):
        r = freno.perdida_terminal_cartera([posicion(qty='2', precio='3')])
        self.assertEqual(r['total_usd'], D('602.60'))

    def test_put_short_sin_protectora_presupuesta_strike_completo(self):
        r = freno.perdida_terminal_cartera([posicion(PUT, '-1', '2', 'short')])
        self.assertEqual(r['total_usd'], D('5001.30'))

    def test_call_short_sin_proteccion_bloquea_y_otro_vencimiento_no_protege(self):
        short = posicion(CALL, '-1', '2', 'short')
        with self.assertRaisesRegex(ValueError, 'no acotada'):
            freno.perdida_terminal_cartera([short])
        with self.assertRaisesRegex(ValueError, 'no acotada'):
            freno.perdida_terminal_cartera([short, posicion('COP261127C00140000')])

    def test_vertical_completo_es_acotado_con_costos(self):
        r = freno.perdida_terminal_cartera([
            posicion(CALL, '-1', '2', 'short'), posicion('COP261120C00140000', '1', '1')])
        self.assertEqual(r['total_usd'], D('402.60'))
        self.assertEqual(freno.perdida_maxima_paquete([135, 140], [-1, 1], 'call', '-1', 1), D('402.60'))

    def test_butterfly_y_credito_por_encima_del_payoff_no_eliminan_fees(self):
        self.assertEqual(freno.perdida_maxima_paquete([130, 135, 140], [1, -2, 1], 'call', '1', 2), D('210.40'))
        self.assertEqual(freno.perdida_maxima_paquete([135, 140], [-1, 1], 'call', '-6', 1), D('2.60'))

    def test_activos_desconocidos_y_posiciones_ilegibles_fallan_cerrado(self):
        for posiciones in (None, {}, [dict(symbol=CALL)], [dict(posicion(), avg_entry_price='NaN')],
                           [dict(posicion(), asset_class='crypto')], [posicion(), posicion()]):
            with self.subTest(posiciones=posiciones), self.assertRaises(ValueError):
                freno.perdida_terminal_cartera(posiciones)


class WrapperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pausa = Path(self.tmp.name) / 'PAUSAR_ENTRADAS'
        self.db = sqlite3.connect(':memory:')
        self.db.execute('CREATE TABLE ordenes(cuenta,client_id,payload,respuesta,creado)')
        self.db.execute('CREATE TABLE salidas_detalle(cuenta,client_id,datos)')
        self.reg = SimpleNamespace(db=self.db, account='activa')
        self.calls = []
        self.orders = []
        def request(path, params=None, **kwargs):
            self.assertFalse(kwargs)
            self.calls.append((path, params))
            if path == '/v2/account':
                return dict(equity='100000', last_equity='100000')
            if path == '/v2/positions':
                return []
            if path == '/v2/orders':
                return self.orders
            self.fail('endpoint no permitido')
        self.api = SimpleNamespace(request=request)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def validar(self, **kwargs):
        opciones = dict(simbolos=[CALL], ahora=NOW, ruta_pausa=self.pausa)
        opciones.update(kwargs)
        return freno.validar_apertura(self.api, self.reg, {}, 'opra', '100', **opciones)

    def cierre(self, *, symbol=CALL, motivo='stop_loss', fecha='2026-11-05T18:00:00Z', cuenta='activa'):
        self.db.execute('INSERT INTO ordenes VALUES (?,?,?,?,?)',
                        (cuenta, 'exit', json.dumps(dict(symbol=symbol, position_intent='sell_to_close')),
                         json.dumps(dict(filled_qty='1', filled_at=fecha)), fecha))
        self.db.execute('INSERT INTO salidas_detalle VALUES (?,?,?)',
                        (cuenta, 'exit', json.dumps(dict(motivo=motivo))))

    def test_wrapper_tres_get_y_cero_mutaciones_journal(self):
        cambios = self.db.total_changes
        self.validar()
        self.assertEqual(self.db.total_changes, cambios)
        self.assertEqual([p for p, _ in self.calls], ['/v2/account', '/v2/positions', '/v2/orders'])
        self.assertEqual(self.calls[-1][1], dict(status='open', limit=500, nested='true'))

    def test_marker_bloquea_solo_apertura_sin_peticiones_y_no_se_borra(self):
        self.pausa.write_text('pausa')
        with self.assertRaisesRegex(ValueError, 'PAUSAR_ENTRADAS'):
            self.validar()
        self.assertTrue(self.pausa.exists())
        self.assertFalse(self.calls)

    def test_orden_pendiente_cualquier_ticker_bloquea_otra_apertura(self):
        self.orders = [dict(symbol=PUT, status='new', position_intent='sell_to_open')]
        with self.assertRaisesRegex(ValueError, 'pendiente'):
            self.validar()
        self.orders = [dict(order_class='mleg', status='new', legs=[dict(position_intent='buy_to_close'), dict(position_intent='sell_to_close')])]
        self.validar()

    def test_stop_bloquea_otro_contrato_mismo_ticker_y_no_otro_ticker(self):
        self.cierre()
        with self.assertRaisesRegex(ValueError, 'stop ejecutado hoy'):
            self.validar(simbolos=['COP261127P00130000'])
        self.validar(simbolos=[PUT])

    def test_stop_dia_anterior_y_otra_cuenta_no_bloquean(self):
        self.cierre(fecha='2026-11-04T19:00:00Z')
        self.cierre(cuenta='otra')
        self.validar()

    def test_dia_bursatil_no_se_confunde_con_fecha_utc(self):
        self.cierre(fecha='2026-11-05T01:00:00Z')  # 04/11 NY.
        self.validar()

    def test_cierre_beneficio_no_bloquea_reentrada(self):
        self.cierre(motivo='beneficio_neto')
        self.validar()

    def test_stop_short_legacy_negativo_bloquea_sin_motivo_guardado(self):
        for cid, intent, precio in [('fer-garant-in', 'sell_to_open', '1'), ('fer-garant-out', 'buy_to_close', '1.5')]:
            self.db.execute('INSERT INTO ordenes VALUES (?,?,?,?,?)',
                            ('activa', cid, json.dumps(dict(symbol=PUT, position_intent=intent)),
                             json.dumps(dict(filled_qty='1', filled_avg_price=precio, filled_at='2026-11-05T18:00:00Z')),
                             '2026-11-05T18:00:00Z'))
        with self.assertRaisesRegex(ValueError, 'stop ejecutado hoy'):
            self.validar(simbolos=[PUT])

    def test_stop_paquete_bloquea_mismo_ticker(self):
        self.db.execute('CREATE TABLE bf_paquetes(cuenta,id,datos)')
        self.db.execute('CREATE TABLE bf_ordenes(cuenta,cid,paquete,clase,respuesta)')
        self.db.execute('INSERT INTO bf_paquetes VALUES (?,?,?)', ('activa', 'p', json.dumps(dict(ticker='COP'))))
        self.db.execute('INSERT INTO bf_ordenes VALUES (?,?,?,?,?)',
                        ('activa', 'x', 'p', 'cierre', json.dumps(dict(filled_qty='1', filled_at='2026-11-05T18:00:00Z', _motivo_cierre='stop_paquete'))))
        with self.assertRaisesRegex(ValueError, 'stop de paquete'):
            self.validar()

    def test_fallo_red_y_journal_incompleto_bloquean(self):
        self.api.request = lambda *a, **k: (_ for _ in ()).throw(TimeoutError('sin red'))
        with self.assertRaisesRegex(ValueError, 'apertura bloqueada'):
            self.validar()
        self.db.execute('DROP TABLE ordenes')
        with self.assertRaisesRegex(ValueError, 'journal de órdenes ausente'):
            self.validar()


if __name__ == '__main__':
    unittest.main()
