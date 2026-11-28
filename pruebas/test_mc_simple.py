import unittest
from unittest.mock import patch
import experimento_monte_carlo as mc


class PruebaAleatoriaTests(unittest.TestCase):
    def test_semilla_repite_resultados(self):
        self.assertEqual(mc.probar(semilla=9), mc.probar(semilla=9))

    def test_sin_semilla_usa_aleatoriedad_y_permite_reproducir(self):
        with patch.object(mc.secrets, 'randbits', return_value=123):
            resultado = mc.probar()
        self.assertEqual(resultado, mc.probar(semilla=123))

    def test_precio_bs_dentro_intervalo_en_ejemplo_fijo(self):
        resultado = mc.probar(semilla=2026)
        self.assertLess(resultado['ic95_inf'], resultado['precio_bs'])
        self.assertGreater(resultado['ic95_sup'], resultado['precio_bs'])
