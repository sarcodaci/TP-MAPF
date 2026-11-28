"""Integridad de posiciones activas: historiales cerrados no bloquean otros contratos."""
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
sys.path.insert(0,str(BASE/'08_Paper_trading/_api'))
import butterfly as b
import paper_bot as bot
from test_butterfly import Fake


class IntegridadPaquetesTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.reg=bot.Registro(Path(self.tmp.name)/'reg.sqlite','test')
        self.addCleanup(self.reg.db.close)
        self.api=Fake()
        self.cfg=dict(butterfly_max_paquetes=1,butterfly_presupuesto_usd=None,
                      butterfly_max_abiertas=None)
        self.candidatas=b.detectar(self.api.rows(),self.cfg,self.api.now)

    def abrir(self,candidatas=None,enviar=True):
        return b.abrir(self.api,self.reg,self.candidatas if candidatas is None else candidatas,
                       self.cfg,'indicative',None,None,enviar)

    def otro_paquete(self):
        extra=Fake()
        anteriores=list(extra.symbols)
        extra.symbols=[s.replace('COP','EOG') for s in anteriores]
        extra.quotes={s:extra.quotes[v] for s,v in zip(extra.symbols,anteriores)}
        rows=[dict(r,underlying='EOG') for r in extra.rows()]
        self.api.quotes.update(extra.quotes)
        original=self.api.request
        def request(path,*args,**kwargs):
            if path.startswith('/v2/options/contracts/EOG'):
                return dict(extra.request(path,*args,**kwargs),underlying_symbol='EOG')
            return original(path,*args,**kwargs)
        self.api.request=request
        return b.detectar(rows,self.cfg,extra.now)

    def cerrar_paquete(self):
        self.assertEqual(self.abrir()[0]['estado'],'new')
        self.api.fill()
        self.api.quotes[self.api.symbols[1]].update(bp=.8,ap=.82)
        cierre=b.supervisar(self.api,self.reg,self.cfg,'indicative',True)
        self.assertTrue(cierre[0]['enviado'])
        self.api.fill(index=1)
        self.assertEqual(self.api.positions,[])

    def test_paquete_cerrado_no_bloquea_largo_propio_en_pata_historica(self):
        self.cerrar_paquete()
        simbolo=self.api.symbols[0]
        orden=dict(symbol=simbolo,qty='1',side='buy',position_intent='buy_to_open',
                   client_order_id='compra-individual-posterior')
        self.reg.reservar(orden,Decimal(100),None,None)
        self.reg.actualizar(orden['client_order_id'],dict(status='filled',filled_qty='1',filled_avg_price='1'))
        self.api.positions=[dict(symbol=simbolo,qty='1',side='long',asset_class='us_option',avg_entry_price='1')]
        salida=self.abrir(self.otro_paquete(),False)
        self.assertEqual(salida[0]['estado'],'vista_previa')
        self.assertEqual(salida[0]['ticker'],'EOG')
        self.assertEqual(len(self.api.posts),2)  # Solo apertura/cierre anteriores.

    def test_discrepancia_en_paquete_activo_sigue_bloqueando(self):
        self.abrir()
        self.api.fill()
        ausente=self.api.positions.pop()['symbol']
        salida=self.abrir(self.otro_paquete())
        self.assertEqual(salida[0]['estado'],'bloqueado_asignacion_o_posicion_ajena')
        self.assertEqual(salida[0]['discrepancias'],[
            dict(contrato=ausente,cantidad_esperada='1',cantidad_broker='0')])
        self.assertEqual(len(self.api.posts),1)

    def test_pendiente_sigue_detectando_posicion_inesperada(self):
        self.abrir()
        simbolo=self.api.symbols[0]
        self.api.positions=[dict(symbol=simbolo,qty='1',asset_class='us_option',avg_entry_price='1')]
        salida=self.abrir(self.otro_paquete())
        self.assertEqual(salida[0]['estado'],'bloqueado_asignacion_o_posicion_ajena')
        self.assertEqual(salida[0]['discrepancias'],[
            dict(contrato=simbolo,cantidad_esperada='0',cantidad_broker='1')])
        self.assertEqual(len(self.api.posts),1)

    def test_pendiente_sigue_reservando_sus_patas(self):
        self.abrir()
        salida=self.abrir()
        self.assertEqual(salida[0]['estado'],'omitida')
        self.assertIn('orden abierta',salida[0]['motivo'])
        self.assertEqual(len(self.api.posts),1)


if __name__=='__main__':
    unittest.main()
