"""Pausa de aperturas: cancelaciones limitadas y carreras de fills simuladas."""
import copy
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / '08_Paper_trading/_api'))
from pausa_aperturas import retirar_aperturas_propias


def apertura(oid='entrada', cid='fer-bs-entrada', intent='buy_to_open', **extra):
    return dict(id=oid, client_order_id=cid, status='new', symbol='COP261120C00130000',
                position_intent=intent, qty='3', filled_qty='0', **extra)


class Fake:
    def __init__(self, ordenes):
        self.ordenes = {o['id']: copy.deepcopy(o) for o in ordenes}
        self.listado = copy.deepcopy(ordenes)
        self.llamadas = []
        self.antes = {}
        self.despues = {}
        self.error_delete = None
        self.error_final = False
        self.borradas = set()

    def request(self, path, params=None, payload=None, data=False, method=None):
        metodo = method or 'GET'
        self.llamadas.append((metodo, path, copy.deepcopy(params)))
        if payload is not None or metodo not in ('GET', 'DELETE'):
            raise AssertionError('La pausa no puede enviar ordenes ni modificar posiciones')
        if path == '/v2/orders' and metodo == 'GET':
            return copy.deepcopy(self.listado)
        oid = path.rsplit('/', 1)[-1]
        if metodo == 'DELETE':
            self.borradas.add(oid)
            self.ordenes[oid].update(self.despues.get(oid, dict(status='canceled')))
            if self.error_delete:
                raise self.error_delete
            return {}
        if oid in self.borradas and self.error_final:
            raise TimeoutError('No confirmada')
        if oid not in self.borradas:
            self.ordenes[oid].update(self.antes.get(oid, {}))
        return copy.deepcopy(self.ordenes[oid])

    @property
    def deletes(self):
        return [path for metodo, path, _ in self.llamadas if metodo == 'DELETE']


class RegistroFake:
    def __init__(self):
        self.actualizaciones = []

    def actualizar(self, cid, respuesta):
        self.actualizaciones.append((cid, copy.deepcopy(respuesta)))


