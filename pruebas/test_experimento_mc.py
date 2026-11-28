"""Verificaciones sinteticas del experimento, independientes de broker y red."""

from copy import deepcopy
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from simulaciones import experimento_completo as experimento


def datos():
    return pd.DataFrame([dict(ticker="TEST", contrato=f"TEST{k}", tipo="call",
        S0=100., F=101., K=float(k), r=.03, sigma=.2, T=.5) for k in (90, 100, 110)])


def opciones():
    cfg = deepcopy(experimento.EXPERIMENTO)
    cfg.update(n_MC=[100], replicas_precio=3, replicas_cobertura=3,
        n_simulaciones_cobertura=100, pasos_cobertura=[3],
        escenarios={"base_Q": dict(factor_vol=1., shock_spot=0.)})
    return cfg


class ExperimentoTests(unittest.TestCase):
    def test_semillas_reproducibles_y_distintas_entre_replicas(self):
        uno = experimento.semillas_independientes(2026, 20)
        self.assertEqual(uno, experimento.semillas_independientes(2026, 20))
        self.assertEqual(len(set(uno)), 20)
        self.assertNotEqual(uno, experimento.semillas_independientes(2027, 20))

    def test_error_estandar_e_ic_entre_replicas(self):
        # Para dos replicas, Student-t(1) tiene cuantil 0.975 = 12.7062047.
        resultado = experimento.intervalo_replicas([1., 3.])
        self.assertEqual(resultado["n_replicas"], 2)
        self.assertAlmostEqual(resultado["media_replicas"], 2.)
        self.assertAlmostEqual(resultado["se_entre_replicas"], 1.)
        self.assertAlmostEqual(resultado["ic95_sup"], 14.706204736, places=7)
        self.assertAlmostEqual(resultado["ic95_inf"], -10.706204736, places=7)
        for invalido in ([1.], [1., np.nan], [[1., 2.]]):
            with self.assertRaises(ValueError):
                experimento.intervalo_replicas(invalido)

    def test_seleccion_atm_y_rechazo_de_datos_incompletos(self):
        seleccionado = experimento.seleccionar_contratos(datos())
        self.assertEqual(seleccionado.K.iloc[0], 100.)
        for df in (datos().iloc[:0], datos().drop(columns="F"), datos().assign(tipo="put"),
                   datos().assign(sigma=np.nan), datos().assign(T=0)):
            with self.subTest(columnas=df.columns.tolist()):
                with self.assertRaises(ValueError):
                    experimento.seleccionar_contratos(df)
        with self.assertRaises(ValueError):
            experimento.seleccionar_contratos(datos(), ["AUSENTE"])
        with self.assertRaisesRegex(ValueError, "ACT/365"):
            experimento.seleccionar_contratos(datos().assign(fecha_ref="2026-01-01", vencimiento="2026-01-02"))

    def test_resolver_omite_corridas_parciales_y_archivos_ausentes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for nombre, estado, csv in (("001", "completado", True), ("002", "parcial", True), ("003", "completado", False)):
                carpeta = base / nombre
                carpeta.mkdir()
                (carpeta / "estado.json").write_text(json.dumps(dict(estado=estado)), encoding="utf-8")
                if csv:
                    datos().to_csv(carpeta / "comparacion_modelos.csv", index=False)
            self.assertEqual(experimento.resolver_comparacion(base=base), (base / "001" / "comparacion_modelos.csv").resolve())
            with self.assertRaises(FileNotFoundError):
                experimento.resolver_comparacion(base / "inexistente.csv")
            (base / "001" / "estado.json").write_text('{"estado": "fallido"}', encoding="utf-8")
            with self.assertRaises(FileNotFoundError):
                experimento.resolver_comparacion(base=base)

    def test_precios_reproducibles_y_resumen_numericamente_consistente(self):
        contratos, cfg = experimento.seleccionar_contratos(datos()), opciones()
        semillas = experimento.semillas_independientes(14, 3)
        uno, resumen = experimento.experimentar_precios(contratos, cfg, iter(semillas))
        dos, _ = experimento.experimentar_precios(contratos, cfg, iter(semillas))
        pd.testing.assert_frame_equal(uno, dos)
        self.assertEqual(uno.precio_mc.nunique(), 3)
        self.assertAlmostEqual(resumen.rmse.iloc[0], math.sqrt(np.mean(uno.error**2)))
        self.assertAlmostEqual(resumen.se_media_entre_replicas.iloc[0], uno.error.std(ddof=1) / math.sqrt(3))
        self.assertTrue(np.isfinite(resumen.select_dtypes(include="number")).all().all())

    def test_diferencias_pareadas_financiacion_y_multiplicador(self):
        contratos, cfg = experimento.seleccionar_contratos(datos()), opciones()
        semillas = experimento.semillas_independientes(9, 3)
        replicas, _, diferencias, resumen = experimento.experimentar_coberturas(contratos, cfg, iter(semillas), 100)
        bs = replicas[replicas.metodo == "bs"].set_index("replica")
        leland = replicas[replicas.metodo == "leland"].set_index("replica")
        np.testing.assert_array_equal(bs.semilla, leland.semilla)
        np.testing.assert_allclose(bs.prima_comun_bs_usd, leland.prima_comun_bs_usd)
        np.testing.assert_allclose(diferencias.error_medio_usd, leland.error_medio_usd - bs.error_medio_usd)
        ic = resumen[resumen.metrica == "error_medio_usd"].iloc[0]
        self.assertEqual(ic.n_replicas, 3)
        self.assertAlmostEqual(ic.se_entre_replicas, diferencias.error_medio_usd.std(ddof=1) / math.sqrt(3))
        # Referencia directa: sustraer prima adicional capitalizada al vencimiento.
        f = contratos.iloc[0]
        sim = experimento.parte2.simular_cobertura(f.S0, f.F, f.K, f.r, f.sigma, f["T"],
            N=3, n_simulaciones=100, semilla=semillas[0], metodo="leland", costo_proporcional=.001)
        prima_bs = experimento.parte2.precio_bs(f.S0, f.F, f.K, f.r, f.sigma, f["T"])
        esperado = (sim.error_replica.mean() - (sim.prima.iloc[0] - prima_bs) * math.exp(f.r*f["T"])) * 100
        self.assertAlmostEqual(leland.error_medio_usd.iloc[0], esperado, places=10)
        cfg["costo_proporcional"] = 0.
        _, _, sin_costos, _ = experimento.experimentar_coberturas(contratos, cfg, iter(semillas), 100)
        np.testing.assert_allclose(sin_costos[list(experimento._METRICAS)], 0., atol=1e-12)

    def test_validacion_replicas_y_presupuesto(self):
        for cambios in (dict(replicas_precio=1), dict(replicas_cobertura=1), dict(n_MC=[11]),
                        dict(n_MC=[]), dict(semilla=-1), dict(pasos_cobertura=[True]),
                        dict(n_MC=[100, 100]), dict(costo_proporcional=-.01)):
            cfg = opciones()
            cfg.update(cambios)
            with self.subTest(cambios=cambios):
                with self.assertRaises(ValueError):
                    experimento.validar_opciones(cfg)

    def test_ejecucion_crea_trazabilidad_y_estado_completo(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "comparacion.csv"
            datos().to_csv(path, index=False)
            cfg = opciones()
            cfg["dir_salida"] = str(Path(tmp) / "resultados")
            salida = experimento.ejecutar_experimento(path, opciones=cfg)
            estado = json.loads((salida / "estado.json").read_text(encoding="utf-8"))
            meta = json.loads((salida / "configuracion.json").read_text(encoding="utf-8"))
            self.assertEqual(estado["estado"], "completado")
            self.assertEqual(estado["ordenes_enviadas"], 0)
            self.assertEqual(len(meta["sha256_comparacion"]), 64)
            self.assertEqual(meta["alcance"], "experimento_simulado_no_backtest_historico")
            self.assertEqual(len(pd.read_csv(salida / "replicas_diferencias_pareadas.csv")), 3)


if __name__ == "__main__":
    unittest.main()
