"""Lecturas compartidas solo por revision, sin reutilizar conciliacion o precios."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock,patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'pruebas')]
from test_intervalo_paper import api


class LecturasTests(unittest.TestCase):
    def test_supervisores_comparten_posiciones_sin_mutar_respuesta_de_otro(self):
        cliente=Mock()
        cliente.request.return_value=[dict(symbol='ABC',qty='10')]
        revision=api.LecturasRevision(cliente)
        primera=revision.request('/v2/positions')
        primera[0]['qty']='999'
        segunda=revision.request('/v2/positions')
        self.assertEqual(segunda[0]['qty'],'10')
        self.assertEqual(cliente.request.call_count,1)

    def test_mutacion_invalida_saldos_y_posiciones(self):
        cliente=Mock()
        cliente.request.side_effect=[dict(cash='100'),dict(status='new'),dict(cash='90')]
        revision=api.LecturasRevision(cliente)
        self.assertEqual(revision.request('/v2/account')['cash'],'100')
        revision.request('/v2/orders',payload={'symbol':'ABC'})
        self.assertEqual(revision.request('/v2/account')['cash'],'90')
        self.assertEqual(cliente.request.call_count,3)

    def test_no_comparte_lecturas_entre_revisiones(self):
        cliente=Mock()
        api.LecturasRevision(cliente).request('/v2/positions')
        api.LecturasRevision(cliente).request('/v2/positions')
        self.assertEqual(cliente.request.call_count,2)

    def test_cotizaciones_y_conciliacion_siempre_se_consultan_de_nuevo(self):
        cliente=Mock();revision=api.LecturasRevision(cliente)
        for path in ('/v2/orders:by_client_order_id','/v1beta1/options/quotes/latest','/v2/options/contracts/ABC'):
            revision.request(path)
            revision.request(path)
        self.assertEqual(cliente.request.call_count,6)

    def test_ordenes_abiertas_se_comparten_hasta_delete(self):
        cliente=Mock();revision=api.LecturasRevision(cliente)
        for _ in range(3):revision.request('/v2/orders',{'status':'open','limit':500})
        self.assertEqual(cliente.request.call_count,1)
        revision.request('/v2/orders/abc',method='DELETE')
        revision.request('/v2/orders',{'status':'open','limit':500})
        self.assertEqual(cliente.request.call_count,3)

    def test_contador_de_consultas_no_incluye_lecturas_compartidas(self):
        cliente=object.__new__(api.ClientePaper);cliente.enviar=False
        with patch.object(api.Alpaca,'request',return_value=dict(cash='100')) as request:
            revision=api.LecturasRevision(cliente)
            revision.request('/v2/account');revision.request('/v2/account')
            self.assertEqual(request.call_count,1)
            self.assertEqual(cliente.metricas_consultas['total'],1)


if __name__=='__main__':unittest.main()
