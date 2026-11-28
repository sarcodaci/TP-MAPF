"""La oportunidad VENDER muestra su resultado real, separado del spread."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import salidas

CONTRATO = 'VLO261218P00500000'
OTRO = 'VLO261218P00450000'


class ResumenVentasGarantizadasTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.carpeta = Path(self.temp.name)
        self.estado = dict(fecha='2026-11-03', enviar=True, decisiones=[],
                           ventas_garantizadas=[], busqueda_paquetes={})
        self.senales = [dict(ticker='VLO', contrato=CONTRATO, lado='VENDER', edge=.0148)]

    def resumen(self):
        with patch.object(salidas, 'guardar_resumen') as guardar:
            lineas = salidas.resumen_paper(self.carpeta, self.estado, self.senales)
        guardar.assert_called_once_with(self.carpeta, lineas, 'paper')
        return lineas

    def debajo_de_oportunidad(self, lineas):
        index = next(i for i, l in enumerate(lineas) if f'OPORTUNIDAD VENDER {CONTRATO}' in l)
        return lineas[index + 1]

    def test_orden_enviada_muestra_broker_cantidad_precio_y_garantia(self):
        self.estado['ventas_garantizadas'] = [dict(contrato=CONTRATO, estado='enviada',
            orden=dict(symbol=CONTRATO, qty='1', limit_price='98.25'),
            garantia_reservada_usd='50000', respuesta=dict(status='new'))]
        linea = self.debajo_de_oportunidad(self.resumen())
        self.assertIn('Venta individual: enviada', linea)
        self.assertIn('broker new', linea)
        self.assertIn('cantidad 1', linea)
        self.assertIn('limite 98.25', linea)
        self.assertIn('garantia USD 50000', linea)

    def test_vista_previa_no_se_presenta_como_envio(self):
        self.estado['enviar'] = False
        self.estado['ventas_garantizadas'] = [dict(contrato=CONTRATO, estado='vista_previa',
            orden=dict(qty='1', limit_price='98.25'), garantia_reservada_usd='50000')]
        linea = self.debajo_de_oportunidad(self.resumen())
        self.assertIn('Venta individual: vista_previa', linea)
        self.assertNotIn('enviada', linea)
        self.assertIn('garantia USD 50000', linea)

    def test_bloqueo_del_contrato_y_descarte_del_spread_se_distinguen(self):
        self.estado['ventas_garantizadas'] = [dict(contrato=CONTRATO, estado='omitida',
            motivo='Sin efectivo libre para garantizar un contrato')]
        self.estado['busqueda_paquetes'] = {'ventas':{CONTRATO:'SIN ENTRADA: ninguna opcion protectora aprobada'}}
        lineas = self.resumen()
        linea = self.debajo_de_oportunidad(lineas)
        self.assertIn('Venta individual: omitida', linea)
        self.assertIn('Sin efectivo libre', linea)
        self.assertIn('    Spread: SIN ENTRADA: ninguna opcion protectora aprobada', lineas)
        self.assertNotIn('no se envia la pata short sola', '\n'.join(lineas))

    def test_no_atribuye_a_un_contrato_la_decision_de_otro(self):
        self.estado['ventas_garantizadas'] = [dict(contrato=OTRO, estado='enviada',
                                                  orden=dict(qty='2', limit_price='45'))]
        linea = self.debajo_de_oportunidad(self.resumen())
        self.assertEqual(linea, '    Venta individual: sin evaluacion registrada para este contrato.')

    def test_muestra_bloqueo_general_si_no_hay_evaluacion_individual(self):
        self.estado['ventas_garantizadas'] = [dict(estado='omitida',
            motivo='Vista previa: garantias reservadas por propuestas de paquetes/compras')]
        linea = self.debajo_de_oportunidad(self.resumen())
        self.assertIn('Venta individual: omitida', linea)
        self.assertIn('garantias reservadas por propuestas', linea)

    def test_estado_sin_contrato_puede_identificarse_por_la_orden(self):
        self.estado['ventas_garantizadas'] = [dict(estado='enviada',
                                                  orden=dict(symbol=CONTRATO, qty='1'))]
        self.assertIn('Venta individual: enviada | cantidad 1',
                      self.debajo_de_oportunidad(self.resumen()))

    def test_sin_funcionalidad_conserva_texto_anterior(self):
        self.estado.pop('ventas_garantizadas')
        linea = self.debajo_de_oportunidad(self.resumen())
        self.assertEqual(linea, '    Venta mediante spread cubierto: ver resultados de paquetes; no se envia la pata short sola.')
        self.estado['busqueda_paquetes'] = {'ventas':{CONTRATO:'SIN ENTRADA: spread sin ventaja'}}
        self.assertEqual(self.debajo_de_oportunidad(self.resumen()), '    SIN ENTRADA: spread sin ventaja')


if __name__ == '__main__':
    unittest.main()
