"""Valores incompletos de open interest no deben interrumpir PAPER."""
from datetime import datetime,timedelta,timezone
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'08_Paper_trading/_api'))
from riesgo import validar_open_interest,liquidez


class OpenInterestTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,10,27,17,tzinfo=timezone.utc)
        self.contrato=dict(symbol='VLO261120P00510000',open_interest=200,open_interest_date='2026-10-26')

    def test_fechas_nulas_malformadas_o_no_texto_se_rechazan_como_datos(self):
        for valor in (None,'',123,{},[],True,'fecha','2026-02-30'):
            with self.subTest(valor=valor),self.assertRaisesRegex(ValueError,'fecha de open interest'):
                validar_open_interest(dict(self.contrato,open_interest_date=valor),self.now,100)

    def test_oi_ausente_invalido_o_insuficiente_se_rechaza(self):
        for valor in (None,'','NaN','Infinity',{},-1,0,99):
            with self.subTest(valor=valor),self.assertRaisesRegex(ValueError,'open interest'):
                validar_open_interest(dict(self.contrato,open_interest=valor),self.now,100)

    def test_fecha_futura_o_antigua_no_habilita_entrada(self):
        for dias in (-1,5):
            fecha=(self.now-timedelta(days=dias)).date().isoformat()
            with self.subTest(dias=dias),self.assertRaisesRegex(ValueError,'desactualizado o con fecha futura'):
                validar_open_interest(dict(self.contrato,open_interest_date=fecha),self.now,100)

    def test_oi_valido_numerico_o_texto_se_acepta(self):
        for valor in (100,'200',200.):
            validar_open_interest(dict(self.contrato,open_interest=valor),self.now,100)

    def test_compra_individual_con_fecha_nula_tambien_da_motivo_legible(self):
        q=dict(bp=1,ap=1.01,bs=10,**{'as':10})
        with self.assertRaisesRegex(ValueError,'fecha de open interest ausente'):
            liquidez(dict(self.contrato,open_interest_date=None),q,self.now,1,
                     dict(liq_spread_exec=.2,liq_prof_exec=5),dict(min_open_interest=100,max_edad_oi_dias=4))


if __name__=='__main__':unittest.main()
