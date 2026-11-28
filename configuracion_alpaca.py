"""Lectura compartida de cuenta y claves; no inicia conexiones al importarse."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import sys

import claves_alpaca
from instancia_paper import bloquear_instancia, InstanciaPaperActiva
from perfiles_paper import PERFILES

RAIZ = Path(__file__).resolve().parent
DETENER = RAIZ / '08_Paper_trading' / 'DETENER_PAPER'
PAUSAR_ENTRADAS = RAIZ / '08_Paper_trading' / 'PAUSAR_ENTRADAS'
PARES = (('ALPACA_PAPER_API_KEY', 'ALPACA_PAPER_SECRET_KEY'),
         ('APCA_API_KEY_ID', 'APCA_API_SECRET_KEY'),
         ('ALPACA_API_KEY', 'ALPACA_SECRET_KEY'))
_sesion = None


def _texto(valor):
    return str(valor or '').strip()


def cuenta_paper():
    if _sesion is not None:
        return _sesion[2]
    return _texto(claves_alpaca.CUENTA_PAPER) or _texto(os.getenv('ALPACA_CUENTA_PAPER_ESPERADA'))


def _claves_archivo():
    key, secret = _texto(claves_alpaca.API_KEY), _texto(claves_alpaca.SECRET_KEY)
    if not key and not secret:
        return None
    if not key or not secret:
        raise ValueError('Completar juntos API_KEY y SECRET_KEY en claves_alpaca.py. No se usaran claves anteriores.')
    if not _texto(claves_alpaca.CUENTA_PAPER):
        raise ValueError('Completar CUENTA_PAPER en claves_alpaca.py.')
    return key, secret


def _elegir_par(fuentes):
    """Nunca combinar una key de una fuente con el secreto de otra."""
    for nombre, valores in fuentes:
        for key, secret in PARES:
            k, v = _texto(valores.get(key)), _texto(valores.get(secret))
            if k or v:
                if not k or not v:
                    raise RuntimeError(f'Par incompleto en {nombre}: cargar juntos {key} y {secret}. No se usaran claves anteriores.')
                return {'APCA-API-KEY-ID': k, 'APCA-API-SECRET-KEY': v}, nombre, key
    raise RuntimeError('Completar API_KEY y SECRET_KEY en claves_alpaca.py.')


def resolver_credenciales():
    if _sesion is not None:
        key, secret, _ = _sesion
        return {'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret}, 'sesion explicita', 'API_KEY'
    par = _claves_archivo()
    if par is not None:
        key, secret = par
        return {'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret}, 'claves_alpaca.py', 'API_KEY'
    # Compatibilidad para comandos anteriores cuando el archivo aun esta vacio.
    fuentes = [('entorno de esta ventana', dict(os.environ))]
    archivo = RAIZ / 'credenciales_alpaca.txt'
    if archivo.is_file():
        with archivo.open(encoding='utf-8-sig') as f:
            valores = dict(linea.strip().split('=', 1) for linea in f
                           if '=' in linea and not linea.lstrip().startswith('#'))
        fuentes.append(('credenciales_alpaca.txt', valores))
    if sys.platform == 'win32':
        import winreg
        valores = {}
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as reg:
                for par in PARES:
                    for nombre in par:
                        try:
                            valores[nombre] = winreg.QueryValueEx(reg, nombre)[0]
                        except OSError:
                            pass
        except OSError:
            pass
        fuentes.append(('variables guardadas de Windows', valores))
    return _elegir_par(fuentes)


def _limpiar_cache():
    datos = sys.modules.get('descargar_datos')
    if datos is not None:
        datos._HEADERS = None


@contextmanager
def usar_credenciales(key, secret, cuenta):
    """Seleccion explicita de un conector, limitada a su ejecucion."""
    global _sesion
    seleccion = tuple(_texto(v) for v in (key, secret, cuenta))
    if not all(seleccion):
        raise ValueError('Falta la cuenta o una de las dos claves PAPER.')
    anterior = _sesion
    _sesion = seleccion
    _limpiar_cache()
    try:
        yield
    finally:
        _sesion = anterior
        _limpiar_cache()


def crear_cliente():
    from alpaca_parte2 import cargar_api
    return cargar_api().ClientePaper(False)


def iniciar_bot(enviar, continuo=True, modelo='bs', perfil='controlado',
                presupuesto=None, max_trades=None, contratos=None):
    from ibt_mapf_parte2 import cli
    modo = 'monitoreo' if PAUSAR_ENTRADAS.exists() else 'paper'
    args = ['--modo', modo, '--modelo', modelo, '--feed', 'indicative',
            '--perfil', perfil, '--intervalo', '10',
            '--cuenta-esperada', cuenta_paper(), '--enviar' if enviar else '--no-enviar']
    for opcion,valor in (('--presupuesto',presupuesto),('--max-trades',max_trades),('--contratos',contratos)):
        if valor is not None:
            args += [opcion,str(valor)]
    args += ['--continuo'] if continuo else ['--ciclos', '1']
    return cli(args)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Cuenta y claves de claves_alpaca.py; por defecto inicia el bot PAPER con envio.')
    modo = parser.add_mutually_exclusive_group()
    modo.add_argument('--comprobar', action='store_true', help='Solo comprobar la conexion, sin ordenes')
    modo.add_argument('--vista-previa', action='store_true', help='Un ciclo sin enviar ni cancelar ordenes')
    parser.add_argument('--modelo', choices=('bs', 'heston'), default='bs',
                        help='Modelo para nuevas referencias; conserva el modelo de lotes anteriores')
    parser.add_argument('--perfil', choices=list(PERFILES), default='controlado',
                        help='controlado por defecto; riesgo amplia filtros, presupuesto y limites PAPER')
    parser.add_argument('--presupuesto', type=float, help='Presupuesto USD; por defecto el del perfil')
    parser.add_argument('--max-trades', type=int, help='Cupo diario; por defecto el del perfil')
    parser.add_argument('--contratos', type=int, help='Cantidad por propuesta; por defecto la del perfil')
    args = parser.parse_args(argv)
    try:
        if _claves_archivo() is None:
            raise ValueError('Completar API_KEY y SECRET_KEY en claves_alpaca.py y guardar el archivo.')
        _limpiar_cache()
        cuenta = crear_cliente().request('/v2/account')
        esperada = cuenta_paper()
        if esperada not in (cuenta.get('id'), cuenta.get('account_number')):
            raise ValueError('Las claves no corresponden a CUENTA_PAPER de claves_alpaca.py. No se iniciaron operaciones.')
        if cuenta.get('status') != 'ACTIVE' or any(cuenta.get(k) for k in
                ('trading_blocked', 'account_blocked', 'trade_suspended_by_user')):
            raise ValueError('La cuenta PAPER seleccionada esta inactiva o bloqueada.')
        print('Cuenta PAPER verificada: ' + esperada, flush=True)
        if args.comprobar:
            print('Conexion comprobada. No se enviaron ordenes.', flush=True)
            return 0
        if int(cuenta.get('options_trading_level') or 0) < 2:
            raise ValueError('La cuenta PAPER necesita nivel de opciones >= 2.')
        # Tomar el mismo lock del ejecutor antes de modificar DETENER_PAPER.
        # Un segundo arranque nunca puede detener ni liberar al proceso dueño.
        with bloquear_instancia(DETENER.with_name('.paper.lock')):
            enviar = not args.vista_previa
            try:
                if enviar:
                    DETENER.unlink(missing_ok=True)
                pausa = ' Solo monitoreo y salidas; aperturas pausadas.' if PAUSAR_ENTRADAS.exists() else ''
                print('Iniciando bot PAPER ' + ('continuo con envio.' if enviar else 'en vista previa de un ciclo.') + pausa, flush=True)
                iniciar_bot(enviar, continuo=enviar, modelo=args.modelo, perfil=args.perfil,
                            presupuesto=args.presupuesto,max_trades=args.max_trades,contratos=args.contratos)
            finally:
                if enviar:
                    DETENER.write_text('Bot detenido. Reiniciar desde alpaca_heston.py o claves_alpaca.py.\n', encoding='utf-8')
        return 0
    except InstanciaPaperActiva:
        print('Ya hay un bot PAPER ejecutandose. Se conserva la instancia activa. No iniciar otra ventana.', flush=True)
        return 1
    except KeyboardInterrupt:
        print('\nBot detenido.', flush=True)
        return 130
    except Exception as exc:
        # No imprimir respuestas HTTP que puedan contener datos sensibles.
        if isinstance(exc, ValueError):
            print(str(exc), flush=True)
        else:
            print('No se pudo completar la operacion PAPER (' + type(exc).__name__ + ').', flush=True)
        return 1
    finally:
        _limpiar_cache()
