"""Integración de las cinco búsquedas, trazabilidad y vigilancia sin red."""
from pathlib import Path
from tempfile import TemporaryDirectory
import importlib.util
import json
import sys
import unittest
from unittest.mock import patch

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
sys.path.insert(0,str(BASE/'08_Paper_trading/_api'))
from supervision_ciclo import RevisorPeriodico,ErrorSupervision
from estrategias_paper import resumen_busquedas
import ibt_mapf_parte2 as p2
import salidas
from test_butterfly import Fake


class VigilanciaTests(unittest.TestCase):
    def test_intervalo_no_reentra_y_error_bloquea_analisis(self):
        clock=[0.];calls=[]
        def revision():
            calls.append(clock[0])
            watcher()  # No reentrar en el journal durante la propia revisión.
        watcher=RevisorPeriodico(revision,5,lambda:clock[0])
        watcher();self.assertEqual(calls,[])
        clock[0]=5;watcher();watcher()
        self.assertEqual(calls,[5])
        watcher.revisar=lambda:(_ for _ in ()).throw(ConnectionError('broker sin respuesta'))
        clock[0]=11
        with self.assertRaises(ErrorSupervision):watcher()
        self.assertFalse(watcher.en_revision)


class CorridaConjuntaTests(unittest.TestCase):
    def ejecutar(self,error_modelo=False):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        root=Path(temp.name);paper=root/'08_Paper_trading';paper.mkdir()
        spec=importlib.util.spec_from_file_location('api_conjunta_mejoras',BASE/'08_Paper_trading/api_alpaca.py')
        api=importlib.util.module_from_spec(spec);spec.loader.exec_module(api)
        fake=Fake();original=fake.request
        def request(path,*args,**kwargs):
            data=original(path,*args,**kwargs)
            if path=='/v2/account':data['id']='test'
            return data
        fake.request=request
        cfg=dict(p2.CONFIG,cobertura_delta=False,enviar_cobertura=False,salida_simple=True,
                 seguimiento_segundos=0,diagnostico_paquetes_bs={'ciclo_previo':'no copiar'},
                 freno_riesgo_activo=False,permitir_entradas_modelo=True)
        s=[dict(contrato='individual',ticker='COP',lado='COMPRAR',riesgo_aprobado=True)]
        def paquete(name,patas,modelo=False):
            return dict(id=name,ticker='COP',symbols=[name+str(i) for i in range(patas)],
                        modelo_precio='bs' if modelo else 'payoff',clase_estrategia='butterfly' if patas==3 else 'venta_cubierta')
        payoff=[paquete('payoff2',2),paquete('payoff3',3)]
        modelos=[paquete('modelo2',2,True),paquete('modelo3',3,True)]
        received=[];callback_seen=[]
        def descargar(client,c,feed,destino,revisar=None):
            callback_seen.append(callable(revisar));revisar()
            return fake.rows()
        def calibrar(rows,c,destino,revisar=None):
            callback_seen.append(callable(revisar));revisar()
            if error_modelo:raise ValueError('modelo sin calidad')
            return s
        def abrir(client,registro,paquetes,*args):
            received.extend(paquetes)
            return []
        with patch.object(api,'BASE',paper),patch.object(api.bot,'BASE',paper),patch.object(api.bot,'STOP',paper/'STOP'),\
             patch.object(api,'ClientePaper',return_value=fake),patch.object(api.bot,'seguimiento'),\
             patch.object(api,'supervisar',return_value=[]),patch.object(api.butterfly,'supervisar',return_value=[]),\
             patch.object(api.butterfly,'detectar',return_value=payoff),patch.object(api.butterfly,'detectar_bs',return_value=modelos if not error_modelo else []),\
             patch.object(api.butterfly,'abrir',side_effect=abrir),patch.object(api.bot,'reevaluar_pendientes',return_value=[]),\
             patch.object(api.butterfly,'reevaluar_pendientes',return_value=[]),patch.object(api.bot,'enviar_candidatas',return_value=[]),\
             patch.object(salidas,'RAIZ',root):
            api.ejecutar(cfg,modo='paper',enviar=False,cuenta_esperada='test',feed='indicative',
                presupuesto=None,max_trades=None,contratos=None,ciclos=1,intervalo=0,descargar=descargar,recalibrar=calibrar)
        detalle=next(paper.glob('corridas_api/*/detalle'))
        return json.loads((detalle/'resultado.json').read_text()),detalle,received,fake,callback_seen

    def test_mismo_ciclo_revisa_cinco_familias_y_no_confunde_patas_con_tesis(self):
        estado,detalle,candidatas,fake,callbacks=self.ejecutar()
        self.assertEqual(len(candidatas),4)
        self.assertEqual(len(estado['busquedas']),5)
        self.assertTrue(all(f['habilitada'] for f in estado['busquedas'].values()))
        self.assertEqual([f['candidatas'] for f in estado['busquedas'].values()],[1,1,1,1,1])
        self.assertEqual(callbacks,[True,True])
        self.assertNotIn('diagnostico_paquetes_bs',json.loads((detalle/'parametros.json').read_text())['modelo'])
        self.assertTrue((detalle/'inconsistencias_precio.json').exists())
        resumen=(detalle.parent/'RESUMEN.txt').read_text(encoding='utf-8')
        for texto in ['2 patas = vertical','3 patas = butterfly','BUSQUEDAS EN ESTA MISMA CORRIDA']:
            self.assertIn(texto,resumen)
        self.assertFalse(fake.posts)

    def test_fallo_modelo_no_elimina_inconsistencias_independientes(self):
        estado,detalle,candidatas,fake,callbacks=self.ejecutar(True)
        self.assertEqual(len(candidatas),2)
        self.assertEqual(estado['error_calibracion'],'modelo sin calidad')
        self.assertEqual(estado['busquedas']['inconsistencia_vertical']['candidatas'],1)
        self.assertEqual(estado['busquedas']['modelo_individual']['candidatas'],0)
        self.assertFalse(fake.posts)


if __name__=='__main__':unittest.main()
