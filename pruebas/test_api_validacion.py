import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'08_Paper_trading/_api'))
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from comprar_alpaca import preparar
from salidas_senales import exportar

class Integracion(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 9, 9, 15, tzinfo=timezone.utc)
        self.row = dict(lado='COMPRAR', viol_estatica='False', quote_timestamp='2026-09-09T14:59:00Z',
                        modelo_fecha='2026-09-09', contrato='COP260918C00145000', tipo='call',
                        strike='145', venc='2026-09-18', arbol='.464', edge='.221')
        self.contract = dict(symbol=self.row['contrato'], tradable=True, status='active', type='call',
                             strike_price='145', expiration_date='2026-09-18', size='100')
        self.quote = dict(t='2026-09-09T14:59:50Z', bp='.33', ap='.38', **{'as': 3})

    def test_orden_y_costo(self):
        order, cost = preparar(self.row, self.contract, self.quote, self.now, 2)
        self.assertEqual(cost, 70)
        self.assertEqual(order['side'], 'buy')
        self.assertEqual(order['position_intent'], 'buy_to_open')
        self.assertEqual(order, preparar(self.row, self.contract, self.quote, self.now, 2)[0])

    def test_margen_numerico_revalidado_con_ask_actual(self):
        cfg = dict(exigir_margen_numerico=True,umbral_senal=.02)
        row = dict(self.row,margen_numerico=.08)
        with self.assertRaisesRegex(ValueError,'Edge insuficiente'):
            preparar(row,self.contract,self.quote,self.now,config=cfg)
        row['margen_numerico'] = .01
        preparar(row,self.contract,self.quote,self.now,config=cfg)
        del row['margen_numerico']
        with self.assertRaisesRegex(ValueError,'Falta margen'):
            preparar(row,self.contract,self.quote,self.now,config=cfg)

    def test_limite_ejecutable_cruza_ask_sin_perder_ventaja(self):
        order,costo=preparar(self.row,self.contract,self.quote,self.now,2,config={'limite_ejecutable':True})
        self.assertEqual(float(order['limit_price']),.40)
        self.assertEqual(float(costo),80)
        self.assertGreaterEqual(float(order['limit_price']),float(self.quote['ap']))
        self.assertGreaterEqual(float(self.row['arbol'])/float(order['limit_price'])-1,.02)

    def test_no_cruza_ask_si_redondeo_consume_el_edge(self):
        row=dict(self.row,arbol=.395)
        with self.assertRaisesRegex(ValueError,'consume la ventaja'):
            preparar(row,self.contract,self.quote,self.now,config={'limite_ejecutable':True})

    def test_entrada_exige_ventaja_neta_al_limite_redondeado(self):
        cfg=dict(limite_ejecutable=True,umbral_senal=.005,
                 ganancia_min_entrada_usd=2.,comision_opcion_contrato=.65)
        # Ask .38, limite .40: los costos estimados de ida/vuelta son 1.30.
        with self.assertRaisesRegex(ValueError,'ventaja neta'):
            preparar(dict(self.row,arbol=.432),self.contract,self.quote,self.now,config=cfg)
        orden,_=preparar(dict(self.row,arbol=.434),self.contract,self.quote,self.now,config=cfg)
        self.assertEqual(float(orden['limit_price']),.40)

    def test_activo_no_compra_con_quote_indicativa_de_mas_de_un_minuto(self):
        cfg=dict(max_edad_quote_entrada=60)
        quote=dict(self.quote,t='2026-09-09T14:58:59Z')
        with self.assertRaisesRegex(ValueError,'demasiado antigua'):
            preparar(self.row,self.contract,quote,self.now,feed='indicative',config=cfg)
        preparar(self.row,self.contract,self.quote,self.now,feed='indicative',config=cfg)

    def test_rechazos(self):
        for campo, valor in [('lado', 'VENDER'), ('quote_timestamp', '2026-09-08T15:00:00Z'),
                             ('modelo_fecha', '2026-09-08'), ('arbol', 'NaN'),
                             ('viol_estatica', 'True'), ('arbol', '.30'), ('venc', '2026-09-09')]:
            with self.subTest(campo=campo, valor=valor), self.assertRaises(ValueError):
                preparar(dict(self.row, **{campo: valor}), self.contract, self.quote, self.now)
        for campo, valor in [('t', '2026-09-09T14:00:00Z'), ('bp', '.50'), ('ap', 'NaN'), ('as', 0)]:
            with self.subTest(campo=campo), self.assertRaises(ValueError):
                preparar(self.row, self.contract, dict(self.quote, **{campo: valor}), self.now)

    def test_separacion_y_vaciado(self):
        with tempfile.TemporaryDirectory() as tmp:
            counts = exportar([self.row, dict(self.row, lado='VENDER')], tmp)
            self.assertEqual(counts, dict(senales=2, senales_compra=1, senales_venta=1))
            exportar([], tmp)
            for path in Path(tmp).glob('*.csv'):
                self.assertEqual(len(path.read_text(encoding='utf-8-sig').splitlines()), 1)

if __name__ == '__main__':
    unittest.main()
