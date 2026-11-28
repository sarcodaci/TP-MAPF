"""Vigilancia cooperativa en el mismo hilo del journal, incluso durante el análisis."""
import time


class ErrorSupervision(RuntimeError):
    """No se deben abrir operaciones después de fallar una revisión de posiciones."""


class RevisorPeriodico:
    def __init__(self, revisar, intervalo=5, reloj=None):
        self.revisar = revisar
        self.intervalo = max(1., float(intervalo))
        self.reloj = reloj or time.monotonic
        self.ultimo = self.reloj()
        self.en_revision = False
        self.revisiones = 0

    def __call__(self):
        if self.en_revision or self.reloj() - self.ultimo < self.intervalo:
            return
        self.en_revision = True
        try:
            self.revisar()
            self.revisiones += 1
            self.ultimo = self.reloj()
        except Exception as exc:
            raise ErrorSupervision('Falló el seguimiento de posiciones durante el análisis; entradas bloqueadas') from exc
        finally:
            self.en_revision = False
