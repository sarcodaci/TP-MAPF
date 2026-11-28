import unittest
import numpy as np
import pandas as pd
from simulaciones.stress_estrategias import simular_largo, stress_acciones_actuales


class StressTests(unittest.TestCase):
    def test_opcion_long_sin_hedge_tiene_payoff_menos_prima(self):
        s=simular_largo(100,100,100,0,.2,1,'call',5,N=2,n=20,semilla=7,
            metodo='sin_cobertura',costo=0,financiacion=0,caja_tasa=0,shorting=0)
        np.testing.assert_allclose(s.pnl_usd,100*(np.maximum(s.S_final-100,0)-5))

    def test_put_y_call_comparten_caminos_y_costos_empeoran_pnl(self):
        args=(100,102,100,.02,.2,1,'put',6)
        uno=simular_largo(*args,N=12,n=100,semilla=11,costo=0,financiacion=0,shorting=0)
        dos=simular_largo(*args,N=12,n=100,semilla=11,costo=.001,financiacion=0,shorting=0)
        np.testing.assert_array_equal(uno.S_final,dos.S_final)
        np.testing.assert_allclose(uno.pnl_usd-dos.pnl_usd,dos.costos_usd,atol=1e-9)
        self.assertTrue((dos.costos_usd>0).all())

    def test_delta_ibt_cero_equivale_a_sin_cobertura(self):
        replica=pd.DataFrame(dict(nivel=[0,1],S=[100.,100.],delta=[0.,0.]))
        args=(100,100,100,0,.2,1,'call',5)
        ibt=simular_largo(*args,N=2,n=50,metodo='ibt',replica=replica)
        sin=simular_largo(*args,N=2,n=50,metodo='sin_cobertura')
        np.testing.assert_allclose(ibt.pnl_usd,sin.pnl_usd)

    def test_cartera_real_acciones_no_es_hedge(self):
        r=stress_acciones_actuales(dict(fecha_utc='2026-10-26T20:00:00Z',posiciones=[
            dict(asset_class='us_equity',symbol='MPC',qty='200',current_price='470.64')]))
        self.assertAlmostEqual(r.loc[r.shock==-.1,'pnl_desde_marca'].iloc[0],-9412.8)
        with self.assertRaises(ValueError):
            stress_acciones_actuales(dict(fecha_utc='x',posiciones=[dict(asset_class='us_option')]))

    def test_rechaza_replica_sin_niveles(self):
        with self.assertRaises(ValueError):
            simular_largo(100,100,100,0,.2,1,'call',5,N=2,n=20,metodo='ibt',replica=pd.DataFrame(dict(nivel=[0])))


if __name__=='__main__': unittest.main()
