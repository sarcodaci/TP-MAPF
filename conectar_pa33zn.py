"""Carga claves de PA33ZN en memoria y opcionalmente inicia el bot PAPER.

No necesita ejecutar scripts de PowerShell ni guardar las claves en disco.
"""
import argparse
from contextlib import ExitStack
import getpass
import os
from pathlib import Path
import sys
import warnings
from configuracion_alpaca import cuenta_paper, usar_credenciales

CUENTA = cuenta_paper()
RAIZ = Path(__file__).resolve().parent
DETENER = RAIZ / '08_Paper_trading' / 'DETENER_PAPER'
VARIABLES = ('ALPACA_PAPER_API_KEY', 'ALPACA_PAPER_SECRET_KEY', 'ALPACA_CUENTA_PAPER_ESPERADA')


def limpiar_cache():
    datos = sys.modules.get('descargar_datos')
    if datos is not None:
        datos._HEADERS = None


def crear_cliente():
    from alpaca_parte2 import cargar_api
    return cargar_api().ClientePaper(False)


def iniciar_bot(enviar):
    from ibt_mapf_parte2 import cli
    return cli(['--modo', 'paper', '--modelo', 'bs', '--feed', 'indicative',
                '--perfil', 'operativo', '--intervalo', '10', '--continuo',
                '--cuenta-esperada', CUENTA, '--enviar' if enviar else '--no-enviar'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--iniciar', action='store_true', help='Inicia el bot despues de verificar la cuenta')
    parser.add_argument('--enviar', action='store_true', help='Permite ordenes PAPER; requiere --iniciar')
    args = parser.parse_args(argv)
    if args.enviar and not args.iniciar:
        parser.error('--enviar requiere --iniciar')
    DETENER.write_text('Pendiente verificar ' + CUENTA + '\n', encoding='utf-8')
    # Las claves viven solo en este proceso y en sus clientes mientras se ejecuta.
    anteriores = {nombre: os.environ.get(nombre) for nombre in VARIABLES}
    sesion = ExitStack()
    try:
        print('Cuenta PAPER: ' + CUENTA)
        print('Pega sus claves a continuacion. No se mostraran al escribir.')
        with warnings.catch_warnings():
            # No admitir el fallback de getpass que podria mostrar las claves.
            warnings.simplefilter('error', getpass.GetPassWarning)
            key = getpass.getpass('API Key: ').strip()
            secret = getpass.getpass('Secret Key: ').strip()
        if not key or not secret:
            raise ValueError('Falta una de las dos claves de ' + CUENTA)
        os.environ['ALPACA_PAPER_API_KEY'] = key
        os.environ['ALPACA_PAPER_SECRET_KEY'] = secret
        os.environ['ALPACA_CUENTA_PAPER_ESPERADA'] = CUENTA
        sesion.enter_context(usar_credenciales(key, secret, CUENTA))
        del key, secret
        limpiar_cache()
        cuenta = crear_cliente().request('/v2/account')
        if cuenta.get('account_number') != CUENTA:
            raise ValueError('Las claves ingresadas no corresponden a ' + CUENTA)
        if cuenta.get('status') != 'ACTIVE' or any(cuenta.get(k) for k in
                ('trading_blocked', 'account_blocked', 'trade_suspended_by_user')):
            raise ValueError('La cuenta ' + CUENTA + ' no esta activa para operar')
        print('Conexion verificada: ' + CUENTA)
        print('Efectivo: USD ' + str(cuenta.get('cash', 'no informado')))
        print('Poder de compra de opciones: USD ' + str(cuenta.get('options_buying_power', 'no informado')))
        if not args.iniciar:
            print('Comprobacion sin ordenes. El bot sigue detenido y las claves no se conservan al salir.')
            return 0
        if int(cuenta.get('options_trading_level') or 0) < 2:
            raise ValueError('La cuenta ' + CUENTA + ' necesita nivel de opciones >= 2')
        DETENER.unlink(missing_ok=True)
        print('Iniciando PAPER en ' + CUENTA + (' con envio habilitado.' if args.enviar else ' en vista previa.'))
        iniciar_bot(args.enviar)
        return 0
    except KeyboardInterrupt:
        print('\nProceso detenido.')
        return 130
    except (EOFError, getpass.GetPassWarning):
        print('No se pudo leer las claves de forma oculta. Ejecuta este archivo desde tu consola.')
        return 1
    except Exception as exc:
        # No imprimir respuestas HTTP ni datos de una cuenta no seleccionada.
        if isinstance(exc, ValueError):
            print(str(exc))
        else:
            print('No se pudo completar la conexion u operacion en ' + CUENTA + ' (' + type(exc).__name__ + ').')
        return 1
    finally:
        sesion.close()
        DETENER.write_text('Bot detenido. Verificar ' + CUENTA + ' antes de reiniciar.\n', encoding='utf-8')
        limpiar_cache()
        for nombre, valor in anteriores.items():
            if valor is None:
                os.environ.pop(nombre, None)
            else:
                os.environ[nombre] = valor


if __name__ == '__main__':
    raise SystemExit(main())
