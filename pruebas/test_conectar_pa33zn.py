"""Carga de claves sin red, con identidad exacta y sin persistencia."""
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
import conectar_pa33zn as conectar


class ConexionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stop = Path(self.tmp.name) / 'DETENER_PAPER'
        self.output = io.StringIO()
        self.addCleanup(patch.stopall)
        patch.object(conectar, 'DETENER', self.stop).start()
        self.leer = patch.object(conectar.getpass, 'getpass', side_effect=['key-prueba', 'secret-prueba']).start()
        self.cliente = Mock()
        self.cliente.request.return_value = dict(account_number=conectar.CUENTA, status='ACTIVE',
                                                options_trading_level=3,cash='10000',options_buying_power='10000')
        self.crear = patch.object(conectar, 'crear_cliente', return_value=self.cliente).start()
        self.iniciar = patch.object(conectar, 'iniciar_bot').start()
        patch.dict(os.environ, {'ALPACA_PAPER_API_KEY':'anterior', 'ALPACA_PAPER_SECRET_KEY':'anterior-secret'}).start()
        self.antes = {k:os.environ.get(k) for k in conectar.VARIABLES}

    def run_cli(self, *args):
        with redirect_stdout(self.output):
            code = conectar.main(list(args))
        self.assertNotIn('key-prueba', self.output.getvalue())
        self.assertNotIn('secret-prueba', self.output.getvalue())
        self.assertEqual({k:os.environ.get(k) for k in conectar.VARIABLES}, self.antes)
        return code

    def test_comprobar_no_inicia_ni_libera_detencion(self):
        self.assertEqual(self.run_cli(), 0)
        self.cliente.request.assert_called_once_with('/v2/account')
        self.iniciar.assert_not_called()
        self.assertTrue(self.stop.exists())

    def test_cuenta_distinta_no_inicia_y_no_se_muestra(self):
        self.cliente.request.return_value.update(account_number='cuenta-no-seleccionada')
        self.assertEqual(self.run_cli('--iniciar','--enviar'), 1)
        self.assertNotIn('cuenta-no-seleccionada', self.output.getvalue())
        self.iniciar.assert_not_called()
        self.assertTrue(self.stop.exists())

    def test_inicio_solo_con_cuenta_correcta_y_claves_nuevas(self):
        def iniciar(enviar):
            self.assertTrue(enviar)
            self.assertFalse(self.stop.exists())
            self.assertEqual(os.environ['ALPACA_PAPER_API_KEY'], 'key-prueba')
            self.assertEqual(os.environ['ALPACA_PAPER_SECRET_KEY'], 'secret-prueba')
        self.iniciar.side_effect = iniciar
        self.assertEqual(self.run_cli('--iniciar','--enviar'), 0)
        self.iniciar.assert_called_once_with(True)
        self.assertTrue(self.stop.exists())

    def test_inicio_sin_enviar_es_vista_previa(self):
        self.assertEqual(self.run_cli('--iniciar'), 0)
        self.iniciar.assert_called_once_with(False)

    def test_clave_faltante_no_consulta(self):
        self.leer.side_effect = ['', 'secret-prueba']
        self.assertEqual(self.run_cli('--iniciar','--enviar'), 1)
        self.crear.assert_not_called()

    def test_sin_lectura_oculta_no_admite_fallback(self):
        self.leer.side_effect = conectar.getpass.GetPassWarning('no terminal')
        self.assertEqual(self.run_cli('--iniciar','--enviar'), 1)
        self.crear.assert_not_called()

    def test_cuenta_bloqueada_no_inicia(self):
        self.cliente.request.return_value.update(trading_blocked=True)
        self.assertEqual(self.run_cli('--iniciar','--enviar'), 1)
        self.iniciar.assert_not_called()

    def test_error_del_bot_reinstala_detencion(self):
        self.iniciar.side_effect = ConnectionError('fallo')
        self.assertEqual(self.run_cli('--iniciar','--enviar'), 1)
        self.assertTrue(self.stop.exists())

    def test_ctrl_c_reinstala_detencion(self):
        self.iniciar.side_effect = KeyboardInterrupt()
        self.assertEqual(self.run_cli('--iniciar','--enviar'), 130)
        self.assertTrue(self.stop.exists())

    def test_cache_anterior_no_reemplaza_claves_y_se_limpia_al_salir(self):
        datos=SimpleNamespace(_HEADERS={'valor':'cache-anterior'})
        with patch.dict(sys.modules, {'descargar_datos':datos}):
            def crear():
                self.assertIsNone(datos._HEADERS)
                datos._HEADERS={'valor':'cache-de-esta-sesion'}
                return self.cliente
            self.crear.side_effect=crear
            self.assertEqual(self.run_cli(),0)
            self.assertIsNone(datos._HEADERS)


if __name__=='__main__':
    unittest.main()
