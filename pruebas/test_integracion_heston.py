"""Conexion del nuevo pricing al ejecutor, sin red ni credenciales."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import json
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pandas as pd

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import alpaca_parte2 as adaptador
import configuracion_alpaca as configuracion
import ibt_mapf_parte2 as p2
from estrategias_paper import familia_paquete


def senal(modelo, precio, delta):
    return dict(contrato='COP261218P00100000', ticker='COP', modelo_precio=modelo,
                arbol=precio, delta_ibt=delta, B_ibt=precio - delta * 100,
                replica_ejercicio=False, modelo_confiable=True,
                margen_modelo_precio=.05, modelo_vol=modelo, version_modelo=modelo + '_v1',
                modelo_cotizacion_mas_antigua='2026-11-16T16:00:00+00:00',
                lado='MANTENER', evaluable_entrada=False)


class IntegracionHestonTests(unittest.TestCase):
    def test_cli_transmite_modelo_y_no_enviar_al_ejecutor(self):
        with patch.object(adaptador, 'ejecutar', return_value='ok') as ejecutar:
            self.assertEqual(p2.cli(['--modelo', 'heston', '--modo', 'paper', '--no-enviar']), 'ok')
        self.assertEqual(ejecutar.call_args.args[0]['modelo_precio'], 'heston')
        self.assertFalse(ejecutar.call_args.kwargs['enviar'])

    def test_heston_conserva_frenos_y_no_ejecuta_arbol_ibt(self):
        api = SimpleNamespace(ejecutar=Mock(return_value='ok'))
        cfg = dict(modelo_precio='heston', tickers=['COP'], freno_riesgo_activo=False)
        original = deepcopy(cfg)
        with patch.object(adaptador, 'cargar_api', return_value=api), \
             patch.object(p2.parte1, 'test_unitario', side_effect=AssertionError('No corresponde IBT')):
            self.assertEqual(adaptador.ejecutar(cfg, modo='paper', enviar=False), 'ok')
        self.assertEqual(cfg, original)
        recibido = api.ejecutar.call_args.args[0]
        self.assertTrue(recibido['freno_riesgo_activo'])
        self.assertTrue(recibido['permitir_entradas_modelo'])
        self.assertIs(api.ejecutar.call_args.kwargs['recalibrar'], adaptador.recalibrar_para_paper)

    def test_cambio_modelo_conserva_referencias_bs_de_lotes_anteriores(self):
        heston = senal('heston', 3., -.45)
        bs = senal('bs', 2.5, -.40)
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(adaptador, 'validar_foto'), \
             patch('operativa_heston.calibrar', return_value=[heston]), \
             patch('operativa_bs.calibrar', return_value=[bs]) as calibrar_bs:
            resultado = adaptador.recalibrar_para_paper([], dict(modelo_precio='heston', feed_opciones='indicative'), Path(tmp))
            self.assertTrue((Path(tmp) / 'senales.csv').exists())
            self.assertNotEqual(calibrar_bs.call_args.args[2], Path(tmp))
        f = resultado[0]
        self.assertEqual(f['modelo_precio'], 'heston')
        self.assertEqual(f['arbol'], 3.)
        self.assertEqual(f['modelos_por_precio']['heston']['delta_ibt'], -.45)
        self.assertEqual(f['modelos_por_precio']['bs']['delta_ibt'], -.40)
        self.assertEqual(f['modelos_por_precio']['bs']['arbol'], 2.5)

    def test_arranque_heston_respeta_archivo_de_pausa(self):
        with tempfile.TemporaryDirectory() as tmp:
            pausa = Path(tmp) / 'PAUSAR_ENTRADAS'
            pausa.touch()
            with patch.object(configuracion, 'PAUSAR_ENTRADAS', pausa), patch.object(p2, 'cli') as cli:
                configuracion.iniciar_bot(False, continuo=False, modelo='heston')
        args = cli.call_args.args[0]
        self.assertEqual(args[args.index('--modelo') + 1], 'heston')
        self.assertEqual(args[args.index('--modo') + 1], 'monitoreo')
        self.assertIn('--no-enviar', args)

    def test_analisis_heston_usa_fecha_captura_y_no_bs_o_broker(self):
        ahora = datetime(2026, 11, 16, 16, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            snapshot = raiz / 'snapshot.csv'
            pd.DataFrame([dict(underlying='COP', quote_timestamp=ahora.isoformat())]).to_csv(snapshot, index=False)
            cfg = dict(p2.CONFIG, modelo_precio='heston', csv_snapshot=str(snapshot),
                       csv_tasa=str(raiz / 'tasa.csv'), dir_salida=str(raiz / 'resultados'))
            with patch.object(p2, '_revisar_snapshot', return_value=dict(fecha_ref='2026-11-16')), \
                 patch.object(adaptador, 'cargar_api', side_effect=AssertionError('Sin broker')), \
                 patch('operativa_heston.calibrar', return_value=[senal('heston', 3., -.45)]) as calibrar, \
                 patch('operativa_bs.calibrar', side_effect=AssertionError('Sin BS')), \
                 patch('salidas.RAIZ', raiz):
                carpeta = p2.main(cfg)
            self.assertEqual(calibrar.call_args.kwargs['ahora'], ahora)
            estado = json.loads((carpeta / 'detalle' / 'estado.json').read_text())
            self.assertEqual(estado['modelo_precio'], 'heston')
            self.assertEqual(estado['ordenes_enviadas'], 0)

    def test_familia_heston_es_modelo_y_payoff_conserva_identidad(self):
        paquete = dict(symbols=['A', 'B'], modelo_precio='heston')
        self.assertEqual(familia_paquete(paquete), 'modelo_vertical')
        self.assertEqual(familia_paquete(dict(paquete, modelo_precio='payoff')), 'inconsistencia_vertical')


if __name__ == '__main__':
    unittest.main()
