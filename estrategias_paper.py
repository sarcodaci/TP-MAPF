"""Clasificación de búsquedas; una cantidad de patas no identifica una tesis."""
from collections import Counter

ETIQUETAS = {
    'modelo_individual': 'Opción individual frente al modelo',
    'inconsistencia_vertical': 'Inconsistencia de precios: vertical call/put',
    'inconsistencia_butterfly': 'Inconsistencia de precios: butterfly call/put',
    'modelo_vertical': 'Spread de crédito frente al modelo',
    'modelo_butterfly': 'Butterfly frente al modelo',
}


def familia_paquete(paquete):
    if paquete.get('familia') in ETIQUETAS:
        return paquete['familia']
    modelo = paquete.get('modelo_precio') in ('bs', 'heston')
    vertical = len(paquete.get('symbols', [])) == 2 or paquete.get('clase_estrategia') in ('venta_cubierta','vertical')
    return ('modelo_' if modelo else 'inconsistencia_') + ('vertical' if vertical else 'butterfly')


def describir_paquete(paquete):
    familia = familia_paquete(paquete)
    patas = len(paquete.get('symbols', []))
    return dict(familia=familia, etiqueta_estrategia=ETIQUETAS[familia], numero_patas=patas)


def resumen_busquedas(senales, payoff, modelo, cfg, *, modo='paper', estrategia='mixta'):
    cuenta_payoff = Counter(familia_paquete(p) for p in payoff)
    cuenta_modelo = Counter(familia_paquete(p) for p in modelo)
    abre = modo == 'paper'
    mixto = estrategia in ('mixta','butterfly')
    enabled = {
        'modelo_individual': abre and estrategia in ('mixta','modelo_cubierto'),
        'inconsistencia_vertical': abre and mixto and bool(cfg.get('verticales_arbitraje')),
        'inconsistencia_butterfly': abre and mixto and bool(cfg.get('butterfly_habilitada')) and bool(cfg.get('butterfly_arbitraje')),
        'modelo_vertical': abre and bool(cfg.get('butterfly_modelo_bs')) and bool(cfg.get('ventas_cubiertas')),
        'modelo_butterfly': abre and bool(cfg.get('butterfly_modelo_bs')) and bool(cfg.get('butterfly_habilitada')),
    }
    compras = [s for s in senales if s.get('lado') == 'COMPRAR']
    out = {familia: dict(etiqueta=nombre, habilitada=bool(enabled[familia]),
                        candidatas=cuenta_payoff[familia]+cuenta_modelo[familia])
           for familia,nombre in ETIQUETAS.items()}
    out['modelo_individual'].update(candidatas=len(compras), planes_aprobados=sum(bool(s.get('riesgo_aprobado')) for s in compras))
    return out
