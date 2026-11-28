"""El listado remoto puede incluir otros simbolos: comprobar coincidencia exacta."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'08_Paper_trading/_api'))
from ordenes_abiertas import consultar_ordenes_abiertas,simbolos_abiertos

COP='COP261120C00145000'
VLO='VLO261120C00440000'


class OrdenesAbiertasTests(unittest.TestCase):
    def test_otra_orden_no_bloquea_vlo(self):
        respuesta=[dict(id='cop-1',status='new',symbol=COP)]
        api=SimpleNamespace(request=lambda *a,**k:respuesta)
        self.assertEqual(consultar_ordenes_abiertas(api,VLO),[])
        self.assertEqual(consultar_ordenes_abiertas(api,COP),respuesta)

    def test_mismo_subyacente_no_es_mismo_contrato(self):
        api=SimpleNamespace(request=lambda *a,**k:[dict(status='new',symbol='VLO261120C00450000')])
        self.assertEqual(consultar_ordenes_abiertas(api,VLO),[])

    def test_busca_patas_y_no_confunde_padre_con_orden_de_acciones(self):
        paquete=dict(id='pkg-cop',status='new',order_class='mleg',symbol='COP',legs=[dict(symbol=COP)])
        api=SimpleNamespace(request=lambda *a,**k:[paquete])
        self.assertEqual(consultar_ordenes_abiertas(api,COP),[paquete])
        self.assertEqual(consultar_ordenes_abiertas(api,'COP'),[])
        self.assertEqual(consultar_ordenes_abiertas(api,VLO),[])

    def test_formato_alpaca_patas_heredan_mleg_con_legs_nulo(self):
        paquete=dict(id='pkg-cop',status='new',order_class='mleg',symbol=None,legs=[
            dict(id='pata-1',order_class='mleg',symbol=COP,status='new',legs=None),
            dict(id='pata-2',order_class='mleg',symbol='COP261120C00160000',status='new',legs=None)])
        api=SimpleNamespace(request=lambda *a,**k:[paquete])
        self.assertEqual(consultar_ordenes_abiertas(api,COP),[paquete])
        self.assertEqual(consultar_ordenes_abiertas(api,'COP261120C00160000'),[paquete])
        self.assertEqual(consultar_ordenes_abiertas(api,VLO),[])

    def test_pata_mleg_aplanada_con_contrato_completo_es_verificable(self):
        pata=dict(id='pata',status='new',order_class='mleg',symbol=COP,legs=None)
        api=SimpleNamespace(request=lambda *a,**k:[pata])
        self.assertEqual(consultar_ordenes_abiertas(api,COP),[pata])
        self.assertEqual(consultar_ordenes_abiertas(api,VLO),[])

    def test_padre_terminado_puede_tener_pata_mleg_abierta(self):
        padre=dict(status='filled',order_class='mleg',symbol=None,legs=[
            dict(status='new',order_class='mleg',symbol=COP,legs=None)])
        self.assertEqual(simbolos_abiertos(padre),{COP})

    def test_ordenes_cerradas_no_bloquean_aunque_api_las_devuelva(self):
        for status in ('filled','canceled','expired','rejected','replaced'):
            with self.subTest(status=status):
                api=SimpleNamespace(request=lambda *a,**k:[dict(status=status,symbol=VLO)])
                self.assertEqual(consultar_ordenes_abiertas(api,VLO),[])

    def test_salida_abierta_dentro_de_padre_filled_si_bloquea(self):
        padre=dict(status='filled',symbol=VLO,legs=[dict(status='new',symbol=VLO,id='salida')])
        api=SimpleNamespace(request=lambda *a,**k:[padre])
        self.assertEqual(consultar_ordenes_abiertas(api,VLO),[padre])

    def test_listado_incompleto_o_ilegible_no_se_confunde_con_ausencia(self):
        for respuesta in ([dict(status='new')],{},[dict(status='new',order_class='mleg')],
                          [dict(status='new',symbol=COP)]*500):
            with self.subTest(respuesta=str(respuesta)[:70]),self.assertRaises(ValueError):
                consultar_ordenes_abiertas(SimpleNamespace(request=lambda *a,**k:respuesta),VLO)


if __name__=='__main__':unittest.main()
