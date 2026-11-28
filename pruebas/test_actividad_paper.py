"""Mas oportunidades con volumen ausente; calidad y volumen conocido se respetan."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import math
import sys
import unittest

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
import ibt_mapf_parte2 as p2
from operativa_bs import calibrar
from plazos_opciones import cierre_vencimiento
from simulaciones.modelos import precio_bs
from perfiles_paper import aplicar


class ActividadPaperTests(unittest.TestCase):
    def setUp(self):
        self.ahora=datetime(2026,10,30,15,tzinfo=timezone.utc)
        self.venc='2026-11-20'
        T=(cierre_vencimiento(self.venc)-self.ahora).total_seconds()/(365*86400)
        F=100*math.exp(.04*T)
        self.rows=[]
        for k in range(90,111):
            for tipo in ('call','put'):
                precio=precio_bs(100,F,k,.04,.35,T,tipo)
                if tipo=='call' and k==100:precio*=.90
                self.rows.append(dict(underlying='COP',expiration_date=self.venc,
                    option_type=tipo,strike=k,contract_symbol=f'COP261120{tipo[0].upper()}{k*1000:08}',
                    bid=precio*.99,ask=precio*1.01,bid_size=30,ask_size=30,daily_volume=None,
                    quote_date='2026-10-30',underlying_close=100,source_feed='Alpaca indicative',
                    quote_timestamp=self.ahora.isoformat(),underlying_timestamp=self.ahora.isoformat()))

    def senal(self,**cambios):
        # Aislar la hipótesis histórica del perfil activo de los frenos de apertura.
        cfg=dict(aplicar(p2.CONFIG,'activo'),tickers=['COP'],freno_riesgo_activo=False,
                 permitir_entradas_modelo=True,riesgo_por_trade=None,riesgo_total_max=None,max_contratos=None)
        cfg.update(cambios)
        with TemporaryDirectory() as tmp,patch.object(p2.parte1,'tasa_libre_riesgo',return_value=(.04,'test')):
            filas=calibrar(self.rows,cfg,Path(tmp),self.ahora)
        return next(f for f in filas if f['tipo']=='call' and f['strike']==100)

    def test_volumen_ausente_permite_compra_con_quote_liquida_y_modelo_valido(self):
        fila=self.senal()
        self.assertEqual(fila['lado'],'COMPRAR')
        self.assertTrue(fila['modelo_confiable'])
        self.assertFalse(fila['volumen_observado'])
        fila=self.senal(volumen_desconocido_permitido=False)
        self.assertEqual(fila['lado'],'MANTENER')
        self.assertEqual(fila['motivo_senal'],'volumen del dia no disponible')

    def test_cero_observado_sigue_bloqueando_y_volumen_positivo_habilita(self):
        for r in self.rows:r['daily_volume']=0
        fila=self.senal()
        self.assertTrue(fila['volumen_observado'])
        self.assertEqual(fila['lado'],'MANTENER')
        self.assertEqual(fila['motivo_senal'],'volumen del dia insuficiente')
        for r in self.rows:r['daily_volume']=10
        self.assertEqual(self.senal()['lado'],'COMPRAR')

    def test_liquidez_y_costos_siguen_filtrando_con_volumen_ausente(self):
        fila=self.senal(ganancia_min_entrada_usd=1000.)
        self.assertEqual(fila['lado'],'MANTENER')
        self.assertIn('costos',fila['motivo_senal'])
        for r in self.rows:r['bid_size']=r['ask_size']=1
        fila=self.senal(liq_prof_calib=1)
        self.assertEqual(fila['lado'],'MANTENER')
        self.assertEqual(fila['motivo_senal'],'profundidad insuficiente')

    def test_cli_activo_restaura_stops_y_acorta_espera(self):
        with patch('alpaca_parte2.ejecutar') as ejecutar:
            p2.cli(['--modo','paper','--no-enviar'])
        cfg=ejecutar.call_args.args[0]
        self.assertTrue(cfg['cerrar_por_perdida'])
        self.assertTrue(cfg['filtros_salida'])
        self.assertEqual(cfg['confirmaciones_stop'],2)
        self.assertEqual(ejecutar.call_args.kwargs['intervalo'],10)
        self.assertEqual(cfg['reevaluar_pendientes_segundos'],30)


if __name__=='__main__':unittest.main()
