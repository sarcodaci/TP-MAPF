"""BS conserva ppind observado; los datos desconocidos usan tick conservador."""
from contextlib import redirect_stdout
from decimal import Decimal
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import ibt_mapf
from operativa_bs import calibrar
from politica_salida import limite_opcion
import test_mejoras_modelo_bs as fixtures


class TicksModeloBSTests(unittest.TestCase):
    def setUp(self):
        fixture=fixtures.SmileCruzadaTests();fixture.setUp()
        self.rows,self.cfg,self.ahora,self.r=fixture.rows,fixture.cfg,fixture.ahora,fixture.r

    def correr(self,rows,usar=True):
        with TemporaryDirectory() as tmp,redirect_stdout(io.StringIO()),\
             patch.object(ibt_mapf,'tasa_libre_riesgo',return_value=(self.r,'test')):
            return calibrar(rows,dict(self.cfg,usar_ticks_contrato=usar),Path(tmp),self.ahora)

    def test_penny_observado_se_conserva_y_usa_al_estimar_compra(self):
        rows=[dict(r,ppind=True,ppind_fuente='Alpaca /v2/options/contracts',ppind_fecha='2026-10-30') for r in self.rows]
        filas=self.correr(rows)
        self.assertTrue(all(f['ppind'] is True for f in filas))
        self.assertTrue(all(f['ppind_fuente']=='Alpaca /v2/options/contracts' and f['ppind_fecha']=='2026-10-30' for f in filas))
        for f in filas:
            self.assertEqual(Decimal(str(f['limite_compra_estimado'])),limite_opcion(f['ask'],comprar=True,ppind=True))
        self.assertTrue(any(f['limite_compra_estimado']<float(limite_opcion(f['ask'],comprar=True)) for f in filas))

    def test_desconocidos_y_falsos_no_activan_tick_penny(self):
        valores=[None,False,'True','false',1,0,float('nan')]
        rows=[dict(r,ppind=valores[i%len(valores)],ppind_fuente='no_disponible',ppind_fecha='2026-10-30')
              for i,r in enumerate(self.rows)]
        filas=self.correr(rows)
        por_contrato={r['contract_symbol']:r for r in rows}
        for f in filas:
            original=por_contrato[f['contrato']]['ppind']
            self.assertIs(f['ppind'],False if original is False else None)
            self.assertEqual(Decimal(str(f['limite_compra_estimado'])),limite_opcion(f['ask'],comprar=True))

    def test_modo_historico_conserva_metadata_pero_no_usa_ppind_para_limite(self):
        rows=[dict(r,ppind=True,ppind_fuente='Alpaca /v2/options/contracts',ppind_fecha='2026-10-30') for r in self.rows]
        filas=self.correr(rows,usar=False)
        self.assertTrue(all(f['ppind'] is True for f in filas))
        for f in filas:
            self.assertEqual(Decimal(str(f['limite_compra_estimado'])),limite_opcion(f['ask'],comprar=True))


if __name__=='__main__':unittest.main()
