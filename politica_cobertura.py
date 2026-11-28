"""Selección explícita del hedge de acciones; no altera patas de paquetes."""
import re


def tipos_cobertura(cfg):
    valores=cfg.get('tipos_opcion_cobertura',('call','put'))
    if not isinstance(valores,(list,tuple,set,frozenset)) or any(v not in ('call','put') for v in valores):
        raise ValueError('tipos_opcion_cobertura debe contener call y/o put')
    return frozenset(valores)


def tipo_opcion(fila):
    encontrados=set()
    for k in ('tipo','option_type'):
        value=fila.get(k)
        if value is not None:
            if not isinstance(value,str) or value.lower() not in ('call','put'):
                raise ValueError('Tipo de opcion no verificable para cobertura')
            encontrados.add(value.lower())
    for k in ('contrato','symbol'):
        symbol=fila.get(k)
        occ=re.fullmatch(r'[A-Z.]+\d{6}([CP])\d{8}',symbol or '') if isinstance(symbol,str) else None
        if occ:encontrados.add('call' if occ[1]=='C' else 'put')
    if len(encontrados)>1:raise ValueError('Tipo de opcion inconsistente con contrato OCC')
    return next(iter(encontrados),None)


def requiere_cobertura(fila,cfg):
    tipos=tipos_cobertura(cfg)
    if not tipos:return False
    tipo=tipo_opcion(fila)
    if tipo is None:
        # Compatibilidad para instrumentos sintéticos de pruebas antiguas que
        # cubrían ambos tipos. Con una selección específica jamás adivinar delta.
        if tipos==frozenset(('call','put')):return True
        raise ValueError('Tipo de opcion ausente; no se puede aplicar cobertura selectiva')
    return tipo in tipos