class PausaAperturasTests(unittest.TestCase):
    def test_cancela_solo_aperturas_propias_y_confirma_antes_y_despues(self):
        ordenes = [apertura('bs'), apertura('ibt', 'fer-ibt-a'),
                   apertura('garant', 'fer-garant-a', 'sell_to_open'),
                   apertura('manual', 'orden-manual'), apertura('hedge', 'fer-hedge-a'),
                   apertura('salida', 'fer-exit-a', 'sell_to_close'),
                   apertura('short_exit', 'fer-garant-cierre', 'buy_to_close')]
        api = Fake(ordenes)
        reg = RegistroFake()
        salida = retirar_aperturas_propias(api, reg)
        self.assertEqual(api.deletes, ['/v2/orders/bs', '/v2/orders/ibt', '/v2/orders/garant'])
        self.assertEqual(len(salida), 3)
        self.assertTrue(all(x['estado'] == 'apertura_retirada_por_pausa' for x in salida))
        self.assertEqual([m for m, p, _ in api.llamadas if p == '/v2/orders/bs'], ['GET', 'DELETE', 'GET'])
        self.assertEqual(len(reg.actualizaciones), 6)

    def test_paquete_retiro_atomico_y_no_cancela_patas_aisladas(self):
        p = apertura('paquete', 'fer-bfo-a', order_class='mleg', legs=[
            dict(id='long', position_intent='buy_to_open', filled_qty='0'),
            dict(id='short', position_intent='sell_to_open', filled_qty='0')])
        api = Fake([p])
        self.assertEqual(retirar_aperturas_propias(api)[0]['estado'], 'apertura_retirada_por_pausa')
        self.assertEqual(api.deletes, ['/v2/orders/paquete'])

    def test_paquete_incompleto_mixto_o_salida_no_se_cancela(self):
        for patas in (None, [], [dict(position_intent='buy_to_open'), dict(position_intent='sell_to_close')],
                      [dict(position_intent='buy_to_open'), {}]):
            with self.subTest(patas=patas):
                api = Fake([apertura('paquete', 'fer-bfo-a', order_class='mleg', legs=patas)])
                self.assertEqual(retirar_aperturas_propias(api), [])
                self.assertFalse(api.deletes)

    def test_intent_de_cierre_en_padre_impide_cancelar_aunque_patas_digan_apertura(self):
        p = apertura('paquete', 'fer-bfo-a', 'sell_to_close', order_class='mleg',
                     legs=[dict(position_intent='buy_to_open'), dict(position_intent='sell_to_open')])
        api = Fake([p])
        self.assertEqual(retirar_aperturas_propias(api), [])
        self.assertFalse(api.deletes)

    def test_prefijo_paquete_requiere_patas_aunque_falte_order_class(self):
        api = Fake([apertura('paquete', 'fer-bfo-a')])
        self.assertEqual(retirar_aperturas_propias(api), [])
        self.assertFalse(api.deletes)

    def test_no_cancela_si_intents_cambiaron_antes_del_delete(self):
        api = Fake([apertura()])
        api.antes['entrada'] = dict(position_intent='sell_to_close')
        self.assertEqual(retirar_aperturas_propias(api)[0]['estado'], 'apertura_no_confirmada_para_retirar')
        self.assertFalse(api.deletes)

    def test_filled_antes_de_cancelar_no_se_cancela_ni_reabre(self):
        api = Fake([apertura()])
        api.antes['entrada'] = dict(status='filled', filled_qty='3')
        salida = retirar_aperturas_propias(api)[0]
        self.assertFalse(api.deletes)
        self.assertEqual(salida['estado_broker'], 'filled')
        self.assertTrue(salida['fills_conservados'])

    def test_filled_durante_delete_se_concilia_incluso_si_delete_falla(self):
        api = Fake([apertura()])
        api.despues['entrada'] = dict(status='filled', filled_qty='3')
        api.error_delete = TimeoutError('Respuesta perdida')
        salida = retirar_aperturas_propias(api)[0]
        self.assertEqual(len(api.deletes), 1)
        self.assertEqual(salida['estado'], 'apertura_terminal_tras_pausa')
        self.assertEqual(salida['filled_qty'], '3')
        self.assertTrue(salida['fills_conservados'])

    def test_parcial_cancela_solo_remanente_y_conserva_fills(self):
        parcial = apertura()
        parcial.update(status='partially_filled', filled_qty='1')
        api = Fake([parcial])
        reg = RegistroFake()
        salida = retirar_aperturas_propias(api, reg)[0]
        self.assertEqual(salida['estado'], 'apertura_retirada_por_pausa')
        self.assertEqual(salida['filled_qty'], '1')
        self.assertTrue(salida['fills_conservados'])
        self.assertEqual(api.ordenes['entrada']['qty'], '3')
        self.assertEqual(reg.actualizaciones[-1][1]['filled_qty'], '1')

    def test_pending_cancel_o_replace_no_repite_delete(self):
        for estado in ('pending_cancel', 'pending_replace'):
            with self.subTest(estado=estado):
                orden = apertura()
                orden['status'] = estado
                api = Fake([orden])
                self.assertEqual(retirar_aperturas_propias(api)[0]['estado'], 'cancelacion_apertura_pendiente')
                self.assertFalse(api.deletes)

    def test_cancelacion_incierta_no_reintenta_delete_en_misma_llamada(self):
        api = Fake([apertura()])
        api.error_delete = TimeoutError('Respuesta perdida')
        api.error_final = True
        salida = retirar_aperturas_propias(api)[0]
        self.assertEqual(salida['estado'], 'cancelacion_apertura_incierta')
        self.assertEqual(len(api.deletes), 1)

    def test_respuesta_delete_perdida_pero_cancelado_confirmado(self):
        api = Fake([apertura()])
        api.error_delete = TimeoutError('Respuesta perdida')
        self.assertEqual(retirar_aperturas_propias(api)[0]['estado'], 'apertura_retirada_por_pausa')

    def test_broker_no_confirma_cancelacion_se_informa_incierta(self):
        api = Fake([apertura()])
        api.despues['entrada'] = dict(status='new')
        self.assertEqual(retirar_aperturas_propias(api)[0]['estado'], 'cancelacion_apertura_incierta')
        self.assertEqual(len(api.deletes), 1)

    def test_listado_duplicado_no_duplica_cancelacion(self):
        orden = apertura()
        api = Fake([orden, orden])
        self.assertEqual(len(retirar_aperturas_propias(api)), 1)
        self.assertEqual(len(api.deletes), 1)

    def test_identidad_no_confirmada_impide_delete(self):
        api = Fake([apertura()])
        api.antes['entrada'] = dict(client_order_id='manual')
        self.assertEqual(retirar_aperturas_propias(api)[0]['estado'], 'error_confirmar_apertura_pausada')
        self.assertFalse(api.deletes)

    def test_listado_incompleto_o_ilegible_no_cancela_nada(self):
        for listado in ({}, [apertura()] * 500):
            with self.subTest(tipo=type(listado).__name__):
                api = Fake([])
                api.listado = listado
                self.assertEqual(retirar_aperturas_propias(api)[0]['estado'], 'error_consultar_aperturas_pausadas')
                self.assertFalse(api.deletes)

    def test_error_de_una_orden_no_impide_retirar_otra(self):
        api = Fake([apertura('mala'), apertura('buena')])
        api.antes['mala'] = dict(filled_qty='NaN')
        salida = retirar_aperturas_propias(api)
        self.assertEqual(salida[0]['estado'], 'error_confirmar_apertura_pausada')
        self.assertEqual(salida[1]['estado'], 'apertura_retirada_por_pausa')
        self.assertEqual(api.deletes, ['/v2/orders/buena'])

    def test_error_journal_se_informa_y_no_impide_retirar_orden(self):
        class RegistroError:
            def actualizar(self, cid, respuesta):
                raise RuntimeError('Journal no disponible')
        api = Fake([apertura()])
        salida = retirar_aperturas_propias(api, RegistroError())[0]
        self.assertEqual(salida['estado'], 'apertura_retirada_por_pausa')
        self.assertEqual(len(salida['errores_journal']), 2)
        self.assertEqual(len(api.deletes), 1)

    def test_journal_paquete_conserva_politica_y_marcas_locales(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = sqlite3.connect(Path(tmp) / 'journal.sqlite3')
            self.addCleanup(db.close)
            db.row_factory = sqlite3.Row
            db.execute('CREATE TABLE bf_paquetes(cuenta TEXT,id TEXT,datos TEXT,PRIMARY KEY(cuenta,id))')
            db.execute('CREATE TABLE bf_ordenes(cuenta TEXT,cid TEXT,paquete TEXT,clase TEXT,dia TEXT,payload TEXT,respuesta TEXT,PRIMARY KEY(cuenta,cid))')
            metadata = dict(_politica_salida_paquete=dict(stop_usd='50'), _intento_creado_utc='2026-11-05T20:00:00Z')
            db.execute('INSERT INTO bf_ordenes VALUES (?,?,?,?,?,?,?)',
                       ('cuenta', 'fer-bfo-a', 'paquete', 'apertura', '2026-11-05', '{}', json.dumps(metadata)))
            db.commit()
            p = apertura('paquete', 'fer-bfo-a', order_class='mleg', legs=[
                dict(position_intent='buy_to_open'), dict(position_intent='sell_to_open')])
            salida = retirar_aperturas_propias(Fake([p]), SimpleNamespace(db=db, account='cuenta'))[0]
            final = json.loads(db.execute('SELECT respuesta FROM bf_ordenes').fetchone()['respuesta'])
            self.assertEqual(salida['estado'], 'apertura_retirada_por_pausa')
            self.assertEqual(final['status'], 'canceled')
            self.assertEqual(final['_politica_salida_paquete'], metadata['_politica_salida_paquete'])
            self.assertEqual(final['_intento_creado_utc'], metadata['_intento_creado_utc'])
            db.close()


if __name__ == '__main__':
    unittest.main()
