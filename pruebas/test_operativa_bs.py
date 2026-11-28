"""Cambios operativos B&S: pruebas sin red ni credenciales."""
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
import tempfile
import unittest
from unittest.mock import Mock, patch
import json
import math
import importlib.util
import pandas as pd

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
sys.path.insert(0,str(BASE/'08_Paper_trading/_api'))
import butterfly as b
import paper_bot as bot
from test_butterfly import Fake
from plazos_opciones import permite_entrada, debe_cerrar, cierre_vencimiento
from operativa_bs import calibrar
from simulaciones.modelos import precio_bs
import ibt_mapf_parte2 as p2
from perfiles_paper import aplicar


class PaquetesBSTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.reg=bot.Registro(Path(self.tmp.name)/'reg.sqlite','test');self.addCleanup(self.reg.db.close)
        self.api=Fake()
        # Estos casos preservan el protocolo anterior; la política nueva y las
        # verticales payoff se prueban explícitamente en test_mejoras_*.
        self.cfg=dict(aplicar(p2.CONFIG,'activo'),max_edad_modelo_segundos=1200,
                      politica_salida_unificada=False,verticales_arbitraje=False,
                      freno_riesgo_activo=False,permitir_entradas_modelo=True,
                      butterfly_max_paquetes=None,butterfly_max_abiertas=None,butterfly_presupuesto_usd=None,
                      cerrar_paquetes_por_perdida=False,paquetes_sin_minimo=True)
        self.senales=[]
        for s,k,v in zip(self.api.symbols,[100,105,110],[5,3,2]):
            self.senales.append(dict(contrato=s,ticker='COP',tipo='call',venc=self.api.venc,strike=k,
                modelo_precio='bs',modelo_confiable=True,evaluable_entrada=True,arbol=v,lado='MANTENER',
                modelo_cotizacion_mas_antigua=self.api.now.isoformat()))

    def candidatas(self):return b.detectar_bs(self.api.rows(),self.senales,self.cfg,self.api.now)

    def abrir(self,enviar=True):
        return b.abrir(self.api,self.reg,self.candidatas(),self.cfg,'indicative',None,None,enviar)

    def test_butterfly_bs_incluye_ventas_en_una_sola_orden_con_garantia(self):
        salida=self.abrir()
        self.assertEqual(salida[0]['estado'],'new')
        self.assertGreater(float(salida[0]['garantia_reservada_usd']),0)
        self.assertEqual(len(self.api.posts),1)
        orden=self.api.posts[0]
        self.assertEqual(orden['order_class'],'mleg')
        self.assertEqual([l['position_intent'] for l in orden['legs']],['buy_to_open','sell_to_open','buy_to_open'])
        self.assertEqual([l['ratio_qty'] for l in orden['legs']],['1','2','1'])
        self.assertLessEqual(int(orden['qty']),10)

    def test_preview_no_reserva_ni_envia(self):
        self.assertEqual(self.abrir(False)[0]['estado'],'vista_previa')
        self.assertFalse(self.api.posts)
        self.assertFalse(b.Libro(self.reg).ordenes())

    def test_spread_se_evalua_completo_sin_senal_individual_vender(self):
        self.cfg.update(butterfly_habilitada=False,verticales_por_paquete=True)
        for f,v in zip(self.senales,[2.,1.5,1.2]):
            f.update(arbol=v,lado='MANTENER',evaluable_entrada=False,evaluable_paquete=True)
        self.api.quotes[self.api.symbols[0]].update(bp=1.99,ap=2.01)
        self.api.quotes[self.api.symbols[1]].update(bp=.99,ap=1.01)
        candidatas=self.candidatas()
        self.assertTrue(candidatas)
        self.assertTrue(all(p['clase_estrategia']=='venta_cubierta' for p in candidatas))
        self.assertTrue(all(float(p['ventaja_bs_usd'])>=self.cfg['butterfly_ganancia_min_usd'] for p in candidatas))
        resultado=b.abrir(self.api,self.reg,candidatas,self.cfg,'indicative',None,None,False)
        self.assertEqual(resultado[0]['estado'],'vista_previa')
        self.assertFalse(self.api.posts)

    def test_sync_indicative_30s_conserva_control_opra_y_frescura(self):
        self.cfg['feed_opciones']='indicative'
        self.api.quotes[self.api.symbols[0]]['t']=(self.api.now-timedelta(seconds=10)).isoformat()
        self.assertTrue(self.candidatas())
        self.cfg['feed_opciones']='opra'
        self.assertEqual(self.candidatas(),[])
        self.cfg['feed_opciones']='indicative'
        self.api.quotes[self.api.symbols[0]]['t']=(self.api.now-timedelta(seconds=31)).isoformat()
        self.assertEqual(self.candidatas(),[])
        self.cfg['butterfly_desfase_indicative_segundos']=120
        self.api.quotes[self.api.symbols[0]]['t']=(self.api.now-timedelta(seconds=61)).isoformat()
        self.assertEqual(self.candidatas(),[])

    def test_nivel_dos_bloquea_ventas_y_butterflies(self):
        self.api.level=2
        self.assertEqual(self.abrir()[0]['estado'],'bloqueado_cuenta_o_nivel_3')
        self.assertFalse(self.api.posts)

    def test_modelo_viejo_no_genera_paquete(self):
        for f in self.senales:f['modelo_cotizacion_mas_antigua']=(self.api.now-timedelta(hours=1)).isoformat()
        self.assertEqual(self.candidatas(),[])
        self.assertIn('Modelo B&S del paquete desactualizado',self.cfg['diagnostico_paquetes_bs']['descartes'])

    def test_revalida_edge_bs_con_quote_nueva(self):
        candidatas=self.candidatas()
        self.api.quotes[self.api.symbols[0]].update(bp=8,ap=8.02)
        salida=b.abrir(self.api,self.reg,candidatas,self.cfg,'indicative',None,None,True)
        self.assertFalse(self.api.posts)
        self.assertIn('desaparecio',salida[0]['motivo'])

    def test_venta_call_es_vertical_de_credito_cubierto(self):
        self.cfg['butterfly_habilitada']=False
        self.api.quotes[self.api.symbols[0]].update(bp=4,ap=4.02)
        self.senales[0].update(lado='VENDER',arbol=3)
        self.senales[1]['arbol']=1
        salida=self.abrir()
        self.assertEqual(salida[0]['estrategia'],'venta_cubierta')
        orden=self.api.posts[0]
        self.assertEqual(len(orden['legs']),2)
        self.assertLess(float(orden['limit_price']),0)
        self.assertEqual([l['position_intent'] for l in orden['legs']],['sell_to_open','buy_to_open'])
        self.assertGreater(float(salida[0]['garantia_reservada_usd']),0)

    def test_venta_no_se_envia_si_falta_proteccion(self):
        self.cfg['butterfly_habilitada']=False
        self.senales=[self.senales[0]]
        self.senales[0]['lado']='VENDER'
        self.assertEqual(self.candidatas(),[])
        self.assertFalse(self.api.posts)

    def test_venta_put_compra_proteccion_de_strike_inferior(self):
        self.cfg['butterfly_habilitada']=False
        viejos=list(self.api.symbols)
        self.api.symbols=[s.replace('C','P') for s in viejos]
        self.api.quotes={s:self.api.quotes[v] for s,v in zip(self.api.symbols,viejos)}
        rows=self.api.rows()
        for r in rows:r['option_type']='put'
        self.api.rows=lambda:rows
        for f,s in zip(self.senales,self.api.symbols):f.update(contrato=s,tipo='put')
        self.senales[0]['arbol']=.7
        self.senales[1].update(lado='VENDER',arbol=.8)
        original=self.api.request
        def request(path,*args,**kwargs):
            res=original(path,*args,**kwargs)
            if path.startswith('/v2/options/contracts/'):res['type']='put'
            return res
        self.api.request=request
        salida=self.abrir()
        self.assertEqual(salida[0]['estado'],'new')
        patas=self.api.posts[0]['legs']
        self.assertEqual(patas[0]['symbol'],self.api.symbols[1])
        self.assertEqual(patas[1]['symbol'],self.api.symbols[0])
        self.assertEqual(patas[1]['position_intent'],'buy_to_open')

    def test_paquete_no_se_duplica_y_cierra_patas_juntas(self):
        # Este caso valida cierre atómico con TP fijo, no fracción de convergencia.
        self.cfg['paquetes_sin_minimo']=False
        self.abrir();self.abrir()
        self.assertEqual(len(self.api.posts),1)
        self.api.fill(qty=int(self.api.posts[0]['qty']))
        self.api.quotes[self.api.symbols[1]].update(bp=.8,ap=.82)
        salida=b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertTrue(salida[0]['enviado'])
        self.assertEqual(self.api.posts[1]['order_class'],'mleg')

    def test_asignacion_bloquea_nuevas_aperturas(self):
        self.abrir();self.api.fill(qty=int(self.api.posts[0]['qty']))
        self.api.positions.pop()
        salida=self.abrir()
        self.assertEqual(salida[0]['estado'],'bloqueado_asignacion_o_posicion_ajena')
        self.assertEqual(len(self.api.posts),1)

    def correr_ciclo(self, *, enviar=False, recalibrar=None):
        import salidas
        spec=importlib.util.spec_from_file_location('api_bs_test',BASE/'08_Paper_trading/api_alpaca.py')
        api=importlib.util.module_from_spec(spec);spec.loader.exec_module(api)
        original=self.api.request
        def request(path,*args,**kwargs):
            res=original(path,*args,**kwargs)
            if path=='/v2/account':res['id']='test'
            return res
        self.api.request=request
        cfg=dict(self.cfg,cobertura_delta=False,enviar_cobertura=False,salida_simple=True)
        tmp=Path(self.tmp.name);paper=tmp/'08_Paper_trading';paper.mkdir()
        with patch.object(api,'BASE',paper),patch.object(api.bot,'BASE',paper),patch.object(api.bot,'STOP',paper/'STOP'),patch.object(api,'ClientePaper',return_value=self.api),patch.object(salidas,'RAIZ',tmp):
            api.ejecutar(cfg,modo='paper',enviar=enviar,cuenta_esperada='test',feed='indicative',presupuesto=None,
                max_trades=None,contratos=None,ciclos=1,intervalo=30,
                descargar=lambda *a:self.api.rows(),recalibrar=recalibrar if recalibrar is not None else lambda *a:self.senales)
        detalle=next(paper.glob('corridas_api/*/detalle'))
        return json.loads((detalle/'resultado.json').read_text()),detalle

    def test_integracion_busca_bs_y_arbitraje_en_el_mismo_ciclo(self):
        self.assertTrue(self.cfg['butterfly_modelo_bs'])
        self.assertTrue(self.cfg['butterfly_arbitraje'])
        estado,detalle=self.correr_ciclo()
        self.assertGreater(estado['paquetes_detectados'],0)
        self.assertEqual(estado['butterflies_arbitraje_detectadas'],1)
        self.assertEqual(estado['butterflies'][0]['estado'],'vista_previa')
        self.assertGreater(estado['busqueda_paquetes']['analizadas']['butterfly'],0)
        # Una misma combinación encontrada por ambos detectores se evalúa una
        # sola vez y conserva la fuente payoff independiente del modelo.
        self.assertEqual({d['busqueda'] for d in estado['butterflies']},{'arbitraje_payoff'})
        self.assertEqual(len(json.loads((detalle/'butterflies_arbitraje.json').read_text())),1)
        self.assertEqual(len(json.loads((detalle/'paquetes_bs.json').read_text())),estado['paquetes_detectados'])
        resumen=(detalle.parent/'RESUMEN.txt').read_text(encoding='utf-8')
        self.assertIn('Paquetes del modelo detectados:',resumen)
        self.assertIn('Inconsistencias de precios en paquetes: 1 candidatas',resumen)
        # Las mismas patas pueden aparecer en ambos detectores, pero comparten
        # una sola reserva incluso cuando solo se muestra la vista previa.
        self.assertEqual(sum(d['estado']=='vista_previa' for d in estado['butterflies']),1)
        self.assertFalse(self.api.posts)

    def test_coincidencia_de_ambas_busquedas_envia_una_sola_orden_simulada(self):
        estado,_=self.correr_ciclo(enviar=True)
        self.assertGreater(estado['paquetes_detectados'],0)
        self.assertEqual(estado['butterflies_arbitraje_detectadas'],1)
        self.assertEqual(len(self.api.posts),1)
        self.assertEqual(sum(bool(d.get('enviado')) for d in estado['butterflies']),1)
        self.assertEqual(len(estado['butterflies']),1)
        self.assertEqual(estado['butterflies'][0]['busqueda'],'arbitraje_payoff')

    def test_ambas_busquedas_abren_paquetes_distintos_en_el_mismo_ciclo(self):
        otra=Fake()
        anteriores=list(otra.symbols)
        otra.symbols=[s.replace('COP','EOG') for s in anteriores]
        otra.quotes={s:otra.quotes[v] for s,v in zip(otra.symbols,anteriores)}
        # EOG tiene ventaja contra B&S, pero no inconsistencia de payoff.
        otra.quotes[otra.symbols[1]].update(bp=.59,ap=.61)
        filas_otra=[dict(r,underlying='EOG') for r in otra.rows()]
        self.assertEqual(b.detectar(filas_otra,self.cfg,otra.now),[])
        self.senales.extend(dict(f,contrato=s,ticker='EOG') for f,s in zip(list(self.senales),otra.symbols))
        filas=self.api.rows()+filas_otra
        self.api.rows=lambda:filas
        self.api.quotes.update(otra.quotes)
        original=self.api.request
        def request(path,*args,**kwargs):
            if path.startswith('/v2/options/contracts/EOG'):
                return dict(otra.request(path,*args,**kwargs),underlying_symbol='EOG')
            return original(path,*args,**kwargs)
        self.api.request=request
        estado,_=self.correr_ciclo(enviar=True)
        enviadas=[d for d in estado['butterflies'] if d.get('enviado')]
        self.assertEqual(len(self.api.posts),2)
        self.assertEqual({(d['ticker'],d['busqueda']) for d in enviadas},
                         {('COP','arbitraje_payoff'),('EOG','modelo_bs')})

    def test_arbitraje_sigue_disponible_si_falla_calibracion_bs(self):
        modelo=Mock(side_effect=ValueError('calibracion sintetica fallida'))
        estado,_=self.correr_ciclo(recalibrar=modelo)
        modelo.assert_called_once()
        self.assertEqual(estado['error_calibracion'],'calibracion sintetica fallida')
        self.assertEqual(estado['paquetes_detectados'],0)
        self.assertEqual(estado['butterflies_arbitraje_detectadas'],1)
        self.assertEqual(estado['butterflies'][0]['estado'],'vista_previa')
        self.assertEqual(estado['butterflies'][0]['busqueda'],'arbitraje_payoff')
        self.assertFalse(self.api.posts)

    def test_apagar_arbitraje_conserva_busqueda_bs(self):
        self.cfg['butterfly_arbitraje']=False
        estado,detalle=self.correr_ciclo()
        self.assertFalse(estado['busqueda_butterfly_arbitraje'])
        self.assertEqual(json.loads((detalle/'butterflies_arbitraje.json').read_text()),[])
        self.assertGreater(estado['paquetes_detectados'],0)
        self.assertEqual(estado['butterflies'][0]['estado'],'vista_previa')
        self.assertTrue(all(d['busqueda']=='modelo_bs' for d in estado['butterflies']))


