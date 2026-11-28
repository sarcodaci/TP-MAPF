"""Perfil PAPER de riesgo: propagacion CLI y limites con cartera heredada, sin red."""
from copy import deepcopy
from contextlib import redirect_stdout
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
import sys
import io
import json
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / '08_Paper_trading' / '_api'))

import alpaca_parte2 as adaptador
import configuracion_alpaca as configuracion
import freno_riesgo as freno
import paper_bot as bot
import cobertura
import ibt_mapf_parte2 as p2
from perfiles_paper import aplicar


# Campos economicos de la consulta de solo lectura del 18/11/2026. La prueba
# conserva un fixture fijo para funcionar sin credenciales ni archivos de cuenta.
CUENTA = dict(equity='94049.06', last_equity='94474.06')
POSICIONES = [
    dict(symbol='EQT261218P00057500', asset_class='us_option', qty='-1',
         side='short', avg_entry_price='6.7', market_value='-810'),
    dict(symbol='EQT261218P00060000', asset_class='us_option', qty='-1',
         side='short', avg_entry_price='7.65', market_value='-990'),
]


class PerfilRiesgoCLITests(unittest.TestCase):
    def ejecutar_cli(self, *extras):
        api = SimpleNamespace(ejecutar=Mock(return_value='capturado-sin-red'))
        with patch.object(adaptador, 'cargar_api', return_value=api), \
             patch.object(p2, 'cuenta_paper', return_value='PAPER-PRUEBA'), \
             patch.object(configuracion, 'crear_cliente',
                          side_effect=AssertionError('La prueba no debe conectar al broker')):
            resultado = p2.cli(['--modo', 'paper', '--modelo', 'heston',
                                '--no-enviar', *extras])
        self.assertEqual(resultado, 'capturado-sin-red')
        api.ejecutar.assert_called_once()
        return api.ejecutar.call_args.args[0], api.ejecutar.call_args.kwargs

    def test_perfil_riesgo_llega_hasta_api_con_presupuesto_y_frenos(self):
        cfg, args = self.ejecutar_cli('--perfil', 'riesgo')
        self.assertEqual(cfg['perfil_paper'], 'riesgo')
        self.assertEqual(cfg['modelo_precio'], 'heston')
        self.assertTrue(cfg['freno_riesgo_activo'])
        self.assertFalse(cfg['enviar_cobertura'])
        self.assertTrue(cfg['cobertura_delta'])
        self.assertEqual(cfg['p_be_max'], .85)
        self.assertEqual(cfg['p_be_max_riesgo'], .85)
        self.assertIsNone(cfg['riesgo_max_entrada_pct'])
        self.assertIsNone(cfg['riesgo_total_max_pct'])
        self.assertIsNone(cfg['riesgo_max_ticker_pct'])
        self.assertTrue(cfg['usar_presupuesto_completo'])
        self.assertEqual(cfg['limite_perdida_diaria_pct'], .03)
        self.assertIsNone(args['presupuesto'])
        self.assertIsNone(args['max_trades'])
        self.assertIsNone(args['contratos'])
        self.assertFalse(args['enviar'])

    def test_presupuesto_y_max_trades_explicitos_prevalecen_sobre_perfil(self):
        _, args = self.ejecutar_cli('--perfil', 'riesgo',
                                   '--presupuesto', '6000', '--max-trades', '4')
        self.assertEqual(args['presupuesto'], 6000)
        self.assertEqual(args['max_trades'], 4)
        self.assertIsNone(args['contratos'])
        self.assertFalse(args['enviar'])

    def test_default_controlado_conserva_presupuesto_y_cap_pbe(self):
        cfg, args = self.ejecutar_cli()
        self.assertEqual(cfg['perfil_paper'], 'controlado')
        self.assertEqual(cfg['p_be_max'], .65)
        self.assertEqual(cfg['p_be_max_riesgo'], .65)
        self.assertTrue(cfg['enviar_cobertura'])
        self.assertEqual(args['presupuesto'], 1000)
        self.assertEqual(args['max_trades'], 3)
        self.assertEqual(args['contratos'], 1)
        self.assertFalse(args['enviar'])

    def test_launcher_propaga_perfil_sin_conectar_broker(self):
        with tempfile.TemporaryDirectory() as tmp:
            pausa = Path(tmp) / 'PAUSAR_ENTRADAS'
            with patch.object(configuracion, 'PAUSAR_ENTRADAS', pausa), \
                 patch.object(configuracion, 'cuenta_paper', return_value='PAPER-PRUEBA'), \
                 patch.object(configuracion, 'crear_cliente',
                              side_effect=AssertionError('Sin broker')), \
                 patch.object(p2, 'cli', return_value='capturado') as cli:
                resultado = configuracion.iniciar_bot(False, continuo=False,
                                                     modelo='heston', perfil='riesgo')
            self.assertFalse(pausa.exists())
        self.assertEqual(resultado, 'capturado')
        args = cli.call_args.args[0]
        self.assertEqual(args[args.index('--perfil') + 1], 'riesgo')
        self.assertEqual(args[args.index('--modelo') + 1], 'heston')
        self.assertEqual(args[args.index('--modo') + 1], 'paper')
        self.assertEqual(args[args.index('--ciclos') + 1], '1')
        self.assertIn('--no-enviar', args)
        self.assertNotIn('--enviar', args)


