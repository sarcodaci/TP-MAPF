"""Bloqueo PAPER compartido por el arranque y la API, sin cargar credenciales."""
import os
import threading
from contextlib import contextmanager
from pathlib import Path


class InstanciaPaperActiva(RuntimeError):
    """Otro hilo o proceso conserva el bloqueo de esta instalación."""

    def __init__(self):
        super().__init__('Ya hay otra instancia PAPER en ejecución. La instancia activa continúa sin cambios.')


_guardia=threading.RLock()
_propietarios={}


def _reiniciar_despues_fork():
    """El hijo no hereda la propiedad lógica del bloqueo del padre."""
    global _guardia,_propietarios
    for propietario in _propietarios.values():
        # Cerrar la copia heredada no desbloquea explícitamente el descriptor
        # que el proceso padre sigue conservando.
        propietario['archivo'].close()
    _propietarios={}
    _guardia=threading.RLock()


if hasattr(os,'register_at_fork'):
    os.register_at_fork(after_in_child=_reiniciar_despues_fork)


def _adquirir(archivo):
    archivo.seek(0)
    if os.name=='nt':
        import msvcrt
        msvcrt.locking(archivo.fileno(),msvcrt.LK_NBLCK,1)
    else:
        import fcntl
        fcntl.flock(archivo,fcntl.LOCK_EX|fcntl.LOCK_NB)


def _liberar(archivo):
    archivo.seek(0)
    if os.name=='nt':
        import msvcrt
        msvcrt.locking(archivo.fileno(),msvcrt.LK_UNLCK,1)
    else:
        import fcntl
        fcntl.flock(archivo,fcntl.LOCK_UN)


@contextmanager
def bloquear_instancia(ruta):
    """Adquiere sin esperar; solo el mismo hilo/proceso puede anidar la ruta.

    Un intento duplicado no toca archivos de detención ni estado del bot. El
    descriptor permanece bloqueado hasta salir del último contexto propietario.
    El sistema operativo también lo libera cuando termina el proceso.
    """
    ruta=Path(ruta).resolve()
    clave=os.path.normcase(str(ruta))
    identidad=(os.getpid(),threading.current_thread())
    with _guardia:
        propietario=_propietarios.get(clave)
        if propietario is not None:
            if propietario['identidad']!=identidad:raise InstanciaPaperActiva()
            propietario['profundidad']+=1
        else:
            archivo=ruta.open('a+b')
            try:
                _adquirir(archivo)
            except OSError as exc:
                archivo.close()
                raise InstanciaPaperActiva() from exc
            propietario=dict(identidad=identidad,profundidad=1,archivo=archivo)
            _propietarios[clave]=propietario
    try:
        yield
    finally:
        with _guardia:
            propietario['profundidad']-=1
            if propietario['profundidad']==0:
                try:_liberar(propietario['archivo'])
                finally:
                    propietario['archivo'].close()
                    del _propietarios[clave]