class PlazosBSTests(unittest.TestCase):
    def test_hoy_hasta_fecha_maxima_y_cierre_intradiario(self):
        ahora=datetime(2026,10,27,17,tzinfo=timezone.utc) # 13:00 NY
        cfg=dict(p2.CONFIG)
        self.assertTrue(permite_entrada('2026-10-27',cfg,ahora))
        self.assertTrue(permite_entrada('2026-11-06',cfg,ahora))
        self.assertTrue(permite_entrada('2026-12-18',cfg,ahora))
        self.assertFalse(permite_entrada('2026-12-19',cfg,ahora))
        self.assertFalse(permite_entrada('2026-10-26',cfg,ahora))
        self.assertFalse(permite_entrada('2026-10-27',cfg,ahora+timedelta(hours=2)))
        self.assertTrue(debe_cerrar('2026-10-27',cfg,ahora+timedelta(hours=2)))

    def test_usa_cierre_real_del_clock_en_sesion_corta(self):
        cfg=dict(p2.CONFIG,cierre_sesion='2026-11-27T18:00:00Z')
        ahora=datetime(2026,11,27,17,tzinfo=timezone.utc)
        self.assertFalse(permite_entrada('2026-11-27',cfg,ahora))
        self.assertTrue(debe_cerrar('2026-11-27',cfg,ahora))

    def test_calibracion_bs_no_construye_arbol_y_cubre_varios_vencimientos(self):
        ahora=datetime(2026,10,27,15,tzinfo=timezone.utc)
        rows=[]
        for venc in ('2026-10-30','2026-11-06','2026-12-18'):
            T=(cierre_vencimiento(venc)-ahora).total_seconds()/(365*86400)
            F=100*math.exp(.04*T)
            for k in range(90,111):
                for tipo in ('call','put'):
                    precio=precio_bs(100,F,k,.04,.35,T,tipo)
                    if precio<.02:continue
                    rows.append(dict(underlying='COP',expiration_date=venc,option_type=tipo,strike=k,
                        contract_symbol=f"COP{venc.replace('-','')[2:]}{tipo[0].upper()}{k*1000:08}",
                        bid=precio*.99,ask=precio*1.01,bid_size=30,ask_size=30,daily_volume=20,
                        quote_date='2026-10-27',underlying_close=100,quote_timestamp=ahora.isoformat(),
                        underlying_timestamp=ahora.isoformat(),source_feed='Alpaca indicative'))
        # Un ala ajena al ajuste no debe envejecer todas las deltas del ticker.
        rows.append(dict(rows[0],strike=1,contract_symbol='COP261030P00001000',option_type='put',
                         quote_timestamp=(ahora-timedelta(seconds=1000)).isoformat()))
        with tempfile.TemporaryDirectory() as tmp,patch.object(p2.parte1,'tasa_libre_riesgo',return_value=(.04,'test')),patch.object(p2.parte1,'procesar',side_effect=AssertionError('IBT prohibido')):
            filas=calibrar(rows,dict(p2.CONFIG,tickers=['COP']),Path(tmp),ahora)
        self.assertEqual({f['venc'] for f in filas if f['evaluable_entrada']},{'2026-10-30','2026-11-06','2026-12-18'})
        self.assertEqual({f['modelo_precio'] for f in filas},{'bs'})
        self.assertTrue(all(f['margen_numerico']==0 for f in filas))
        self.assertTrue(all(pd.Timestamp(f['modelo_cotizacion_mas_antigua'])==pd.Timestamp(ahora) for f in filas if f['evaluable_entrada']))
        json.dumps(filas,allow_nan=False)


if __name__=='__main__':unittest.main()