class PerfilRiesgoCarteraTests(unittest.TestCase):
    def evaluar(self, perfil='riesgo', cuenta=None, pbe='.8067'):
        cfg = aplicar(deepcopy(p2.CONFIG), perfil)
        return freno.evaluar_limites(cuenta or deepcopy(CUENTA), deepcopy(POSICIONES),
                                    cfg, '411.30', ticker='COP', feed='opra',
                                    p_breakeven=pbe)

    def test_admite_cop_con_dos_puts_eqt_heredadas_y_controlado_bloquea(self):
        cartera = freno.perdida_terminal_cartera(deepcopy(POSICIONES))
        self.assertEqual(cartera['total_usd'], D('10317.60'))
        resultado = self.evaluar()
        self.assertEqual(D(resultado['riesgo_total_proyectado_usd']), D('10728.90'))
        self.assertEqual(D(resultado['riesgo_ticker_proyectado_usd']), D('411.30'))
        self.assertLess(D(resultado['riesgo_total_proyectado_usd']),
                        D(resultado['limite_total_usd']))
        with self.assertRaisesRegex(ValueError, 'pBE'):
            self.evaluar('controlado')
        with self.assertRaisesRegex(ValueError, 'entrada|agregada'):
            self.evaluar('controlado', pbe='.65')

    def test_limite_diario_3pct_bloquea_en_punto_de_corte(self):
        corte = D(CUENTA['last_equity']) * D('.97')
        with self.assertRaisesRegex(ValueError, 'pérdida diaria'):
            self.evaluar(cuenta=dict(CUENTA, equity=str(corte)))
        resultado = self.evaluar(cuenta=dict(CUENTA, equity=str(corte + D('.01'))))
        self.assertEqual(D(resultado['limite_diario_usd']), D('2834.2218'))

    def test_pbe_superior_al_85pct_sigue_bloqueado(self):
        self.evaluar(pbe='.85')
        with self.assertRaisesRegex(ValueError, 'pBE'):
            self.evaluar(pbe='.85001')


