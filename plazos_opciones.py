"""Plazos intradiarios de opciones US; la fecha limite es inclusiva."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo('America/New_York')


def cierre_vencimiento(venc, cfg=None, ahora=None):
    cfg = cfg or {}
    ahora = ahora or datetime.now(timezone.utc)
    fecha = datetime.fromisoformat(str(venc)[:10]).date()
    cierre = datetime.combine(fecha, time(16), NY)
    observado = cfg.get('cierre_sesion')
    if observado:
        observado = datetime.fromisoformat(str(observado).replace('Z', '+00:00'))
        if observado.astimezone(NY).date() == fecha:
            cierre = observado
    return cierre.astimezone(timezone.utc)


def permite_entrada(venc, cfg, ahora=None):
    ahora = ahora or datetime.now(timezone.utc)
    hoy = ahora.astimezone(NY).date().isoformat()
    if str(venc)[:10] < hoy:
        return False
    limite = cfg.get('vencimiento_maximo')
    if limite and str(venc)[:10] > str(limite)[:10]:
        return False
    if cfg.get('todos_vencimientos'):
        return cierre_vencimiento(venc, cfg, ahora) - ahora > timedelta(
            minutes=cfg.get('minutos_antes_cierre', 60))
    return (datetime.fromisoformat(str(venc)[:10]).date() - ahora.astimezone(NY).date()).days > cfg.get('dias_min_venc', 3)


def debe_cerrar(venc, cfg, ahora=None):
    ahora = ahora or datetime.now(timezone.utc)
    if cfg.get('todos_vencimientos'):
        return cierre_vencimiento(venc, cfg, ahora) - ahora <= timedelta(
            minutes=cfg.get('minutos_antes_cierre', 60))
    return (datetime.fromisoformat(str(venc)[:10]).date() - ahora.astimezone(NY).date()).days <= cfg.get('dias_min_venc', 3)
