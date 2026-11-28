"""Pruebas offline del adaptador y del circuito PAPER de parte 2.

Usan cotizaciones sinteticas, REST simulado y SQLite en un directorio temporal.
No leen credenciales, no descargan datos ni envian ordenes a un broker.
"""
from contextlib import ExitStack, closing, redirect_stderr
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import importlib.util
import io
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pandas as pd

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import alpaca_parte2 as adaptador

_spec = importlib.util.spec_from_file_location(
    "api_alpaca_pruebas_parte2", BASE / "08_Paper_trading" / "api_alpaca.py"
)
api = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(api)


class FotoTests(unittest.TestCase):
    def setUp(self):
        # validar_foto expone ahora: no es necesario congelar el reloj global.
        self.ahora = datetime(2026, 10, 14, 15, 0, tzinfo=timezone.utc)
        self.cfg = {"tickers": ["COP", "EOG"], "dias_min_venc": 3, "T_max": 0.5}
        self.rows = [dict(
            contract_symbol=f"{t}261120C00100000", underlying=t,
            expiration_date="2026-11-20", quote_timestamp=self.ahora.isoformat(),
            underlying_timestamp=self.ahora.isoformat(),
            quote_date="2026-10-14", underlying_price_date="2026-10-14",
            source_feed="Alpaca indicative",
        ) for t in self.cfg["tickers"]]

    def test_foto_actual_conserva_contratos_y_fecha_nueva_york(self):
        df, fecha = adaptador.validar_foto(self.rows, self.cfg, "indicative", self.ahora)
        self.assertEqual(fecha, "2026-10-14")
        self.assertEqual(df.contract_symbol.tolist(), [r["contract_symbol"] for r in self.rows])

    def test_quotes_obsoletas_o_futuras_se_rechazan_por_feed(self):
        for feed, segundos in (("indicative", 1201), ("opra", 61), ("indicative", -1)):
            with self.subTest(feed=feed, segundos=segundos):
                rows = deepcopy(self.rows)
                for row in rows:
                    row["source_feed"] = "Alpaca " + feed
                rows[0]["quote_timestamp"] = (self.ahora - timedelta(seconds=segundos)).isoformat()
                with self.assertRaisesRegex(ValueError, "antiguas o futuras"):
                    adaptador.validar_foto(rows, self.cfg, feed, self.ahora)

    def test_feed_inconsistente_o_desconocido_se_rechaza(self):
        self.rows[0]["source_feed"] = "Alpaca opra"
        with self.assertRaisesRegex(ValueError, "Feed"):
            adaptador.validar_foto(self.rows, self.cfg, "indicative", self.ahora)
        with self.assertRaisesRegex(ValueError, "Feed"):
            adaptador.validar_foto(self.rows, self.cfg, "otro", self.ahora)

    def test_spot_obsoleto_futuro_o_sin_timestamp_se_rechaza(self):
        for segundos in (1201, -1, None):
            with self.subTest(segundos=segundos):
                rows = deepcopy(self.rows)
                if segundos is None:
                    del rows[0]["underlying_timestamp"]
                else:
                    rows[0]["underlying_timestamp"] = (self.ahora - timedelta(seconds=segundos)).isoformat()
                with self.assertRaises(ValueError):
                    adaptador.validar_foto(rows, self.cfg, "indicative", self.ahora)

    def test_fecha_del_spot_o_quote_distinta_se_rechaza(self):
        for campo in ("quote_date", "underlying_price_date"):
            with self.subTest(campo=campo):
                rows = deepcopy(self.rows)
                rows[0][campo] = "2026-10-13"
                with self.assertRaisesRegex(ValueError, "sesion actual"):
                    adaptador.validar_foto(rows, self.cfg, "indicative", self.ahora)

    def test_sesion_se_valida_en_nueva_york_no_en_utc(self):
        ahora = datetime(2026, 10, 15, 0, 5, tzinfo=timezone.utc)
        for row in self.rows:
            row["quote_timestamp"] = ahora.isoformat()
            row["underlying_timestamp"] = ahora.isoformat()
        _, fecha = adaptador.validar_foto(self.rows, self.cfg, "indicative", ahora)
        self.assertEqual(fecha, "2026-10-14")

    def test_contratos_duplicados_se_rechazan(self):
        self.rows.append(dict(self.rows[0]))
        with self.assertRaisesRegex(ValueError, "duplicados"):
            adaptador.validar_foto(self.rows, self.cfg, "indicative", self.ahora)

    def test_foto_incompleta_y_reloj_sin_zona_se_rechazan(self):
        for rows in ([], self.rows[:1], [{"underlying": "COP"}]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                adaptador.validar_foto(rows, self.cfg, "indicative", self.ahora)
        with self.assertRaisesRegex(ValueError, "zona horaria"):
            adaptador.validar_foto(self.rows, self.cfg, "indicative", self.ahora.replace(tzinfo=None))

    def test_vencimiento_es_interseccion_con_vida_suficiente(self):
        df = pd.DataFrame([
            {"underlying": t, "expiration_date": v}
            for t, vencs in {
                "COP": ["2026-10-17", "2026-11-20", "2026-11-23", "2026-12-18"],
                "EOG": ["2026-10-17", "2026-11-20", "2026-12-18"],
            }.items() for v in vencs
        ])
        self.assertEqual(adaptador.elegir_vencimiento(df, self.cfg, "2026-10-14"), "2026-11-20")
        cfg = dict(self.cfg, vencimiento_paper_fijo="2026-11-23")
        with self.assertRaisesRegex(ValueError, "ausente"):
            adaptador.elegir_vencimiento(df, cfg, "2026-10-14")

    def test_vencimiento_a_tres_dias_y_fuera_de_tmax_se_rechazan(self):
        for venc in ("2026-10-17", "2027-10-15"):
            with self.subTest(venc=venc):
                df = pd.DataFrame([dict(underlying=t, expiration_date=venc) for t in self.cfg["tickers"]])
                with self.assertRaisesRegex(ValueError, "vencimiento comun"):
                    adaptador.elegir_vencimiento(df, self.cfg, "2026-10-14")


class FilasModeloTests(unittest.TestCase):
    def setUp(self):
        self.S0, self.r, self.q, self.sigma, self.T = 100., .04, .02, .25, .25
        self.forward = lambda T: self.S0 * math.exp((self.r - self.q) * T)
        self.cfg = dict(modelo_precio="bs", umbral_senal=.02, spread_senal=.20)
        filas = []
        for tipo in ("call", "put"):
            precio = adaptador.p2.precio_bs(self.S0, self.forward(self.T), 100., self.r, self.sigma, self.T, tipo)
            filas.append(dict(strike=100., T=self.T, option_type=tipo,
                contract_symbol=f"COP261120{tipo[0].upper()}00100000", expiration_date="2026-11-20",
                bid=precio * .99, ask=precio * 1.01, spread_rel=.02,
                liq_exec=True, viol_alguna=False, profundidad=20, volumen_dia=100,
                quote_timestamp="2026-10-14T15:00:00+00:00", source_feed="Alpaca indicative",
                fecha_ref="2026-10-14"))
        self.res = dict(ticker="COP", df=pd.DataFrame(filas), coefs={self.T: {"x_min": -.5, "x_max": .5}},
            S0_eff=self.S0, r=self.r, F_curva=self.forward, vol=lambda F, T: self.sigma,
            confiable=True, T_obj=self.T)

    def test_sin_edge_conserva_todas_las_filas_para_refrescar_delta(self):
        filas = adaptador.filas_modelo(self.res, self.cfg)
        self.assertEqual(len(filas), 2)
        self.assertEqual({f["lado"] for f in filas}, {"MANTENER"})
        for f in filas:
            d1 = (math.log(self.forward(self.T) / 100.) + .5 * self.sigma**2 * self.T) / (self.sigma * math.sqrt(self.T))
            normal = .5 * (1 + math.erf(d1 / math.sqrt(2)))
            esperado = math.exp(-self.q * self.T) * (normal if f["tipo"] == "call" else normal - 1)
            self.assertAlmostEqual(f["delta_ibt"], esperado, places=12)
            self.assertAlmostEqual(f["arbol"], f["delta_ibt"] * self.S0 + f["B_ibt"], places=12)
            self.assertEqual(f["modelo_precio"], "bs")
            self.assertEqual(f["aproximacion_ejercicio"], "europea_BS")

    def test_bs_con_edge_y_filtros_puede_generar_compra(self):
        self.res["df"].loc[:, ["bid", "ask"]] *= .8
        filas = adaptador.filas_modelo(self.res, self.cfg)
        self.assertEqual({f["lado"] for f in filas}, {"COMPRAR"})
        self.assertTrue(all(f["edge"] >= self.cfg["umbral_senal"] for f in filas))

    def test_filas_del_modelo_se_serializan_en_el_journal_json(self):
        filas = adaptador.filas_modelo(self.res, self.cfg)
        self.assertTrue(all(type(f['modelo_confiable']) is bool for f in filas))
        self.assertEqual(json.loads(json.dumps(filas)), filas)

    def test_fuera_de_objetivo_sin_liquidez_o_no_confiable_mantiene(self):
        self.res["df"].loc[:, ["bid", "ask"]] *= .8
        for cambio in ("objetivo", "liquidez", "calidad", "arbitraje", "spread"):
            with self.subTest(cambio=cambio):
                res = deepcopy(self.res)
                if cambio == "objetivo":
                    res["T_obj"] = .5
                elif cambio == "liquidez":
                    res["df"]["liq_exec"] = False
                elif cambio == "calidad":
                    res["confiable"] = False
                elif cambio == "arbitraje":
                    res["df"]["viol_alguna"] = True
                else:
                    res["df"]["spread_rel"] = .8
                filas = adaptador.filas_modelo(res, self.cfg)
                self.assertEqual(len(filas), 2)
                self.assertEqual({f["lado"] for f in filas}, {"MANTENER"})


class RestriccionesAdaptadorTests(unittest.TestCase):
    def test_freno_diario_persiste_aunque_el_equity_se_recupere(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(api,'PAUSA',Path(tmp)/'PAUSAR_ENTRADAS'):
            rest=Mock()
            rest.request.return_value=dict(equity='98000',last_equity='100000')
            self.assertIn('Freno diario',api.persistir_freno_diario(rest,{}))
            texto=api.PAUSA.read_text()
            rest.request.return_value=dict(equity='101000',last_equity='100000')
            self.assertIsNone(api.persistir_freno_diario(rest,{}))
            self.assertEqual(api.PAUSA.read_text(),texto)

    def test_envio_requiere_identidad_antes_de_cargar_cliente(self):
        for modo in ("paper", "monitoreo"):
            with self.subTest(modo=modo), patch.object(adaptador, "cargar_api") as cargar:
                with self.assertRaisesRegex(ValueError, "cuenta-esperada"):
                    adaptador.ejecutar({}, modo=modo, enviar=True)
                cargar.assert_not_called()

    def test_envio_solo_en_paper_y_monitoreo(self):
        for modo in ("conexion", "actualizar", "live", "real"):
            with self.subTest(modo=modo), patch.object(adaptador, "cargar_api") as cargar:
                with self.assertRaises(ValueError):
                    adaptador.ejecutar({}, modo=modo, enviar=True, cuenta_esperada="cuenta-ficticia")
                cargar.assert_not_called()

    def test_configuracion_se_copia_y_callbacks_actuales_se_conectan(self):
        cfg = {"tickers": ["COP"], "modelo_precio": "bs", "butterfly_habilitada": True}
        original = deepcopy(cfg)
        falso = SimpleNamespace(ejecutar=Mock(return_value="fin"))
        with patch.object(adaptador, "cargar_api", return_value=falso), patch.object(adaptador.p2.parte1, "test_unitario", return_value=True):
            resultado = adaptador.ejecutar(cfg, modo="paper", enviar=True, cuenta_esperada="cuenta-ficticia")
        self.assertEqual(resultado, "fin")
        self.assertEqual(cfg, original)
        call = falso.ejecutar.call_args
        self.assertIs(call.kwargs["descargar"], adaptador.descargar_actual)
        self.assertIs(call.kwargs["recalibrar"], adaptador.recalibrar_para_paper)
        self.assertTrue(call.args[0]["butterfly_habilitada"])
        self.assertEqual(call.args[0]["estrategia_paper"], "mixta")
        self.assertTrue(call.args[0]['freno_riesgo_activo'])
        self.assertFalse(call.args[0]['permitir_entradas_indicative'])
        self.assertTrue(call.args[0]['permitir_entradas_modelo'])
        self.assertEqual(call.args[0]['max_edad_modelo_segundos'],60)

    def test_adaptador_respeta_indicative_explicito_y_conserva_el_freno(self):
        falso=SimpleNamespace(ejecutar=Mock(return_value='fin'))
        cfg=dict(modelo_precio='bs',freno_riesgo_activo=False,max_edad_modelo_segundos=20,
                 permitir_entradas_indicative=True)
        with patch.object(adaptador,'cargar_api',return_value=falso):
            adaptador.ejecutar(cfg,modo='paper',enviar=False)
        recibido=falso.ejecutar.call_args.args[0]
        self.assertTrue(recibido['freno_riesgo_activo'])
        self.assertTrue(recibido['permitir_entradas_indicative'])
        self.assertEqual(recibido['max_edad_modelo_segundos'],20)

    def test_cliente_preview_bloquea_toda_mutacion_antes_de_rest(self):
        cliente = object.__new__(api.ClientePaper)
        cliente.enviar = False
        with patch.object(api.Alpaca, "request", return_value={}) as rest:
            for kwargs in ({"payload": {}}, {"payload": {"symbol": "COP"}},
                           {"method": "POST"}, {"method": "DELETE"}, {"method": "PATCH"}):
                with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, "Vista previa"):
                    cliente.request("/v2/orders", **kwargs)
            rest.assert_not_called()
            self.assertEqual(cliente.request("/v2/account", method="GET"), {})
            rest.assert_called_once()

    def test_cliente_rechaza_endpoint_real_sin_acceder_a_red(self):
        cliente = object.__new__(api.ClientePaper)
        cliente.enviar = True
        cliente.base = "https://api.alpaca.markets"
        with patch("comprar_alpaca.urlopen") as red:
            with self.assertRaisesRegex(ValueError, "Endpoint no permitido"):
                cliente.request("/v2/orders", payload={"symbol": "COP"})
            red.assert_not_called()

    def test_edad_modelo_configurable_bloquea_antes_de_validar_contrato(self):
        ahora = datetime(2026, 10, 14, 15, 0, tzinfo=timezone.utc)
        for campo, mensaje in (("quote_timestamp", "Quote del modelo antigua"),
                               ("modelo_cotizacion_mas_antigua", "Superficie del modelo desactualizada")):
            with self.subTest(campo=campo):
                fila = dict(lado="COMPRAR", viol_estatica=False,
                            quote_timestamp=ahora.isoformat(),
                            modelo_cotizacion_mas_antigua=ahora.isoformat())
                # 90 s cabe en el valor legado (900 s OPRA), pero no en 60 s.
                fila[campo] = (ahora - timedelta(seconds=90)).isoformat()
                contrato = Mock()
                contrato.get.side_effect = AssertionError("No debe validar contrato con modelo viejo")
                with patch("comprar_alpaca.urlopen") as red:
                    with self.assertRaisesRegex(ValueError, mensaje):
                        api.bot.preparar(fila, contrato, {}, ahora, feed="opra",
                                         config={"max_edad_modelo_segundos": 60})
                    red.assert_not_called()
                contrato.get.assert_not_called()


class CLITests(unittest.TestCase):
    def test_respeta_modo_y_envio_configurados_por_usuario(self):
        with patch.object(adaptador, "ejecutar", return_value="actualizado") as ejecutar, patch.object(adaptador.p2, "main") as local:
            self.assertEqual(adaptador.p2.cli([]), "actualizado")
        self.assertEqual(ejecutar.call_args.kwargs["modo"], adaptador.p2.MODO_EJECUCION)
        self.assertEqual(ejecutar.call_args.kwargs["enviar"], adaptador.p2.ENVIAR_ORDENES)
        local.assert_not_called()

    def test_snapshot_deriva_a_analisis_local(self):
        with patch.object(adaptador, "ejecutar") as ejecutar, patch.object(adaptador.p2, "main", return_value="analizado") as local:
            self.assertEqual(adaptador.p2.cli(["--snapshot", "fixture.csv"]), "analizado")
        ejecutar.assert_not_called()
        self.assertEqual(local.call_args.args[0]["csv_snapshot"], str(Path("fixture.csv").resolve()))

    def test_snapshot_y_paper_o_envio_en_analisis_se_rechazan_antes_de_api(self):
        for argv in (["--snapshot", "fixture.csv", "--modo", "paper"], ["--modo", "analisis", "--enviar"]):
            with self.subTest(argv=argv), patch.object(adaptador, "ejecutar") as ejecutar, patch.object(adaptador, "cargar_api") as cargar, redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    adaptador.p2.cli(argv)
                self.assertEqual(error.exception.code, 2)
                ejecutar.assert_not_called()
                cargar.assert_not_called()


class FakeREST:
    """Cuenta y mercado ficticios; cualquier ruta no prevista falla el test."""
    def __init__(self):
        self.mutaciones = []
        self.is_open = True

    def request(self, path, params=None, payload=None, data=False, method=None):
        if payload is not None or (method and method.upper() != "GET"):
            self.mutaciones.append((path, payload, method))
            raise AssertionError("La prueba no esperaba mutaciones REST")
        if path == "/v2/account":
            return dict(id="cuenta-ficticia", status="ACTIVE", options_trading_level=3,
                        options_buying_power="10000", buying_power="10000")
        if path == "/v2/clock":
            return dict(is_open=self.is_open, next_open="2026-10-15T13:30:00Z")
        if path in ("/v2/positions", "/v2/orders"):
            return []
        raise AssertionError(f"Ruta REST inesperada: {path}")


class EjecutorIntegracionTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.paper = self.tmp / "08_Paper_trading"
        self.paper.mkdir()
        self.rest = FakeREST()
        for obj, nombre, valor in ((api, "BASE", self.paper), (api.bot, "BASE", self.paper),
                                  (api.bot, "STOP", self.paper / "DETENER_PAPER")):
            self.stack.enter_context(patch.object(obj, nombre, valor))
        self.stack.enter_context(patch.object(api, "ClientePaper", return_value=self.rest))
        self.red = self.stack.enter_context(patch("comprar_alpaca.urlopen", side_effect=AssertionError("Red prohibida en tests")))
        self.cfg = dict(estrategia_paper="modelo_cubierto", tickers=["COP"],
                        butterfly_habilitada=False, cobertura_delta=True, enviar_cobertura=False)
        self.fila = dict(contrato="COP261120C00100000", ticker="COP", lado="COMPRAR",
                         delta_ibt=.5, B_ibt=-45., modelo_confiable=True,
                         quote_timestamp=datetime.now(timezone.utc).isoformat())

    def correr(self, modo="paper", **kwargs):
        return api.ejecutar(self.cfg, modo=modo, enviar=False, cuenta_esperada="cuenta-ficticia",
                           feed="indicative", presupuesto=1000., max_trades=1,
                           contratos=1, ciclos=1, intervalo=1, **kwargs)

    def test_descarga_precede_calibracion_y_candidatas_reciben_solo_la_foto_nueva(self):
        eventos = []
        rows = [{"marca": "foto_nueva"}]
        def descargar(cliente, cfg, feed, destino):
            eventos.append("descarga")
            self.assertIs(cliente, self.rest)
            self.assertTrue(destino.is_dir())
            return rows
        def recalibrar(foto, cfg, destino):
            eventos.append("calibracion")
            self.assertIs(foto, rows)
            return [self.fila, dict(self.fila, contrato="OTRO", lado="MANTENER")]
        def candidatas(cliente, registro, filas, args):
            eventos.append("entradas")
            self.assertEqual([f["contrato"] for f in filas], [self.fila["contrato"]])
            self.assertFalse(args.enviar)
            return []
        with patch.object(api.bot, "enviar_candidatas", side_effect=candidatas):
            self.correr(descargar=descargar, recalibrar=recalibrar)
        self.assertEqual(eventos, ["descarga", "calibracion", "entradas"])
        self.assertEqual(self.rest.mutaciones, [])
        self.red.assert_not_called()

    def test_descarga_fallida_no_calibra_ni_abre_ordenes(self):
        recalibrar = Mock()
        with patch.object(api.bot, "enviar_candidatas") as candidatas, patch.object(api.butterfly, "abrir") as abrir, patch.object(api.cobertura, "revisar") as cobertura:
            with self.assertRaisesRegex(ConnectionError, "fuente indisponible"):
                self.correr(descargar=Mock(side_effect=ConnectionError("fuente indisponible")), recalibrar=recalibrar)
        recalibrar.assert_not_called()
        candidatas.assert_not_called()
        abrir.assert_not_called()
        cobertura.assert_not_called()
        estado = json.loads((self.paper / "estado_api.json").read_text(encoding="utf-8"))
        self.assertIn("fuente indisponible", estado["error"])
        self.assertEqual(self.rest.mutaciones, [])

    def test_pausa_aperturas_conserva_revision_y_no_invoca_ejecutores(self):
        self.cfg['freno_riesgo_activo']=True
        pausa=self.paper/'PAUSAR_ENTRADAS';pausa.touch()
        with patch.object(api,'PAUSA',pausa),patch.object(api,'supervisar',return_value=[]) as salidas,\
             patch.object(api.bot,'enviar_candidatas') as compras,patch.object(api.butterfly,'abrir') as paquetes:
            self.correr(descargar=Mock(return_value=[]),recalibrar=Mock(return_value=[self.fila]))
        self.assertGreaterEqual(salidas.call_count,2)
        compras.assert_not_called();paquetes.assert_not_called()
        estado=json.loads((self.paper/'estado_api.json').read_text())
        self.assertFalse(estado['aperturas_habilitadas'])
        self.assertEqual(self.rest.mutaciones,[])

    def test_falla_datos_configurada_conserva_stops_y_no_usa_delta_vieja(self):
        self.cfg['continuar_si_falla_datos']=True
        with patch.object(api.bot,'enviar_candidatas') as compras, patch.object(api.cobertura,'revisar') as hedge:
            self.correr(descargar=Mock(side_effect=ConnectionError('sin fuente')),recalibrar=Mock())
        compras.assert_not_called(); hedge.assert_not_called()
        estado=json.loads((self.paper/'estado_api.json').read_text())
        self.assertTrue(estado['entradas_bloqueadas'])
        proceso=json.loads((self.tmp/'09_Monitoreo_y_stop_loss'/'estado_proceso.json').read_text())
        self.assertFalse(proceso['monitor_activo'])

    def test_modo_continuo_finaliza_con_archivo_detener(self):
        self.cfg['monitoreo_continuo']=True
        self.rest.is_open=False
        with patch.object(api.time,'sleep',side_effect=lambda *a: api.bot.STOP.touch()):
            self.correr()
        self.assertTrue(api.bot.STOP.exists())
        proceso=json.loads((self.tmp/'09_Monitoreo_y_stop_loss'/'estado_proceso.json').read_text())
        self.assertFalse(proceso['monitor_activo'])

    def test_cobertura_usa_solo_delta_guardada_despues_de_descargar_y_calibrar(self):
        eventos = []
        guardar_original = api.cobertura.guardar_modelos
        def descargar(*args):
            eventos.append("descarga")
            return [{"marca": "foto_nueva"}]
        def recalibrar(*args):
            eventos.append("calibracion")
            return [self.fila]
        def guardar(registro, filas):
            eventos.append("guardar" if filas else "invalidar_previas")
            return guardar_original(registro, filas)
        def cobertura(cliente, registro, cfg, enviar):
            eventos.append("cobertura")
            row = registro.db.execute("SELECT datos FROM modelos_delta").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(json.loads(row[0])["quote_timestamp"], self.fila["quote_timestamp"])
            return []
        with patch.object(api.cobertura, "guardar_modelos", side_effect=guardar), patch.object(api.cobertura, "revisar", side_effect=cobertura):
            self.correr(modo="monitoreo", descargar=descargar, recalibrar=recalibrar)
        self.assertEqual(eventos, ["invalidar_previas", "descarga", "calibracion", "guardar", "cobertura"])

    def test_calibracion_vacia_elimina_delta_previa_solo_de_la_cuenta_actual(self):
        reg = api.bot.Registro(self.paper / "prueba_modelos.sqlite3", "cuenta-A")
        try:
            api.cobertura.guardar_modelos(reg, [self.fila])
            reg.account = "cuenta-B"
            api.cobertura.guardar_modelos(reg, [dict(self.fila, delta_ibt=.75)])
            reg.account = "cuenta-A"
            api.cobertura.guardar_modelos(reg, [])
            filas = reg.db.execute("SELECT cuenta, datos FROM modelos_delta").fetchall()
            self.assertEqual([f["cuenta"] for f in filas], ["cuenta-B"])
            self.assertEqual(json.loads(filas[0]["datos"])["delta_ibt"], .75)
        finally:
            reg.db.close()

    def test_cobertura_bloquea_superficie_antigua_aunque_quote_individual_sea_actual(self):
        reg = api.bot.Registro(self.paper / "prueba_frescura.sqlite3", "cuenta-ficticia")
        ahora = datetime.now(timezone.utc)
        simbolo = "COP" + (ahora + timedelta(days=30)).strftime("%y%m%d") + "C00100000"
        orden = dict(symbol=simbolo, qty="1", position_intent="buy_to_open", client_order_id="compra-ficticia")
        original_request = self.rest.request
        def request(path, *args, **kwargs):
            if path == "/v2/positions":
                return [{"symbol": simbolo, "qty": "1"}]
            return original_request(path, *args, **kwargs)
        try:
            reg.reservar(orden, Decimal(100), Decimal(1000), 1)
            reg.actualizar(orden["client_order_id"], dict(status="filled", filled_qty="1"))
            fila = dict(self.fila, contrato=simbolo,
                        quote_timestamp=ahora.isoformat(),
                        modelo_cotizacion_mas_antigua=(ahora - timedelta(seconds=1800)).isoformat())
            api.cobertura.guardar_modelos(reg, [fila])
            with patch.object(self.rest, "request", side_effect=request):
                resultado = api.cobertura.revisar(self.rest, reg,
                    dict(self.cfg, max_edad_delta_segundos=1200), enviar=True)
            self.assertEqual(len(resultado), 1)
            self.assertEqual(resultado[0]["estado"], "bloqueado")
            self.assertIn("Delta antigua", resultado[0]["motivo"])
            self.assertEqual(reg.db.execute("SELECT count(*) FROM hedge_ordenes").fetchone()[0], 0)
            self.assertEqual(self.rest.mutaciones, [])
        finally:
            reg.db.close()

    def test_monitoreo_recalibra_y_guarda_delta_sin_abrir_opciones_o_butterflies(self):
        self.cfg.update(estrategia_paper="mixta", butterfly_habilitada=True)
        rows = [{"marca": "foto_nueva"}]
        descargar = Mock(return_value=rows)
        recalibrar = Mock(return_value=[self.fila])
        with patch.object(api.bot, "enviar_candidatas") as candidatas, patch.object(api.butterfly, "abrir") as abrir, patch.object(api.butterfly, "detectar") as detectar:
            self.correr(modo="monitoreo", descargar=descargar, recalibrar=recalibrar)
        descargar.assert_called_once()
        recalibrar.assert_called_once()
        self.assertIs(recalibrar.call_args.args[0], rows)
        candidatas.assert_not_called()
        abrir.assert_not_called()
        detectar.assert_not_called()
        with closing(sqlite3.connect(self.paper / "paper_ordenes.sqlite3")) as db:
            guardadas = db.execute("SELECT contrato, datos FROM modelos_delta").fetchall()
            self.assertEqual(db.execute("SELECT count(*) FROM ordenes").fetchone()[0], 0)
        self.assertEqual(len(guardadas), 1)
        self.assertEqual(json.loads(guardadas[0][1])["delta_ibt"], .5)
        self.assertEqual(self.rest.mutaciones, [])

    def test_mercado_cerrado_no_descarga_ni_calibra_ni_abre(self):
        self.rest.is_open = False
        descargar, recalibrar = Mock(), Mock()
        with patch.object(api.bot, "enviar_candidatas") as candidatas:
            self.correr(descargar=descargar, recalibrar=recalibrar)
        descargar.assert_not_called()
        recalibrar.assert_not_called()
        candidatas.assert_not_called()
        self.assertEqual(self.rest.mutaciones, [])

    def test_salida_simple_separa_detalles_y_escribe_resumen_sin_ordenes(self):
        import salidas
        self.cfg['salida_simple'] = True
        def descargar(cliente, cfg, feed, destino):
            print('Detalle tecnico de descarga')
            return []
        with patch.object(salidas, 'RAIZ', self.tmp), patch.object(api.bot, 'enviar_candidatas', return_value=[]):
            self.correr(descargar=descargar, recalibrar=Mock(return_value=[self.fila]))
        corridas = list((self.paper / 'corridas_api').iterdir())
        self.assertEqual(len(corridas), 1)
        self.assertTrue((corridas[0] / 'RESUMEN.txt').exists())
        self.assertTrue((corridas[0] / 'detalle' / 'resultado.json').exists())
        self.assertIn('Detalle tecnico', (corridas[0] / 'detalle' / 'ejecucion.log').read_text())
        self.assertIn('VISTA PREVIA', (self.tmp / 'Resultados' / 'paper.txt').read_text())
        self.assertEqual(self.rest.mutaciones, [])


if __name__ == "__main__":
    unittest.main()
