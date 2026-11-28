"""Regresiones de cobertura con fills historicos de opciones vencidas.

Broker simulado, SQLite temporal; no credenciales ni conexiones externas.
"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

API_DIR = Path(__file__).resolve().parents[1] / '08_Paper_trading' / '_api'
sys.path.insert(0, str(API_DIR))
import cobertura
import paper_bot


NOW = datetime(2026, 10, 13, 16, 0, tzinfo=timezone.utc)


class RelojFijo(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


class BrokerSimulado:
    def __init__(self):
        self.positions = []
        self.orders = {}
        self.mutations = []

    def request(self, path, params=None, payload=None, data=False, method=None):
        if payload is not None or (method and method != 'GET'):
            self.mutations.append(path)
            raise AssertionError('Esta prueba no permite mutaciones REST')
        if path == '/v2/clock':
            return {'is_open': True}
        if path == '/v2/positions':
            return self.positions
        if path == '/v2/account':
            return {'buying_power': '100000', 'shorting_enabled': True}
        if path == '/v2/account/configurations':
            return {'no_shorting': False}
        if path == '/v2/orders':
            return []
        if path == '/v2/orders:by_client_order_id':
            return self.orders[params['client_order_id']]
        if path.startswith('/v2/assets/'):
            return {'tradable': True, 'shortable': True, 'easy_to_borrow': True}
        if path.startswith('/v2/stocks/') and path.endswith('/quotes/latest'):
            return {'quote': {'t': NOW.isoformat(), 'bp': 99.99, 'ap': 100.01}}
        raise AssertionError(path)


class CoberturaVencidasTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.reg = paper_bot.Registro(Path(self.tmp.name) / 'journal.sqlite3', 'test')
        self.api = BrokerSimulado()
        self.clock = patch.object(cobertura, 'datetime', RelojFijo)
        self.clock.start()

    def tearDown(self):
        self.clock.stop()
        self.reg.db.close()
        self.tmp.cleanup()

    def agregar_opcion(self, symbol, *, presente=False, modelo=False):
        order = {'symbol': symbol, 'qty': '1', 'side': 'buy', 'type': 'limit',
                 'limit_price': '2', 'position_intent': 'buy_to_open',
                 'client_order_id': symbol}
        self.reg.reservar_salida(order)
        self.reg.actualizar(symbol, {'status': 'filled', 'filled_qty': '1'})
        if presente:
            self.api.positions.append({'symbol': symbol, 'qty': '1'})
        if modelo:
            cobertura.guardar_modelos(self.reg, [{'contrato': symbol, 'ticker': 'EOG',
                'delta_ibt': .5, 'B_ibt': -40, 'quote_timestamp': NOW.isoformat(),
                'modelo_confiable': True}])

    def revisar(self):
        return cobertura.revisar(self.api, self.reg, {}, enviar=False)

    def test_vencida_ausente_no_bloquea_cobertura_nueva(self):
        self.agregar_opcion('COP260918C00100000')
        self.agregar_opcion('EOG261120C00100000', presente=True, modelo=True)
        results = self.revisar()
        self.assertTrue(any(r['estado'] == 'vencido_sin_posicion' for r in results))
        propuestas = [r for r in results if r['estado'] == 'propuesta']
        self.assertEqual(len(propuestas), 1)
        self.assertEqual(propuestas[0]['orden']['symbol'], 'EOG')
        self.assertEqual(propuestas[0]['orden']['qty'], '50')
        self.assertEqual(propuestas[0]['orden']['side'], 'sell')
        self.assertEqual(len(self.reg.filas()), 2)
        self.assertEqual(self.api.mutations, [])

    def test_vencida_presente_sin_modelo_sigue_bloqueada(self):
        self.agregar_opcion('COP260918C00100000', presente=True)
        self.assertEqual(self.revisar()[-1]['estado'], 'bloqueado_sin_delta')

    def test_opcion_vigente_ausente_sin_modelo_sigue_bloqueada(self):
        self.agregar_opcion('COP261120C00100000')
        self.assertEqual(self.revisar()[-1]['estado'], 'bloqueado_sin_delta')

    def test_no_ignora_opcion_que_vence_hoy(self):
        self.agregar_opcion('COP261013C00100000')
        self.assertEqual(self.revisar()[-1]['estado'], 'bloqueado_sin_delta')

    def test_simbolo_invalido_sin_modelo_sigue_bloqueado(self):
        self.agregar_opcion('COP260932C00100000')
        self.assertEqual(self.revisar()[-1]['estado'], 'bloqueado_sin_delta')

    def test_acciones_por_posible_asignacion_no_se_ocultan(self):
        self.agregar_opcion('COP260918C00100000')
        self.api.positions.append({'symbol': 'COP', 'qty': '100'})
        results = self.revisar()
        self.assertTrue(any(r['estado'] == 'bloqueado_acciones_ajenas_o_asignacion'
                            and r['ticker'] == 'COP' for r in results))
        self.assertFalse(any('orden' in r for r in results))
        self.assertEqual(self.api.mutations, [])

    def test_hedge_propio_remanente_se_propone_cerrar(self):
        self.agregar_opcion('COP260918C00100000')
        self.api.positions.append({'symbol': 'COP', 'qty': '-20'})
        order = {'symbol': 'COP', 'side': 'sell', 'qty': '20'}
        response = {'status': 'filled', 'filled_qty': '20'}
        cobertura.inicializar(self.reg)
        with self.reg.db:
            self.reg.db.execute('INSERT INTO hedge_ordenes VALUES (?,?,?,?)',
                (self.reg.account, 'hedge-previo', json.dumps(order), json.dumps(response)))
        self.api.orders['hedge-previo'] = response
        propuestas = [r for r in self.revisar() if r['estado'] == 'propuesta']
        self.assertEqual(len(propuestas), 1)
        self.assertEqual(propuestas[0]['orden']['qty'], '20')
        self.assertEqual(propuestas[0]['orden']['side'], 'buy')
        self.assertEqual(self.api.mutations, [])


if __name__ == '__main__':
    unittest.main()
