import importlib.util
from pathlib import Path
from datetime import datetime,timezone,timedelta
import unittest
import pandas as pd

path=Path(__file__).resolve().parents[1]/'05_Arbitrajes_y_liquidez/operativo.py'
spec=importlib.util.spec_from_file_location('operativo',path)
op=importlib.util.module_from_spec(spec);spec.loader.exec_module(op)

class PruebasTP(unittest.TestCase):
    def senal(self,contrato='A',lado='COMPRAR',ask=2,prof=5):
        return dict(ticker='COP',contrato=contrato,lado=lado,ask=ask,bid=ask*.95,profundidad=prof,edge=.1)

    def test_capital_trades_y_duplicados(self):
        plan=op.proponer([self.senal(),self.senal(),self.senal('B'),self.senal('C')],500,2,1,.2)
        self.assertEqual(plan.proponer.sum(),2)
        self.assertEqual(plan.prima_total_usd.sum(),400)
        self.assertEqual(plan.loc[plan.proponer,'contrato'].nunique(),2)

    def test_capital_insuficiente_no_propone(self):
        plan=op.proponer([self.senal()],199,3,1,.2)
        self.assertFalse(plan.proponer.any())
        self.assertEqual(plan.prima_total_usd.sum(),0)

    def test_cantidad_acotada_por_profundidad(self):
        plan=op.proponer([self.senal(prof=2)],5000,3,10,.2)
        self.assertEqual(plan.cantidad.iloc[0],2)

    def test_ventas_y_stop_dentro_spread(self):
        self.assertFalse(op.proponer([self.senal(lado='VENDER')],1000,3,1,.2).proponer.any())
        self.assertFalse(op.proponer([self.senal()],1000,3,1,.01).proponer.any())

    def test_registro_descuenta_posiciones_abiertas(self):
        reg=pd.DataFrame([dict(contrato='A',lado='COMPRAR',cantidad=4,precio_entrada=2,estado='ABIERTA'),
                          dict(contrato='B',lado='COMPRAR',cantidad=5,precio_entrada=2,estado='CERRADA')])
        capital,cupo,ocupados=op.disponible(reg,1000,3)
        self.assertEqual((capital,cupo,ocupados),(200,2,{'A'}))

    def test_stop_bid_fecha_y_cotizacion_vieja(self):
        now=datetime(2026,9,10,16,tzinfo=timezone.utc)
        reg=pd.DataFrame([dict(contrato='A',lado='COMPRAR',cantidad=1,precio_entrada=2,estado='ABIERTA',fecha_entrada='2026-09-10T14:00:00Z')])
        snap=pd.DataFrame([dict(contract_symbol='A',bid=1.5,quote_timestamp=now.isoformat())])
        r=op.monitorear(reg,snap,.2,20,now).iloc[0]
        self.assertEqual(r.estado,'REVISAR_CIERRE_STOP')
        self.assertEqual(r.pnl_bruto_usd,-50)
        snap['quote_timestamp']=(now-timedelta(minutes=30)).isoformat()
        self.assertEqual(op.monitorear(reg,snap,.2,20,now).iloc[0].estado,'COTIZACION_ANTIGUA_O_FUTURA')
        snap['quote_timestamp']='2026-09-09T16:00:00Z'
        self.assertEqual(op.monitorear(reg,snap,.2,20,now).iloc[0].estado,'FECHAS_INCOMPATIBLES')

if __name__=='__main__':unittest.main()
