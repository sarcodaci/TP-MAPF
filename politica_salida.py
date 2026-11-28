"""Política LONG compartida por plan, ejecución y replay; sin I/O ni red.

Los precios son USD/acción y los objetivos netos USD/contrato. Los niveles de
stop son disparadores supervisados: no garantizan un precio ni pérdida máxima.
"""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import json


def decimal(valor, *, positivo=False):
    try:
        n = Decimal(str(valor))
    except Exception as exc:
        raise ValueError('Parámetro de política de salida inválido') from exc
    if not n.is_finite() or n < 0 or (positivo and n <= 0):
        raise ValueError('Parámetro de política de salida no finito o fuera de rango')
    return n


def tick_opcion(precio, ppind=None):
    """Penny Program solo con booleano verificado; desconocido usa tick conservador."""
    if ppind is True:
        return Decimal('.01') if decimal(precio, positivo=True) < 3 else Decimal('.05')
    return Decimal('.05') if decimal(precio, positivo=True) < 3 else Decimal('.10')


def limite_opcion(precio, *, comprar=False, ppind=None):
    precio = decimal(precio, positivo=True)
    tick = tick_opcion(precio, ppind)
    return (precio / tick).to_integral_value(rounding=ROUND_CEILING if comprar else ROUND_FLOOR) * tick


def leer_politica(valor):
    if valor is None or valor == '':
        return None
    p = json.loads(valor) if isinstance(valor, str) else dict(valor)
    if p.get('version') != 2:
        raise ValueError('Versión de política de salida no soportada')
    for k in ('stop_loss', 'objetivo_neto_usd', 'comision_por_lado', 'multiplicador'):
        decimal(p[k], positivo=k in ('stop_loss', 'multiplicador'))
    if p.get('ppind') is not None and type(p['ppind']) is not bool:
        raise ValueError('Indicador Penny Program de la política inválido')
    return p


def construir_politica_long(entrada, bid, ask, modelo, cfg, stop_plan=None):
    """Congela una política v2 económicamente coherente con el precio ejecutable.

    TP es la fracción de convergencia con pisos de beneficio neto. Los pisos
    activos antiguos solo se incluyen si tomar_ganancia_long está habilitado.
    En v2 el TP calculado siempre se ejecuta, también en monitor y replay.
    """
    entrada, bid, ask, modelo = [decimal(x, positivo=True) for x in (entrada, bid, ask, modelo)]
    if ask < bid or entrada < ask or modelo <= entrada:
        raise ValueError('Política LONG sin precios ejecutables o ventaja positiva')
    mult = decimal(cfg.get('mult_contrato', 100), positivo=True)
    fee = decimal(cfg.get('comision_opcion_contrato', '.65'))
    k = decimal(cfg.get('k_divergencia', 1), positivo=True)
    pct = decimal(cfg.get('stop_pct_long', '.50'), positivo=True)
    frac = decimal(cfg.get('tp_frac', '.60'), positivo=True)
    holgura = decimal(cfg.get('holgura_stop_ticks', 1), positivo=True)
    ppind = cfg.get('ppind') if cfg.get('usar_ticks_contrato') and type(cfg.get('ppind')) is bool else None
    if not pct < 1 or not frac <= 1:
        raise ValueError('Stop porcentual y fracción de convergencia deben estar en (0,1)')
    separacion = tick_opcion(entrada, ppind) * holgura
    distancia = min(max(k * (modelo - entrada), entrada - bid + separacion), pct * entrada)
    stop = entrada - distancia
    if stop_plan is not None:
        stop = max(stop, decimal(stop_plan, positivo=True))
    # El monitor vende al tick inferior del bid. Alinear el disparador hacia
    # arriba evita presupuestar una pérdida menor que esa salida redondeada.
    # El bid no tiene por qué caer en el tick conservador. Redondear siempre
    # hacia arriba puede consumir toda la holgura (bid 7.23, stop 7.13 -> 7.20).
    # Elegir un tick factible conservando el cap y la protección ya persistida.
    techo_stop = bid - separacion
    if techo_stop <= 0:
        raise ValueError('Stop sin holgura de un tick fuera del spread ejecutable')
    stop = min(limite_opcion(stop, comprar=True, ppind=ppind), limite_opcion(techo_stop, ppind=ppind))
    if entrada-stop > pct*entrada or (stop_plan is not None and stop<decimal(stop_plan,positivo=True)):
        raise ValueError('Stop sin tick factible entre el cap de pérdida y la holgura del spread')
    if bid - stop < separacion:
        raise ValueError('Stop sin holgura de un tick fuera del spread ejecutable')
    margen_modelo = decimal(cfg.get('margen_modelo_precio', 0))
    objetivo_neto = frac * (modelo - entrada - margen_modelo) * mult - 2 * fee
    if cfg.get('tomar_ganancia_long'):
        objetivo_neto = max(objetivo_neto, decimal(cfg.get('ganancia_min_long_usd', 2)),
            decimal(cfg.get('ganancia_min_long_pct', '.05')) * entrada * mult)
    if objetivo_neto <= 0:
        raise ValueError('Objetivo de convergencia no cubre los costos de ida y vuelta')
    tp = limite_opcion(entrada + (objetivo_neto + 2 * fee) / mult, comprar=True, ppind=ppind)
    # Un objetivo mayor que el valor teórico no es convergencia al modelo.
    if tp > modelo - margen_modelo:
        raise ValueError('Objetivo neto y ticks exceden el valor de convergencia del modelo')
    ganancia = (tp - entrada) * mult - 2 * fee
    perdida = (entrada - stop) * mult + 2 * fee
    pbe = perdida / (perdida + ganancia)
    politica = dict(version=2, stop_loss=str(stop), take_profit=str(tp),
        objetivo_neto_usd=str(ganancia), comision_por_lado=str(fee),
        multiplicador=str(mult), entrada_referencia=str(entrada),
        perdida_neta_usd=str(perdida), p_breakeven_neto=str(pbe),
        holgura_stop=str(separacion), tp_habilitado=True)
    if ppind is not None:politica['ppind']=ppind
    return politica


def evaluar_politica_long(entrada, bid, politica, *, temporal=False, cerrar_por_perdida=True):
    """Decisión y precio límite conservador; no supone ni confirma un fill."""
    p = leer_politica(politica)
    entrada, bid = decimal(entrada, positivo=True), decimal(bid, positivo=True)
    limite = limite_opcion(bid, ppind=p.get('ppind'))
    if limite <= 0:
        raise ValueError('Bid inferior al tick conservador; salida limitada no ejecutable')
    mult = decimal(p['multiplicador'], positivo=True)
    fee = decimal(p['comision_por_lado'])
    pnl = (limite - entrada) * mult - 2 * fee
    motivo = 'cierre_temporal' if temporal else ('stop_loss' if cerrar_por_perdida and bid <= decimal(p['stop_loss']) else '')
    if not motivo and p.get('tp_habilitado', True) and pnl >= decimal(p['objetivo_neto_usd']):
        motivo = 'beneficio_neto'
    return dict(motivo=motivo, limite=limite, pnl_neto_unidad=pnl,
        objetivo_neto_unidad=decimal(p['objetivo_neto_usd']))
