"""Calidad de quotes y confirmaciones persistidas para salidas PAPER."""
from datetime import datetime, timezone
from decimal import Decimal
import json
from comprar_alpaca import edad, numero


def validar_quote(quote, ahora, cfg, cantidad=1, comprar=False, temporal=False, riesgo=False, parcial=False):
    """Exige precios y profundidad del lado ejecutable; spread salvo vencimiento."""
    if not 0 <= edad(quote['t'], ahora) <= numero(cfg.get('max_edad_quote_salida', 60)):
        raise ValueError('Salida: quote antigua o futura')
    bid, ask = numero(quote['bp']), numero(quote['ap'])
    if ask < bid:
        raise ValueError('Salida: quote cruzada')
    lado = numero(quote['as' if comprar else 'bs'])
    minimo = Decimal(1) if parcial and (riesgo or temporal) else (Decimal(str(cantidad)) if temporal or riesgo else max(Decimal(str(cantidad)), numero(cfg.get('liq_prof_exec', 2))))
    if lado < minimo:
        raise ValueError('Salida: profundidad insuficiente del lado ejecutable')
    if not temporal and not riesgo and (ask-bid)/((ask+bid)/2) > numero(cfg.get('liq_spread_exec', .25)):
        raise ValueError('Salida: spread excesivo')
    # Un mismo instante en distinto formato no cuenta como otra cotizacion.
    timestamp = datetime.fromisoformat(quote['t'].replace('Z', '+00:00')).astimezone(timezone.utc).isoformat()
    return bid, ask, timestamp


def _instante(quote_id):
    fechas = json.loads(quote_id) if quote_id.startswith('[') else [quote_id]
    return max(datetime.fromisoformat(t.replace('Z', '+00:00')) for t in fechas)


def confirmar_stop(registro, clave, generacion, quote_id, cfg, activo=True, emergencia=False):
    """Cuenta snapshots distintos de la misma posicion; reinicia al recuperar."""
    necesarias = cfg.get('confirmaciones_stop', 1)
    if isinstance(necesarias, bool) or not isinstance(necesarias, int) or necesarias < 1:
        raise ValueError('confirmaciones_stop debe ser un entero positivo')
    if emergencia and activo:
        return True, 1
    if necesarias == 1:
        return bool(activo), int(bool(activo))
    db = registro.db
    db.execute('''CREATE TABLE IF NOT EXISTS confirmaciones_salida (
        cuenta TEXT, clave TEXT, generacion TEXT, quote_id TEXT, cantidad INTEGER,
        PRIMARY KEY(cuenta,clave))''')
    with db:
        if not activo:
            db.execute('DELETE FROM confirmaciones_salida WHERE cuenta=? AND clave=?', (registro.account, clave))
            return False, 0
        anterior = db.execute('SELECT * FROM confirmaciones_salida WHERE cuenta=? AND clave=?',
                              (registro.account, clave)).fetchone()
        cantidad = 1
        if anterior and anterior['generacion'] == generacion:
            diferencia = (_instante(quote_id)-_instante(anterior['quote_id'])).total_seconds()
            if diferencia <= 0:
                cantidad = anterior['cantidad']
                quote_id = anterior['quote_id']
            elif diferencia <= numero(cfg.get('max_edad_quote_salida',60)):
                cantidad = min(necesarias, anterior['cantidad'] + 1)
        db.execute('INSERT OR REPLACE INTO confirmaciones_salida VALUES (?,?,?,?,?)',
                   (registro.account, clave, generacion, quote_id, cantidad))
    return cantidad >= necesarias, cantidad
