"""Evitar bloqueos artificiales sin mezclar curvas ni incluir las propias patas."""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from copy import deepcopy

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE));sys.path.insert(0,str(BASE/'08_Paper_trading/_api'))
import test_mejoras_modelo_bs as datos
from operativa_bs import calibrar
from referencia_paquetes import ReferenciasPaquetesBS
import butterfly


class ReferenciaComunTests(unittest.TestCase):
    def setUp(self):
        f=datos.SmileCruzadaTests();f.setUp()
        self.rows,self.cfg,self.now,self.r=f.rows,f.cfg,f.ahora,f.r
        self.patch_tasa=patch('ibt_mapf.tasa_libre_riesgo',return_value=(self.r,'test'))
        self.patch_tasa.start();self.addCleanup(self.patch_tasa.stop)

    def symbols(self,strikes=(95,100,105)):
        return [r['contract_symbol'] for k in strikes for r in self.rows if r['strike']==k and r['option_type']=='call']

    def test_referencia_de_paquete_no_depende_de_sus_patas_ni_sus_pares(self):
        symbols=self.symbols();a=ReferenciasPaquetesBS(self.rows,self.cfg,self.now).valuar(symbols)
        otras=deepcopy(self.rows)
        for row in otras:
            if row['strike'] in (95,100,105):row['bid']*=.4;row['ask']*=.4
        b=ReferenciasPaquetesBS(otras,self.cfg,self.now).valuar(symbols)
        self.assertEqual(a,b)
        self.assertEqual(a['referencia_calibracion']['strikes_excluidos'],[95.,100.,105.])
        self.assertTrue(all(float(p)>0 for p in a['precios_bs']))

    def test_un_grupo_insuficiente_no_bloquea_el_modelo_valido_del_otro(self):
        rows=deepcopy(self.rows)
        for r in rows:
            if int(r['strike'])%2==0 and r['strike'] not in (94,96,98,100):r['bid_size']=r['ask_size']=0
        with TemporaryDirectory() as tmp:ss=calibrar(rows,self.cfg,Path(tmp),self.now)
        buena=next(f for f in ss if f['strike']==94 and f['tipo']=='put')
        mala=next(f for f in ss if f['strike']==95 and f['tipo']=='put')
        self.assertTrue(buena['modelo_confiable'])
        self.assertFalse(mala['modelo_confiable'])

    def test_sin_entrenamiento_externo_no_habilita_un_paquete(self):
        rows=[r for r in self.rows if r['strike'] in (95,100,105)]
        with self.assertRaisesRegex(ValueError,'strikes externos'):
            ReferenciasPaquetesBS(rows,self.cfg,self.now).valuar(self.symbols())

    def test_misma_referencia_se_reutiliza_por_conjunto_de_strikes(self):
        c=ReferenciasPaquetesBS(self.rows,self.cfg,self.now)
        a=c.valuar(self.symbols());b=c.valuar(list(reversed(self.symbols())))
        self.assertEqual(c.ajustes,1)
        self.assertEqual(a['precios_bs'],list(reversed(b['precios_bs'])))

    def test_paquete_de_grupos_distintos_se_recalibra_en_lugar_de_bloquearlo(self):
        rows=deepcopy(self.rows)
        for r in rows:
            if r['option_type']=='call' and r['strike']==95:r['bid']+=1;r['ask']+=1
        cfg=dict(self.cfg,umbral_senal=0,p_be_max=.85,paquete_edge_min_usd=5,paquete_take_profit_usd=5)
        with TemporaryDirectory() as tmp:ss=calibrar(rows,cfg,Path(tmp),self.now)
        ps=butterfly.detectar_bs(rows,ss,cfg,self.now)
        target=set(self.symbols((95,100)))
        candidatos=[p for p in ps if set(p['symbols'])==target]
        self.assertTrue(candidatos)
        self.assertEqual(candidatos[0]['referencia_calibracion']['modelo_vol'],'smile_excluye_paquete')
        self.assertGreater(cfg['diagnostico_paquetes_bs']['ajustes_referencia_comun'],0)
        self.assertNotIn('referencias de calibracion distintas',cfg['diagnostico_paquetes_bs']['descartes'])

    def test_stop_elige_tick_factible_cuando_bid_no_es_multiplo_del_tick(self):
        from politica_salida import construir_politica_long
        p=construir_politica_long(7.30,7.23,7.28,7.42,dict(self.cfg,tomar_ganancia_long=False))
        self.assertAlmostEqual(float(p['stop_loss']),7.10)
        self.assertGreaterEqual(7.23-float(p['stop_loss']),.10)
        self.assertLessEqual(7.30-float(p['stop_loss']),7.30*.5)

    def test_correccion_de_tick_no_relaja_proteccion_persistida_ni_cap(self):
        from politica_salida import construir_politica_long
        for args in [(7.30,7.23,7.28,7.42,7.20),(.20,.11,.20,.50,None)]:
            with self.subTest(args=args),self.assertRaisesRegex(ValueError,'cap|holgura'):
                construir_politica_long(*args[:4],dict(self.cfg,tomar_ganancia_long=False),stop_plan=args[4])

    def test_objetivo_sigue_edge_neto_y_no_retorno_porcentual_arbitrario(self):
        from politica_salida import construir_politica_long
        from perfiles_paper import aplicar
        cfg=aplicar(self.cfg,'revisado')
        cfg['margen_modelo_precio']=.20
        p=construir_politica_long(10,9.8,10,10.8,cfg)
        self.assertEqual(cfg['ganancia_min_long_pct'],0.)
        self.assertLess(float(p['take_profit']),10.8-.2)
        self.assertGreater(float(p['objetivo_neto_usd']),0.)


if __name__=='__main__':unittest.main()
