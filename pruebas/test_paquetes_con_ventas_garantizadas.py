"""Paquetes y ventas propias comparten garantias sin atribuir shorts manuales."""
from decimal import Decimal
from pathlib import Path
import sys
import tempfile
import unittest

BASE=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(BASE),str(BASE/'08_Paper_trading/_api'),str(BASE/'pruebas')]
import butterfly as b
import paper_bot as bot
from test_butterfly import Fake


class PaquetesConVentasTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.reg=bot.Registro(Path(self.tmp.name)/'journal.sqlite','cuenta-prueba')
        self.addCleanup(self.reg.db.close)
        self.api=Fake()
        self.cfg=dict(butterfly_presupuesto_usd=None,butterfly_max_abiertas=None,
                      butterfly_max_paquetes=1)
        self.candidatas=b.detectar(self.api.rows(),self.cfg,self.api.now)
        self.short='DVN'+self.api.venc.replace('-','')[2:]+'P00050000'

    def venta(self, *, propia=True, qty_real=1, symbol=None):
        s=symbol or self.short
        if propia:
            orden=dict(symbol=s,qty='1',side='sell',type='limit',limit_price='2',
                       time_in_force='day',position_intent='sell_to_open',client_order_id='fer-garant-test')
            self.reg.reservar(orden,Decimal(5000),None,None)
            self.reg.actualizar(orden['client_order_id'],dict(status='filled',filled_qty='1',filled_avg_price='2'))
        self.api.positions.append(dict(symbol=s,qty=str(-qty_real),side='short',
                                       asset_class='us_option',avg_entry_price='2'))

    def abrir(self,presupuesto=None):
        return b.abrir(self.api,self.reg,self.candidatas,self.cfg,'indicative',presupuesto,None,False)

    def test_venta_propia_permite_paquete_de_otros_contratos(self):
        self.venta()
        result=self.abrir()
        self.assertEqual(result[0]['estado'],'vista_previa')
        self.assertEqual([l['symbol'] for l in result[0]['orden']['legs']],self.api.symbols)
        self.assertFalse(self.api.posts)

    def test_short_manual_no_se_atribuye_al_bot(self):
        self.venta(propia=False)
        self.assertEqual(self.abrir()[0]['estado'],'bloqueado_short_ajeno')
        self.assertFalse(self.api.posts)

    def test_diferencia_entre_cantidad_real_y_propia_bloquea(self):
        self.venta(qty_real=2)
        self.assertEqual(self.abrir()[0]['estado'],'bloqueado_short_ajeno')

    def test_reserva_colateral_completo_y_no_solo_prima(self):
        self.venta()
        # Put strike 50 reserva USD5000; la unidad butterfly exige USD505.20.
        blocked=self.abrir(Decimal(5500))
        self.assertEqual(blocked[0]['estado'],'omitida')
        self.assertIn('Presupuesto',blocked[0]['motivo'])
        allowed=self.abrir(Decimal(5600))
        self.assertEqual(allowed[0]['estado'],'vista_previa')
        self.assertEqual(allowed[0]['orden']['qty'],'1')

    def test_el_limite_del_broker_sigue_aplicando(self):
        self.venta()
        original=self.api.request
        def request(path,*args,**kwargs):
            result=original(path,*args,**kwargs)
            if path=='/v2/account':result['options_buying_power']='500'
            return result
        self.api.request=request
        result=self.abrir()
        self.assertEqual(result[0]['estado'],'omitida')
        self.assertIn('Presupuesto',result[0]['motivo'])

    def test_venta_propia_no_permite_reutilizar_su_contrato(self):
        self.venta(symbol=self.api.symbols[0])
        result=self.abrir()
        self.assertEqual(result[0]['estado'],'omitida')
        self.assertIn('posicion u orden abierta',result[0]['motivo'])
        self.assertFalse(self.api.posts)


if __name__=='__main__':
    unittest.main()
