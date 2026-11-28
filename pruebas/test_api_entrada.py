import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

path=Path(__file__).resolve().parents[1]/'08_Paper_trading/api_alpaca.py'
spec=importlib.util.spec_from_file_location('api_alpaca',path)
api=importlib.util.module_from_spec(spec);spec.loader.exec_module(api)

class EntradaAPI(unittest.TestCase):
    def test_preview_bloquea_toda_mutacion(self):
        client=object.__new__(api.ClientePaper);client.enviar=False
        with patch.object(api.Alpaca,'request') as request:
            for kwargs in ({'payload':{}},{'method':'POST'},{'method':'DELETE'},{'method':'PATCH'}):
                with self.assertRaises(ValueError):client.request('/v2/orders',**kwargs)
            request.assert_not_called()
            client.request('/v2/account')
            request.assert_called_once()

    def test_identidad_antes_de_enviar(self):
        cuenta={'id':'nueva','account_number':'123'}
        for esperada in ('','vieja'):
            with self.assertRaises(ValueError):api.verificar_identidad(cuenta,esperada,True)
        api.verificar_identidad(cuenta,'nueva',True)
        api.verificar_identidad(cuenta,'123',True)
        api.verificar_identidad(cuenta,' 123 ',True)
        with self.assertRaisesRegex(ValueError,'cuenta esperada otra') as error:
            api.verificar_identidad(cuenta,'otra',True)
        self.assertNotIn('123',str(error.exception))
        self.assertNotIn('nueva',str(error.exception))

    def test_preview_consulta_sin_cancelar_pendientes(self):
        from test_api_bot import FakeAPI
        from decimal import Decimal
        import tempfile
        from datetime import timedelta
        with tempfile.TemporaryDirectory() as tmp,patch.object(api.bot,'BASE',Path(tmp)):
            reg=api.bot.Registro(Path(tmp)/'reg.db','account')
            try:
                fake=FakeAPI()
                order={'symbol':'COP260930C00145000','qty':'1','limit_price':'1','position_intent':'buy_to_open','client_order_id':'prueba'}
                reg.reservar(order,Decimal(100),Decimal(1000),3)
                fake.request('/v2/orders',payload=order)
                reg.db.execute('UPDATE ordenes SET creado=?',((api.bot.ahora()-timedelta(days=1)).isoformat(),))
                reg.db.commit()
                api.bot.seguimiento(fake,reg,caducidad=1,permitir_cancelar=False)
                self.assertEqual(fake.deletes,[])
                self.assertEqual(reg.filas()[0]['estado'],'new')
            finally:reg.db.close()

    def test_tp_despacha_conexion_sin_calibrar(self):
        import ibt_mapf_parte2 as tp
        with patch('alpaca_parte2.ejecutar') as ejecutar, patch.object(tp, 'main') as calibrar, \
                patch.object(tp,'cuenta_paper',return_value='paper-test-account'):
            tp.cli(['--modo', 'conexion', '--no-enviar'])
            ejecutar.assert_called_once()
            self.assertEqual(ejecutar.call_args.kwargs['modo'], 'conexion')
            self.assertFalse(ejecutar.call_args.kwargs['enviar'])
            self.assertEqual(ejecutar.call_args.kwargs['cuenta_esperada'],'paper-test-account')
            calibrar.assert_not_called()

if __name__=='__main__':unittest.main()
