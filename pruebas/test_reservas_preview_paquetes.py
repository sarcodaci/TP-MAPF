"""Los paquetes de vista previa consumen solo lo dejado por las individuales."""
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


class ReservasPreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.reg=bot.Registro(Path(self.tmp.name)/'journal.sqlite','cuenta-prueba')
        self.addCleanup(self.reg.db.close)
        self.api=Fake()
        self.cfg=dict(butterfly_presupuesto_usd=None,butterfly_max_abiertas=None,
                      butterfly_max_paquetes=1)
        self.candidatas=b.detectar(self.api.rows(),self.cfg,self.api.now)

    def preview(self,reserva,*,presupuesto=None,max_trades=None,operaciones=1,symbols=()):
        cfg=dict(self.cfg,reserva_individual_preview_usd=str(reserva),
                 simbolos_individual_preview=list(symbols),operaciones_individual_preview=operaciones)
        result=b.abrir(self.api,self.reg,self.candidatas,cfg,'indicative',presupuesto,max_trades,False)
        self.assertFalse(self.api.posts)
        self.assertFalse(self.reg.filas())
        self.assertFalse(b.Libro(self.reg).ordenes())
        return result[0]

    def buying_power(self,amount):
        original=self.api.request
        def request(path,*args,**kwargs):
            response=original(path,*args,**kwargs)
            if path=='/v2/account':response['options_buying_power']=str(amount)
            return response
        self.api.request=request

    def test_presupuesto_global_descuenta_propuestas_individuales(self):
        self.assertEqual(self.preview(600,presupuesto=Decimal(1100))['estado'],'omitida')
        self.assertEqual(self.preview(500,presupuesto=Decimal(1100))['estado'],'vista_previa')

    def test_poder_de_compra_descuenta_reserva_sin_presupuesto_local(self):
        self.buying_power(1000)
        self.assertEqual(self.preview(600)['estado'],'omitida')
        self.assertEqual(self.preview(400)['estado'],'vista_previa')

    def test_reserva_no_se_descuenta_dos_veces_del_mismo_disponible(self):
        self.buying_power(1000)
        result=self.preview(400,presupuesto=Decimal(1000))
        self.assertEqual(result['estado'],'vista_previa')
        self.assertEqual(result['orden']['qty'],'1')

    def test_tope_exclusivo_de_paquetes_no_carga_compras_individuales(self):
        self.cfg['butterfly_presupuesto_usd']=1000
        self.assertEqual(self.preview(600)['estado'],'vista_previa')

    def test_no_reutiliza_contrato_de_una_propuesta_individual(self):
        result=self.preview(0,symbols=[self.api.symbols[0]])
        self.assertEqual(result['estado'],'omitida')
        self.assertIn('posicion u orden abierta',result['motivo'])

    def test_limite_global_de_operaciones_incluye_individuales_preview(self):
        result=self.preview(0,max_trades=1,operaciones=1)
        self.assertEqual(result['estado'],'omitida')
        self.assertIn('Cupo',result['motivo'])
        self.assertEqual(self.preview(0,max_trades=1,operaciones=0)['estado'],'vista_previa')

    def test_envio_real_ignora_reservas_virtuales(self):
        cfg=dict(self.cfg,reserva_individual_preview_usd='999999',
                 simbolos_individual_preview=self.api.symbols,operaciones_individual_preview=999)
        result=b.abrir(self.api,self.reg,self.candidatas,cfg,'indicative',Decimal(1000),1,True)
        self.assertEqual(result[0]['estado'],'new')
        self.assertEqual(len(self.api.posts),1)
        self.assertEqual(len(b.Libro(self.reg).ordenes()),1)


if __name__=='__main__':unittest.main()