class PerfilRiesgoEjecutorTests(unittest.TestCase):
    """La put COP del replay debe superar el ejecutor sin comprar acciones."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.raiz = Path(self.tmp.name)
        self.registro = bot.Registro(self.raiz / 'ordenes.sqlite3', 'cuenta-sintetica')
        self.addCleanup(self.registro.db.close)
        self.ahora = datetime(2026, 11, 16, 16, 7, tzinfo=timezone.utc)
        for nombre, valor in (('BASE', self.raiz), ('STOP', self.raiz / 'DETENER_PAPER'),
                              ('ahora', self.ahora)):
            sustituto = patch.object(bot, nombre, return_value=valor) if nombre == 'ahora' else patch.object(bot, nombre, valor)
            sustituto.start()
            self.addCleanup(sustituto.stop)
        pausa = patch.object(freno, 'PAUSA', self.raiz / 'PAUSAR_ENTRADAS')
        pausa.start()
        self.addCleanup(pausa.stop)
        self.cfg = aplicar(deepcopy(p2.CONFIG), 'riesgo')
        self.cfg['modelo_precio'] = 'heston'
        self.args = SimpleNamespace(
            enviar=False, feed='indicative', presupuesto=D('25000'),
            max_ordenes=10, cantidad=1,
            configuracion=dict(modelo=self.cfg, paper=dict(min_open_interest=20, max_edad_oi_dias=4)))
        # Datos economicos del plan COP261204P00141000 del replay del lunes.
        self.fila = dict(
            contrato='COP261204P00141000', ticker='COP', tipo='put', strike=141.,
            venc='2026-12-04', lado='COMPRAR', modelo_precio='heston',
            arbol=4.4787513303, margen_modelo_precio=.2393393445,
            margen_numerico=0., edge=.095049225, riesgo_aprobado=True,
            cantidad_plan=1, stop_loss_plan=3.75, cerrar_antes_de='2026-12-04',
            quote_timestamp='2026-11-16T16:06:55.271802+00:00',
            modelo_cotizacion_mas_antigua='2026-11-16T16:06:20.007394+00:00',
            modelo_fecha='2026-11-16', source_feed='Alpaca indicative',
            viol_estatica=False, delta_ibt=-.5155193549, spot_arbol=140.69)
        self.quote = dict(t=self.fila['quote_timestamp'], bp='3.86', ap='4.09',
                          bs=27, **{'as': 27})
        self.posts = []
        self.politica_antes_del_post = None
        self.api = SimpleNamespace(request=self.request)
        # Los shorts deben estar atribuidos al bot para que el preflight no
        # los interprete como posiciones manuales sin garantia verificable.
        for i, posicion in enumerate(POSICIONES):
            cid = 'fer-garant-heredada-' + str(i)
            orden = dict(symbol=posicion['symbol'], qty='1', side='sell', type='limit',
                         limit_price=posicion['avg_entry_price'], time_in_force='day',
                         position_intent='sell_to_open', client_order_id=cid)
            self.registro.reservar(orden, D('6000'), D('25000'), 10)
            self.registro.actualizar(cid, dict(status='filled', filled_qty='1',
                filled_avg_price=posicion['avg_entry_price'], filled_at='2026-11-16T15:00:00+00:00'))

    def request(self, path, params=None, payload=None, data=False, method=None):
        if payload is not None:
            self.assertEqual(path, '/v2/orders')
            self.assertEqual(payload['symbol'], self.fila['contrato'])
            cid = payload['client_order_id']
            # Esta asercion ocurre dentro del POST falso: la proteccion ya debe
            # estar persistida incluso si luego se pierde la respuesta HTTP.
            self.politica_antes_del_post = self.registro.politicas()[cid]
            self.assertEqual(D(self.registro.protecciones()[cid]['stop']), D('3.75'))
            self.posts.append(deepcopy(payload))
            return dict(id='orden-falsa', status='new', filled_qty='0')
        self.assertIn(method, (None, 'GET'))
        if path == '/v2/account':
            return dict(CUENTA, status='ACTIVE', options_trading_level=3,
                        cash='95849.06', options_buying_power='84099.06')
        if path == '/v2/positions':
            return deepcopy(POSICIONES)
        if path == '/v2/orders':
            return []
        if path == '/v2/clock':
            return dict(is_open=True)
        if path == '/v2/orders:by_client_order_id':
            raise HTTPError('', 404, 'no existe en broker falso', {}, None)
        if path == '/v2/options/contracts/' + self.fila['contrato']:
            return dict(symbol=self.fila['contrato'], tradable=True, status='active',
                        type='put', strike_price='141', expiration_date='2026-12-04',
                        size='100', ppind=True, open_interest='1000',
                        open_interest_date='2026-11-16')
        if path == '/v1beta1/options/quotes/latest':
            return dict(quotes={self.fila['contrato']: deepcopy(self.quote)})
        self.fail('Consulta inesperada al broker falso: ' + path)

    def ejecutar(self):
        with patch.object(cobertura, 'validar_entrada',
                          side_effect=AssertionError('El perfil direccional no reserva acciones')) as cobertura_entrada, \
             redirect_stdout(io.StringIO()):
            resultado = bot.enviar_candidatas(self.api, self.registro, [self.fila], self.args)
        cobertura_entrada.assert_not_called()
        self.assertEqual(len(resultado), 1)
        return resultado[0]

    def test_put_aprobada_llega_preview_con_freno_real_y_sin_acciones(self):
        decision = self.ejecutar()
        self.assertEqual(decision['estado'], 'vista_previa', decision)
        self.assertFalse(decision['cobertura_acciones_habilitada'])
        self.assertEqual(D(decision['reserva_cobertura_usd']), D('0'))
        self.assertEqual(D(decision['prima_maxima']), D('410'))
        self.assertEqual(D(decision['perdida_maxima_usd']), D('411.30'))
        self.assertEqual(D(decision['freno_riesgo']['perdida_maxima_entrada_usd']), D('411.30'))
        self.assertEqual(D(decision['freno_riesgo']['riesgo_total_proyectado_usd']), D('10728.90'))
        self.assertEqual(self.args.riesgo_reservado_preview_usd, D('411.30'))
        self.assertEqual(len(self.registro.filas()), 2)
        self.assertFalse(self.posts)

    def test_dimensiona_con_todo_el_poder_de_compra_sin_tope_25000(self):
        self.args.presupuesto=None
        self.args.max_ordenes=None
        self.args.cantidad=None
        self.fila['cantidad_plan']=1000
        self.quote.update(bs=500,**{'as':500})
        decision=self.ejecutar()
        self.assertEqual(decision['estado'],'vista_previa',decision)
        self.assertEqual(decision['orden']['qty'],'205')
        prima=D(decision['prima_maxima'])
        self.assertGreater(prima,D('25000'))
        self.assertLessEqual(prima,D('84099.06'))
        self.assertLess(D('84099.06')-prima,D(decision['orden']['limit_price'])*100)
        self.assertFalse(self.posts)

    def test_post_falso_conserva_stop_y_politica_antes_de_envio(self):
        self.args.enviar = True
        decision = self.ejecutar()
        self.assertEqual(decision['estado'], 'new', decision)
        self.assertEqual(len(self.posts), 1)
        politica = self.politica_antes_del_post
        self.assertEqual(D(politica['stop_loss']), D('3.75'))
        self.assertEqual(D(politica['take_profit']), D('4.20'))
        self.assertAlmostEqual(float(politica['p_breakeven_neto']), .8066666666666666)
        self.assertEqual(D(decision['perdida_maxima_usd']), D('411.30'))
        cid = self.posts[0]['client_order_id']
        self.assertEqual(self.registro.politicas()[cid], politica)
        self.assertEqual(self.registro.atribuciones()[cid]['freno_riesgo'], decision['freno_riesgo'])
        orden_persistida = next(r for r in self.registro.filas() if r['client_id'] == cid)
        self.assertEqual(orden_persistida['estado'], 'new')
        self.assertEqual(json.loads(orden_persistida['payload'])['position_intent'], 'buy_to_open')


if __name__ == '__main__':
    unittest.main()
