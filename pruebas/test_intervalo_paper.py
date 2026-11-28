"""Cadencia PAPER con reloj simulado: sin credenciales, red ni ordenes."""
from contextlib import ExitStack, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
spec=importlib.util.spec_from_file_location('api_intervalo_paper',BASE/'08_Paper_trading/api_alpaca.py')
api=importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


class Reloj:
    def __init__(self):
        self.actual=100.
        self.esperas=[]

    def monotonic(self):
        return self.actual

    def sleep(self,segundos):
        self.esperas.append(segundos)
        self.actual+=segundos


class IntervaloPaperTests(unittest.TestCase):
    def correr(self,trabajos=(2.,2.),*,seguimiento=90,ciclos=None,continuo=False,
               fallar=False,revision_segundos=0.,detener_espera=False):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        root=Path(temp.name);paper=root/'08_Paper_trading';paper.mkdir()
        reloj=Reloj();inicios=[];revisiones=[]
        cfg=dict(estrategia_paper='modelo_cubierto',tickers=['COP'],cobertura_delta=False,
                 enviar_cobertura=False,butterfly_habilitada=False,seguimiento_segundos=seguimiento,
                 monitoreo_continuo=continuo,continuar_si_falla_datos=True)
        def descargar(*args):
            inicios.append(reloj.actual)
            reloj.actual+=trabajos[min(len(inicios)-1,len(trabajos)-1)]
            if fallar:raise ConnectionError('fuente simulada')
            if continuo and len(inicios)>=len(trabajos):
                (paper/'STOP').touch()
            return []
        def calibrar(*args):
            reloj.actual+=2.
            return []
        def revisar(*args,**kwargs):
            revisiones.append(reloj.actual)
            reloj.actual+=revision_segundos
            return []
        def sleep(segundos):
            reloj.sleep(segundos)
            if detener_espera:(paper/'STOP').touch()
        class ClienteFalso:
            def request(self,path):
                if path=='/v2/clock':return {'is_open':True}
                raise AssertionError(f'REST inesperado: {path}')
        cuenta=dict(id='cuenta-falsa',status='ACTIVE',options_trading_level=3)
        with ExitStack() as stack:
            for obj,nombre,valor in (
                (api,'BASE',paper),(api.bot,'BASE',paper),(api.bot,'STOP',paper/'STOP'),
                (api,'ClientePaper',lambda *args:ClienteFalso()),
                (api.bot,'validar_cuenta',lambda *args:cuenta),
                (api.bot,'seguimiento',revisar),(api,'supervisar',lambda *args:[]),
                (api.butterfly,'supervisar',lambda *args:[]),
                (api.bot,'reevaluar_pendientes',lambda *args:[]),
                (api.butterfly,'reevaluar_pendientes',lambda *args:[]),
                (api.butterfly,'abrir',lambda *args:[]),
                (api.butterfly,'reserva_y_contratos',lambda *args:(0,set(),0)),
                (api.bot,'enviar_candidatas',lambda *args:[]),
                (api.time,'monotonic',reloj.monotonic),(api.time,'sleep',sleep)):
                stack.enter_context(patch.object(obj,nombre,valor))
            stack.enter_context(patch('comprar_alpaca.urlopen',side_effect=AssertionError('Red prohibida')))
            stack.enter_context(redirect_stdout(io.StringIO()))
            api.ejecutar(cfg,modo='paper',enviar=True,cuenta_esperada='cuenta-falsa',feed='indicative',
                presupuesto=None,max_trades=None,contratos=None,
                ciclos=len(trabajos) if ciclos is None else ciclos,intervalo=10,
                descargar=descargar,recalibrar=calibrar)
        estados=[json.loads(p.read_text()) for p in sorted(paper.glob('corridas_api/*/resultado.json'))]
        return reloj,inicios,revisiones,estados

    def test_intervalo_cuenta_trabajo_y_no_agrega_seguimiento_entre_ciclos(self):
        reloj,inicios,revisiones,estados=self.correr(seguimiento=90)
        self.assertEqual(inicios,[100.,110.])
        self.assertEqual(reloj.actual,204.)  # Vigilancia final de 90s, una sola vez.
        self.assertEqual(estados[0]['rendimiento']['duracion_trabajo_segundos'],4.)
        self.assertEqual(estados[1]['rendimiento']['intervalo_real_segundos'],10.)
        self.assertEqual(estados[0]['rendimiento']['espera_programada_segundos'],6.)
        self.assertEqual(estados[0]['tiempos_segundos']['descarga'],2.)
        self.assertEqual(estados[0]['tiempos_segundos']['calibracion'],2.)
        self.assertIn(109.,revisiones)  # Se conservan revisiones durante la espera.

    def test_trabajo_largo_empieza_enseguida_sin_superponer_ni_recuperar_ticks(self):
        reloj,inicios,_,estados=self.correr((23.,1.,1.),seguimiento=0)
        self.assertEqual(inicios,[100.,125.,135.])
        self.assertEqual(reloj.actual,138.)
        self.assertEqual(estados[0]['rendimiento']['exceso_intervalo_segundos'],15.)
        self.assertEqual(estados[1]['rendimiento']['intervalo_real_segundos'],25.)
        self.assertEqual(estados[2]['rendimiento']['intervalo_real_segundos'],10.)

    def test_ciclo_unico_conserva_seguimiento_final_fuera_del_tiempo_de_trabajo(self):
        reloj,inicios,revisiones,estados=self.correr((2.,),seguimiento=12)
        self.assertEqual(inicios,[100.])
        self.assertEqual(reloj.actual,116.)
        self.assertGreater(len(revisiones),2)
        self.assertEqual(estados[0]['rendimiento']['duracion_trabajo_segundos'],4.)
        self.assertIsNone(estados[0]['rendimiento']['intervalo_real_segundos'])

    def test_seguimiento_final_corto_revisa_inmediatamente_despues_de_entradas(self):
        for segundos in (1,5):
            with self.subTest(segundos=segundos):
                reloj,inicios,revisiones,estados=self.correr((2.,),seguimiento=segundos)
                self.assertEqual(inicios,[100.])
                # Inicial, previa a las entradas individuales y posterior al envio.
                self.assertEqual(revisiones,[100.,104.,104.])
                self.assertEqual(reloj.actual,104.+segundos)
                self.assertEqual(estados[0]['rendimiento']['duracion_trabajo_segundos'],4.)

    def test_revision_final_consume_el_plazo_de_seguimiento(self):
        reloj,_,revisiones,estados=self.correr((2.,),seguimiento=5,revision_segundos=2)
        self.assertEqual(revisiones,[100.,106.,108.])
        self.assertEqual(reloj.actual,113.)  # 108+5; la revision no agrega otros 2s.
        self.assertEqual(estados[0]['rendimiento']['duracion_trabajo_segundos'],8.)

    def test_falla_datos_usa_el_mismo_plazo_sin_seguimiento_extra(self):
        reloj,inicios,_,estados=self.correr((2.,2.),fallar=True)
        self.assertEqual(inicios,[100.,110.])
        self.assertEqual(reloj.actual,112.)
        self.assertTrue(all(e['entradas_bloqueadas'] for e in estados))
        self.assertEqual(estados[0]['rendimiento']['duracion_trabajo_segundos'],2.)

    def test_continuo_no_suma_seguimiento_y_respeta_detener(self):
        reloj,inicios,_,estados=self.correr((2.,2.),continuo=True,seguimiento=90)
        self.assertEqual(inicios,[100.,110.])
        self.assertEqual(reloj.actual,114.)
        self.assertEqual(estados[-1]['rendimiento']['intervalo_real_segundos'],10.)

    def test_detener_durante_espera_no_inicia_otra_descarga(self):
        reloj,inicios,_,_=self.correr((2.,2.),continuo=True,detener_espera=True)
        self.assertEqual(inicios,[100.])
        self.assertEqual(reloj.actual,109.)

    def test_tiempo_supervision_integra_el_presupuesto_del_ciclo(self):
        reloj,inicios,_,estados=self.correr((2.,2.),seguimiento=0,revision_segundos=2)
        self.assertEqual(inicios,[102.,112.])
        self.assertEqual(estados[0]['rendimiento']['duracion_trabajo_segundos'],8.)
        self.assertEqual(estados[0]['rendimiento']['supervision_segundos'],4.)
        self.assertEqual(reloj.actual,118.)


if __name__=='__main__':unittest.main()
