"""Configuracion TLS de Yahoo: CA nativas Windows, sin desactivar verificacion."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from curl_cffi import CurlOpt

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import descargar_datos as datos


class TasaTlsTests(unittest.TestCase):
    def test_windows_usa_ca_nativas_y_verificacion_activa(self):
        with patch.object(datos.os, 'name', 'nt'), patch('curl_cffi.requests.Session') as session:
            resultado = datos.sesion_yahoo()
        self.assertIs(resultado, session.return_value)
        session.assert_called_once_with(
            impersonate='chrome', verify=True,
            curl_options={CurlOpt.SSL_OPTIONS: 16})
        # NATIVE_CA se agrega a los trust stores; no equivale a NO_REVOKE.
        self.assertIs(session.call_args.kwargs['verify'], True)
        self.assertEqual(session.call_args.kwargs['curl_options'][CurlOpt.SSL_OPTIONS], 16)

    def test_fuera_windows_conserva_verificacion_sin_opciones_nativas(self):
        with patch.object(datos.os, 'name', 'posix'), patch('curl_cffi.requests.Session') as session:
            with datos.sesion_yahoo() as resultado:
                self.assertIs(resultado, session.return_value.__enter__.return_value)
        session.assert_called_once_with(impersonate='chrome', verify=True, curl_options={})
        session.return_value.__exit__.assert_called_once_with(None, None, None)


if __name__ == '__main__':
    unittest.main()
