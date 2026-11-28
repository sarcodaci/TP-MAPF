"""Pausa por contrato tras fills de cierres propios; no consulta al broker."""
import json
import math
from datetime import datetime
from decimal import Decimal


def validar_reentrada(registro, simbolos, cfg, ahora):
    pausa=float(cfg.get('pausa_reentrada_segundos',0))
    if not math.isfinite(pausa) or pausa<0:
        raise ValueError('Pausa de reentrada invalida')
    if pausa==0:
        return
    simbolos=set(simbolos)
    cierres=[]
    for row in registro.filas():
        orden=json.loads(row['payload'])
        if orden.get('position_intent') in ('sell_to_close','buy_to_close') and orden.get('symbol') in simbolos:
            cierres.append((row['client_id'],json.loads(row['respuesta']),{orden['symbol']}))
    tablas={row[0] for row in registro.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if {'bf_ordenes','bf_paquetes'}<=tablas:
        for row in registro.db.execute('''SELECT o.cid,o.respuesta,p.datos FROM bf_ordenes o
                JOIN bf_paquetes p ON p.cuenta=o.cuenta AND p.id=o.paquete
                WHERE o.cuenta=? AND o.clase='cierre' ''',(registro.account,)):
            compartidos=simbolos & set(json.loads(row['datos'])['symbols'])
            if compartidos:
                cierres.append((row['cid'],json.loads(row['respuesta']),compartidos))
    bloqueados=set()
    demora=0.
    for cid,respuesta,compartidos in cierres:
        cantidad=Decimal(str(respuesta.get('filled_qty') or 0))
        if not cantidad.is_finite() or cantidad<0:
            raise ValueError('Cantidad ejecutada de cierre invalida')
        if cantidad==0:
            continue
        fecha=None
        try:
            fecha=datetime.fromisoformat(str(respuesta.get('filled_at') or '').replace('Z','+00:00'))
            if fecha.tzinfo is None or fecha>ahora:
                fecha=None
        except ValueError:
            pass
        if fecha is None:
            # Si el broker no fecha el fill, recordar la primera observacion de
            # esa cantidad. Leerlo de nuevo o reiniciar no reinicia la pausa.
            qty=format(cantidad.normalize(),'f')
            with registro.db:
                registro.db.execute('''CREATE TABLE IF NOT EXISTS reentradas_cierres (
                    cuenta TEXT,cid TEXT,cantidad TEXT,observado TEXT,
                    PRIMARY KEY(cuenta,cid,cantidad))''')
                registro.db.execute('INSERT OR IGNORE INTO reentradas_cierres VALUES (?,?,?,?)',
                                    (registro.account,cid,qty,ahora.isoformat()))
            observado=registro.db.execute('''SELECT observado FROM reentradas_cierres
                WHERE cuenta=? AND cid=? AND cantidad=?''',(registro.account,cid,qty)).fetchone()[0]
            fecha=datetime.fromisoformat(observado)
        restante=pausa-max(0.,(ahora-fecha).total_seconds())
        if restante>0:
            demora=max(demora,restante)
            bloqueados.update(compartidos)
    if bloqueados:
        raise ValueError(f"Pausa de reentrada: esperar {math.ceil(demora)}s tras cierre ejecutado de "+', '.join(sorted(bloqueados)))
