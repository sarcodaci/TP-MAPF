"""Avance visible durante una apertura lenta, sin red ni ordenes reales."""
from contextlib import ExitStack,redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'pruebas')]
from test_intervalo_paper import api,Reloj
import salidas


class ProgresoTests(unittest.TestCase):
    def test_avisa_etapa_y_latido_aunque_detalles_vayan_al_log(self):
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            root=Path(tmp);paper=root/'08_Paper_trading';paper.mkdir()
            reloj=Reloj();stdout=io.StringIO();observado={};orden=[]
            cfg=dict(estrategia_paper='modelo_cubierto',tickers=['COP'],cobertura_delta=False,
                     enviar_cobertura=False,butterfly_habilitada=False,seguimiento_segundos=0,
                     salida_simple=True,ventas_garantizadas=True)
            class Cliente:
                def request(self,path):
                    if path=='/v2/clock':return dict(is_open=True)
                    raise AssertionError('REST inesperado '+path)
            def abrir(*args,revisar=None):
                orden.append('paquetes')
                self.assertIsNotNone(revisar)
                reloj.actual+=11
                revisar()
                observado.update(json.loads((paper/'estado_api.json').read_text(encoding='utf-8')))
                return []
            def compras(*args):
                orden.append('compras')
                return []
            def ventas(*args):
                orden.append('ventas')
                return []
            for obj,nombre,valor in (
                (api,'BASE',paper),(api.bot,'BASE',paper),(api.bot,'STOP',paper/'STOP'),
                (salidas,'RAIZ',root),
                (api,'ClientePaper',lambda *args:Cliente()),
                (api.bot,'validar_cuenta',lambda *args:dict(id='cuenta-falsa',status='ACTIVE',options_trading_level=3)),
                (api.bot,'seguimiento',lambda *args,**kwargs:[]),
                (api,'supervisar',lambda *args:[]),
                (api.butterfly,'supervisar',lambda *args:[]),
                (api.ventas_garantizadas,'supervisar',lambda *args:[]),
                (api.bot,'reevaluar_pendientes',lambda *args:[]),
                (api.butterfly,'reevaluar_pendientes',lambda *args:[]),
                (api.butterfly,'abrir',abrir),
                (api.butterfly,'reserva_y_contratos',lambda *args:(0,set(),0)),
                (api.bot,'enviar_candidatas',compras),
                (api.ventas_garantizadas,'enviar',ventas),
                (api.time,'monotonic',reloj.monotonic),(api.time,'sleep',reloj.sleep)):
                stack.enter_context(patch.object(obj,nombre,valor))
            stack.enter_context(patch('comprar_alpaca.urlopen',side_effect=AssertionError('Red prohibida')))
            with redirect_stdout(stdout):
                api.ejecutar(cfg,modo='paper',enviar=False,cuenta_esperada='cuenta-falsa',
                            feed='indicative',presupuesto=None,max_trades=None,contratos=None,
                            ciclos=1,intervalo=10,descargar=lambda *args:[],recalibrar=lambda *args:[])
            texto=stdout.getvalue()
            self.assertEqual(orden,['compras','ventas','paquetes'])
            self.assertIn('Descargando cotizaciones...',texto)
            self.assertIn('Validando y enviando paquetes...',texto)
            self.assertIn('Sigue en curso: Validando y enviando paquetes (11s).',texto)
            self.assertIn('Validando y enviando paquetes completado (11.0s; 0 consultas).',texto)
            self.assertEqual(observado['etapa_actual'],'entradas_paquetes')
            self.assertTrue(observado['en_proceso'])
            self.assertEqual(observado['segundos_etapa'],11)
            final=json.loads((paper/'estado_api.json').read_text(encoding='utf-8'))
            self.assertFalse(final['en_proceso'])
            self.assertEqual(final['etapa_actual'],'ciclo_completado')


if __name__=='__main__':unittest.main()
