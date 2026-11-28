"""Casos sinteticos: no se conectan a Alpaca."""
import sys
from pathlib import Path
import unittest
import tempfile
import sqlite3
import json
import hashlib
from datetime import datetime, timedelta, timezone
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'08_Paper_trading/_api'))
from riesgo import referencia_stop
from correcciones_modelo import ajustar_spreads, aplicar_costos_estimados, referencia_numerica
from auditar_modelo import pnl_fifo, ventas_hipoteticas, leer_journal
from ibt_mapf import precio_crr


class CorreccionesTests(unittest.TestCase):
    def test_cuenta_unica_y_exclusion_manual(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'reg.sqlite'
            db = sqlite3.connect(path)
            db.execute('CREATE TABLE ordenes(cuenta TEXT, client_id TEXT, payload TEXT, respuesta TEXT)')
            h = hashlib.sha256(b'cuenta').hexdigest()[:16]
            for cuenta, cid in [(h,'fer-a'),(h,'manual'),('otra','fer-b')]:
                db.execute('INSERT INTO ordenes VALUES (?,?,?,?)',(cuenta,cid,
                    json.dumps(dict(symbol='X',side='buy')),
                    json.dumps(dict(filled_qty='1',filled_avg_price='2',filled_at='2026-10-14T15:00:00Z'))))
            db.commit(); db.close()
            with self.assertRaises(ValueError):
                leer_journal(path)
            cuenta, patas = leer_journal(path,'cuenta')
            self.assertEqual(cuenta,h)
            self.assertEqual(len(patas['opcion'][1]),1)

    def test_vencimiento_desde_diciembre(self):
        from alpaca_parte2 import elegir_vencimiento
        cfg = dict(tickers=['X'],dias_min_venc=3,T_max=1,vencimiento_minimo='2026-12-01',horizonte_paper_dias=65)
        df = pd.DataFrame(dict(underlying=['X','X'],expiration_date=['2026-11-20','2026-12-18']))
        self.assertEqual(elegir_vencimiento(df,cfg,'2026-10-14'),'2026-12-18')
        with self.assertRaises(ValueError):
            elegir_vencimiento(df.iloc[:1],cfg,'2026-10-14')

    def foto(self):
        return pd.DataFrame([dict(contract_symbol='X', quote_timestamp=f'2026-09-10T15:0{i}:00Z',
            quote_date='2026-09-10',expiration_date='2026-12-18',option_type='call',
            strike=100,underlying_close=100,bid=1,ask=3,mid=2) for i in range(5)])

    def test_spread_anterior_y_sin_doble_costo(self):
        foto = self.foto()
        futuro = foto.iloc[[0]].assign(quote_date='2026-09-11', quote_timestamp='2026-09-11T15:00:00Z',ask=100)
        tabla = ajustar_spreads(pd.concat([foto,futuro]), '2026-09-11')
        self.assertEqual(tabla.spread_rel_mediano.iloc[0],1)
        self.assertEqual(tabla.observaciones.iloc[0],5)
        res = aplicar_costos_estimados(foto,tabla,'2026-09-11')
        self.assertTrue((res.ask_estimado == 3).all())
        self.assertTrue((res.bid == foto.bid).all())
        with self.assertRaises(ValueError):
            aplicar_costos_estimados(foto,tabla,'2026-09-10')

    def test_discretizacion_separada_del_modelo(self):
        args = (100,102,110,.04,.2,.5)
        precio = precio_crr(*args,12,'call',False)
        r = referencia_numerica(*args,12,precio,'call',False)
        self.assertAlmostEqual(r['error_discretizacion_crr'],r['discrepancia_modelo_crr'])
        self.assertGreater(r['margen_numerico'],0)

    def test_pnl_fifo_parcial_y_hedge_short(self):
        ordenes = [('fer-a',dict(symbol='X',side='buy'),dict(filled_qty='2',filled_avg_price='3')),
                   ('fer-b',dict(symbol='X',side='sell'),dict(filled_qty='1',filled_avg_price='4'))]
        r,a = pnl_fifo(ordenes,100)
        self.assertEqual(r.pnl_bruto_realizado.sum(),100)
        self.assertEqual(a.cantidad_firmada.sum(),1)
        self.assertEqual(r.client_order_id_entrada.iloc[0],'fer-a')
        ordenes[0][1]['side']='sell'
        ordenes[1][1]['side']='buy'
        r,a = pnl_fifo(ordenes,1)
        self.assertEqual(r.pnl_bruto_realizado.sum(),-1)
        self.assertEqual(a.cantidad_firmada.sum(),-1)

    def test_venta_sin_observaciones_no_inventa_pnl(self):
        foto = self.foto()
        senales = pd.DataFrame([dict(contrato='X',lado='VENDER',quote_timestamp='2026-09-10T15:00:00Z',disponible_desde='2026-09-10T15:00:00Z')])
        r = ventas_hipoteticas(senales,foto)
        self.assertEqual(r.estado.iloc[0],'sin_salida_observada')
        self.assertTrue(pd.isna(r.pnl_opcion_hipotetico_usd.iloc[0]))
        senales['disponible_desde'] = '2026-09-10T16:00:00Z'
        self.assertEqual(ventas_hipoteticas(senales,foto).estado.iloc[0],'sin_entrada_posterior')

    def test_stop_fallback_y_rechazo_futuro(self):
        now = datetime(2026,10,14,18,tzinfo=timezone.utc)
        class API:
            trade_age = 60
            bar_age = 1000
            def request(self,path,params=None,**kw):
                if 'quotes' in path:
                    return {'quotes':{'X':dict(t=(now-timedelta(hours=1)).isoformat(),bp=1,ap=2,bs=3)}}
                if 'trades' in path:
                    return {'trades':{'X':dict(t=(now-timedelta(seconds=self.trade_age)).isoformat(),p=1)}}
                return {'bars':{'X':[dict(t=(now-timedelta(seconds=self.bar_age)).isoformat(),c=1,v=10)]}}
        api = API()
        self.assertEqual(referencia_stop(api,'X','indicative',now,{'stop_fallback':True})[1],'ultimo_trade_no_bid')
        api.trade_age = -1
        self.assertEqual(referencia_stop(api,'X','indicative',now,{'stop_fallback':True})[1],'barra_1min_no_bid')
        api.bar_age = 1300
        with self.assertRaises(ValueError):
            referencia_stop(api,'X','indicative',now,{'stop_fallback':True})


if __name__ == '__main__':
    unittest.main()
