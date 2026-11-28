"""Configuración central de PAPER: identidad, fuentes y arranque sin red."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claves_alpaca as claves
import configuracion_alpaca as config


KEY = 'key-exclusivamente-de-prueba'
SECRET = 'secret-exclusivamente-de-prueba'
CUENTA = 'PAPER-CUENTA-DE-PRUEBA'


class FuentesTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.object(claves, 'API_KEY', KEY).start()
        patch.object(claves, 'SECRET_KEY', SECRET).start()
        patch.object(claves, 'CUENTA_PAPER', CUENTA).start()
        patch.dict(os.environ, {
            'ALPACA_PAPER_API_KEY': 'key-vieja',
            'ALPACA_PAPER_SECRET_KEY': 'secret-viejo',
            'ALPACA_CUENTA_PAPER_ESPERADA': 'cuenta-vieja',
        }, clear=True).start()

    def test_archivo_configurado_prevalece_sobre_ventana_anterior(self):
        salida = io.StringIO()
        with redirect_stdout(salida):
            headers, origen, nombre = config.resolver_credenciales()
        self.assertEqual(headers['APCA-API-KEY-ID'], KEY)
        self.assertEqual(headers['APCA-API-SECRET-KEY'], SECRET)
        self.assertIn('claves_alpaca.py', origen)
        self.assertTrue(nombre)
        self.assertEqual(config.cuenta_paper(), CUENTA)
        self.assertNotIn(KEY, salida.getvalue())
        self.assertNotIn(SECRET, salida.getvalue())

    def test_clave_incompleta_no_cae_en_credenciales_viejas(self):
        for nombre in ('API_KEY', 'SECRET_KEY'):
            with self.subTest(faltante=nombre), patch.object(claves, nombre, ''):
                with self.assertRaises((ValueError, RuntimeError)) as error:
                    config.resolver_credenciales()
                self.assertNotIn(KEY, str(error.exception))
                self.assertNotIn(SECRET, str(error.exception))

    def test_par_incompleto_no_mezcla_fuentes_ni_alias(self):
        for incompleto in (
            {'ALPACA_PAPER_API_KEY': 'nueva'},
            {'ALPACA_API_KEY': 'nueva', 'APCA_API_SECRET_KEY': 'otro'},
        ):
            with self.subTest(incompleto=incompleto):
                with self.assertRaises((ValueError, RuntimeError)):
                    config._elegir_par([
                        ('ventana', incompleto),
                        ('guardadas', {'ALPACA_API_KEY': 'vieja', 'ALPACA_SECRET_KEY': 'viejo'}),
                    ])

    def test_prioridad_por_fuente_antes_que_por_alias(self):
        headers, origen, _ = config._elegir_par([
            ('ventana', {'ALPACA_API_KEY': 'nueva', 'ALPACA_SECRET_KEY': 'nuevo'}),
            ('guardadas', {'ALPACA_PAPER_API_KEY': 'vieja', 'ALPACA_PAPER_SECRET_KEY': 'viejo'}),
        ])
        self.assertEqual(origen, 'ventana')
        self.assertEqual(headers['APCA-API-KEY-ID'], 'nueva')
        self.assertEqual(headers['APCA-API-SECRET-KEY'], 'nuevo')

    def test_cambio_explicito_restaurado_incluso_si_falla(self):
        datos = SimpleNamespace(_HEADERS={'anterior': True})
        entorno_antes = dict(os.environ)
        with patch.dict(sys.modules, {'descargar_datos': datos}):
            with self.assertRaisesRegex(RuntimeError, 'fallo-simulado'):
                with config.usar_credenciales('key-temporal', 'secret-temporal', 'cuenta-temporal'):
                    self.assertIsNone(datos._HEADERS)
                    headers, _, _ = config.resolver_credenciales()
                    self.assertEqual(headers['APCA-API-KEY-ID'], 'key-temporal')
                    self.assertEqual(headers['APCA-API-SECRET-KEY'], 'secret-temporal')
                    self.assertEqual(config.cuenta_paper(), 'cuenta-temporal')
                    datos._HEADERS = headers
                    raise RuntimeError('fallo-simulado')
            self.assertIsNone(datos._HEADERS)
        headers, _, _ = config.resolver_credenciales()
        self.assertEqual(headers['APCA-API-KEY-ID'], KEY)
        self.assertEqual(config.cuenta_paper(), CUENTA)
        self.assertEqual(dict(os.environ), entorno_antes)

    def test_override_incompleto_rechazado(self):
        with self.assertRaises((ValueError, RuntimeError)):
            with config.usar_credenciales('', 'secret-temporal', 'cuenta-temporal'):
                self.fail('No debe admitir clave vacía')

    def test_cliente_y_descarga_comparten_credenciales_centrales(self):
        import descargar_datos as datos
        from alpaca_parte2 import cargar_api
        with patch.object(datos, '_HEADERS', None), redirect_stdout(io.StringIO()):
            headers = datos.headers_alpaca()
            cliente = cargar_api().ClientePaper(False)
        for nombre in ('APCA-API-KEY-ID', 'APCA-API-SECRET-KEY'):
            self.assertEqual(cliente.headers[nombre], headers[nombre])
        self.assertEqual(cliente.headers['APCA-API-KEY-ID'], KEY)
        self.assertEqual(cliente.headers['APCA-API-SECRET-KEY'], SECRET)
        self.assertEqual(cliente.base, 'https://paper-api.alpaca.markets')

    def test_cliente_directo_tambien_usa_archivo_central(self):
        from alpaca_parte2 import cargar_api
        api = cargar_api()
        cliente = api.Alpaca('paper')
        self.assertEqual(cliente.headers['APCA-API-KEY-ID'], KEY)
        self.assertEqual(cliente.headers['APCA-API-SECRET-KEY'], SECRET)
        self.assertEqual(cliente.base, 'https://paper-api.alpaca.markets')

    def test_launcher_previo_pide_exactamente_un_ciclo_sin_envio(self):
        with patch('ibt_mapf_parte2.cli') as cli:
            config.iniciar_bot(False, continuo=False)
        args = cli.call_args.args[0]
        self.assertIn('--no-enviar', args)
        self.assertNotIn('--enviar', args)
        self.assertNotIn('--continuo', args)
        self.assertEqual(args[args.index('--ciclos') + 1], '1')
        self.assertEqual(args[args.index('--cuenta-esperada') + 1], CUENTA)

    def test_cli_toma_cuenta_actual_sin_reimportar_modelo(self):
        import ibt_mapf_parte2 as tp
        # Importar primero: no debe quedarse con una cuenta congelada al importar.
        with patch.object(claves, 'CUENTA_PAPER', 'cuenta-cambiada'), \
                patch('alpaca_parte2.ejecutar') as ejecutar:
            tp.cli(['--modo', 'conexion', '--no-enviar'])
        self.assertEqual(ejecutar.call_args.kwargs['cuenta_esperada'], 'cuenta-cambiada')


class ArranqueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        self.stop = Path(self.tmp.name) / 'DETENER_PAPER'
        patch.object(config, 'DETENER', self.stop).start()
        patch.object(claves, 'API_KEY', KEY).start()
        patch.object(claves, 'SECRET_KEY', SECRET).start()
        patch.object(claves, 'CUENTA_PAPER', CUENTA).start()
        patch.dict(os.environ, {}, clear=True).start()
        self.cliente = Mock()
        self.cliente.request.return_value = {
            'id': 'uuid-de-prueba', 'account_number': CUENTA,
            'status': 'ACTIVE', 'options_trading_level': 3,
            'cash': '10000', 'options_buying_power': '10000',
        }
        self.crear = patch.object(config, 'crear_cliente', return_value=self.cliente).start()
        self.iniciar = patch.object(config, 'iniciar_bot').start()
        self.salida = io.StringIO()

    def ejecutar(self, *args):
        with redirect_stdout(self.salida):
            code = config.main(list(args))
        self.assertNotIn(KEY, self.salida.getvalue())
        self.assertNotIn(SECRET, self.salida.getvalue())
        return code

    def argumentos_inicio(self):
        self.iniciar.assert_called_once()
        llamada = self.iniciar.call_args
        enviar = llamada.args[0] if llamada.args else llamada.kwargs['enviar']
        continuo = llamada.args[1] if len(llamada.args) > 1 else llamada.kwargs.get('continuo', True)
        return enviar, continuo

    def test_arranque_default_verifica_y_libera_detencion_durante_bot(self):
        self.stop.write_text('detencion anterior', encoding='utf-8')
        self.iniciar.side_effect = lambda *a, **kw: self.assertFalse(self.stop.exists())
        self.assertEqual(self.ejecutar(), 0)
        self.cliente.request.assert_called_once_with('/v2/account')
        self.assertEqual(self.argumentos_inicio(), (True, True))
        self.assertTrue(self.stop.exists())

    def test_cuenta_distinta_bloquea_arranque(self):
        self.cliente.request.return_value['account_number'] = 'otra-cuenta'
        self.assertEqual(self.ejecutar(), 1)
        self.iniciar.assert_not_called()
        self.assertNotIn('otra-cuenta', self.salida.getvalue())

    def test_identidad_acepta_uuid_configurado(self):
        with patch.object(claves, 'CUENTA_PAPER', 'uuid-de-prueba'):
            self.assertEqual(self.ejecutar('--comprobar'), 0)

    def test_campos_vacios_bloquean_antes_de_consultar(self):
        for nombre in ('API_KEY', 'SECRET_KEY', 'CUENTA_PAPER'):
            with self.subTest(faltante=nombre), patch.object(claves, nombre, ''):
                self.assertEqual(self.ejecutar(), 1)
                self.crear.assert_not_called()
                self.iniciar.assert_not_called()

    def test_cuenta_inactiva_o_bloqueada_no_inicia(self):
        original = dict(self.cliente.request.return_value)
        for cambio in (
            {'status': 'INACTIVE'}, {'trading_blocked': True},
            {'account_blocked': True}, {'trade_suspended_by_user': True},
        ):
            with self.subTest(cambio=cambio):
                self.cliente.request.return_value = dict(original, **cambio)
                self.assertEqual(self.ejecutar(), 1)
                self.iniciar.assert_not_called()

    def test_nivel_insuficiente_bloquea_arranque_pero_admite_comprobar(self):
        self.cliente.request.return_value['options_trading_level'] = 1
        self.assertEqual(self.ejecutar(), 1)
        self.iniciar.assert_not_called()
        self.assertEqual(self.ejecutar('--comprobar'), 0)
        self.iniciar.assert_not_called()

    def test_comprobar_no_inicia_ni_toca_detencion_existente(self):
        self.stop.write_text('no modificar', encoding='utf-8')
        self.assertEqual(self.ejecutar('--comprobar'), 0)
        self.iniciar.assert_not_called()
        self.assertEqual(self.stop.read_text(encoding='utf-8'), 'no modificar')

    def test_comprobar_no_crea_detencion(self):
        self.assertEqual(self.ejecutar('--comprobar'), 0)
        self.assertFalse(self.stop.exists())

    def test_vista_previa_no_envia_ni_toca_detencion(self):
        self.stop.write_text('no modificar', encoding='utf-8')
        self.assertEqual(self.ejecutar('--vista-previa'), 0)
        self.assertEqual(self.argumentos_inicio(), (False, False))
        self.assertEqual(self.stop.read_text(encoding='utf-8'), 'no modificar')

    def test_error_de_red_no_muestra_detalles_con_claves(self):
        self.crear.side_effect = ConnectionError('cabeceras: ' + KEY + ' ' + SECRET)
        self.assertEqual(self.ejecutar(), 1)
        self.assertIn('ConnectionError', self.salida.getvalue())
        self.iniciar.assert_not_called()

    def test_error_del_bot_reinstala_detencion(self):
        self.iniciar.side_effect = ConnectionError('fallo-simulado')
        self.assertEqual(self.ejecutar(), 1)
        self.assertTrue(self.stop.exists())

    def test_segundo_arranque_no_crea_detencion_ni_inicia_otro_bot(self):
        with patch.object(config, 'bloquear_instancia', side_effect=config.InstanciaPaperActiva()):
            self.assertEqual(self.ejecutar(), 1)
        self.assertFalse(self.stop.exists())
        self.iniciar.assert_not_called()
        self.assertIn('Ya hay un bot PAPER ejecutandose', self.salida.getvalue())

    def test_segundo_arranque_no_borra_ni_reescribe_detencion_existente(self):
        self.stop.write_text('detencion pedida por el usuario', encoding='utf-8')
        with patch.object(config, 'bloquear_instancia', side_effect=config.InstanciaPaperActiva()):
            self.assertEqual(self.ejecutar(), 1)
        self.assertEqual(self.stop.read_text(encoding='utf-8'), 'detencion pedida por el usuario')
        self.iniciar.assert_not_called()

    def test_ctrl_c_reinstala_detencion(self):
        self.iniciar.side_effect = KeyboardInterrupt()
        self.assertEqual(self.ejecutar(), 130)
        self.assertTrue(self.stop.exists())


if __name__ == '__main__':
    unittest.main()
