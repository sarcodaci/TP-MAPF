"""Verificacion local por simbolo exacto, incluyendo patas de ordenes MLeg."""
import re
TERMINALES={'filled','canceled','expired','rejected','replaced'}


def _simbolos_familia(orden,es_pata=False):
    patas=orden.get('legs') or []
    # Alpaca tambien etiqueta las patas como mleg, aunque sean hojas sin legs.
    # Una hoja con contrato OCC completo identifica un contrato, no otro padre.
    contrato_occ=isinstance(orden.get('symbol'),str) and re.fullmatch(r'[A-Z.]+[0-9]{6}[CP][0-9]{8}',orden['symbol'])
    if orden.get('order_class')=='mleg' and not patas and not es_pata and not contrato_occ:
        raise ValueError('Orden MLeg sin patas; no se pueden verificar los contratos ocupados')
    symbols=set()
    # Un padre MLeg puede informar el subyacente; ese dato no es una orden
    # de acciones ni identifica cada contrato de opciones del paquete.
    if orden.get('symbol') and not (orden.get('order_class')=='mleg' and patas):
        if not isinstance(orden['symbol'],str):raise ValueError('Simbolo de orden ilegible')
        symbols.add(orden['symbol'])
    for pata in patas:
        if not isinstance(pata,dict):raise ValueError('Pata de orden ilegible; no se puede verificar duplicados')
        symbols.update(_simbolos_familia(pata,True))
    if not patas and not symbols:raise ValueError('Pata u orden sin simbolo verificable')
    return symbols


def simbolos_abiertos(orden,inheredado=True):
    if not isinstance(orden,dict):raise ValueError('Orden ilegible; no se puede verificar duplicados')
    estado=orden.get('status')
    if estado is not None and not isinstance(estado,str):raise ValueError('Estado de orden ilegible')
    activo=estado not in TERMINALES if estado is not None else inheredado
    if activo:
        symbols=_simbolos_familia(orden)
        if not symbols:raise ValueError('Orden abierta sin simbolos ni patas verificables')
        return symbols
    # Un padre terminado puede contener salidas que siguen abiertas.
    symbols=set()
    for pata in orden.get('legs') or []:symbols.update(simbolos_abiertos(pata,False))
    return symbols


def consultar_ordenes_abiertas(api,simbolo=None):
    # No dependemos del filtro remoto de symbols para contratos OCC.
    ordenes=api.request('/v2/orders',{'status':'open','limit':500,'nested':'true'})
    if not isinstance(ordenes,list):raise ValueError('Listado de ordenes ilegible')
    if len(ordenes)>=500:raise ValueError('Demasiadas ordenes para verificar el listado completo')
    resultado=[]
    for orden in ordenes:
        symbols=simbolos_abiertos(orden)
        if symbols and (simbolo is None or simbolo in symbols):resultado.append(orden)
    return resultado


def ids_ordenes(ordenes):
    return ', '.join(str(o.get('id') or o.get('client_order_id') or 'sin id') for o in ordenes)
