"""La memoización de quotes no atraviesa fotos ni omite la recotización."""
import copy
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE), str(BASE / '08_Paper_trading/_api')]
import butterfly as b
from test_butterfly import Fake


class QuotesPorBusquedaTests(unittest.TestCase):
    def setUp(self):
        self.api = Fake()
        self.rows = self.api.rows()
        self.cfg = dict(verticales_arbitraje=True)

    def test_no_reutiliza_validacion_de_foto_anterior(self):
        self.assertTrue(b.detectar(self.rows, self.cfg, self.api.now))
        self.assertFalse(b.detectar(self.rows, self.cfg, self.api.now + timedelta(seconds=61)))
        descartes = self.cfg['diagnostico_paquetes_payoff']['descartes']
        self.assertEqual(descartes['Quote antigua/futura'], 4)
        self.assertNotIn('_cache_quotes', self.cfg)

    def test_quote_cambiada_se_valida_de_nuevo_en_otra_busqueda(self):
        self.assertTrue(b.detectar(self.rows, self.cfg, self.api.now))
        for fila in self.rows:
            fila['ask'] = fila['bid'] * 2
        self.assertFalse(b.detectar(self.rows, self.cfg, self.api.now))
        self.assertEqual(self.cfg['diagnostico_paquetes_payoff']['descartes']['Spread ancho/cruzado'], 4)

    def test_recotizacion_de_constructor_vuelve_a_comprobar_frescura(self):
        p = b.detectar(self.rows, self.cfg, self.api.now)[0]
        quotes = [copy.deepcopy(self.api.quotes[s]) for s in p['symbols']]
        with self.assertRaisesRegex(ValueError, 'Quote antigua/futura'):
            b.construir(p['ticker'], p['venc'], p['strikes'], p['symbols'], quotes,
                        b.configuracion(self.cfg), self.api.now + timedelta(seconds=61))

    def test_una_validacion_de_edad_por_quote_en_la_misma_busqueda(self):
        with patch.object(b, 'edad', wraps=b.edad) as edad:
            self.assertTrue(b.detectar(self.rows, self.cfg, self.api.now))
        self.assertEqual(edad.call_count, len(self.rows))


if __name__ == '__main__':
    unittest.main()
