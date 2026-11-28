"""Compra de calls/puts del CSV. Preview por defecto; envio solo con --enviar.

Cliente REST y validacion de compras. La entrada delega al bot con gestion de riesgo.
"""
import argparse
import csv
import hashlib
import json
import sys
import time
import ssl
from datetime import datetime, timezone, date
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING, InvalidOperation
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode, quote
from urllib.error import HTTPError, URLError

BASE = Path(__file__).resolve().parent.parent

def numero(valor):
    try:
        n = Decimal(str(valor))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError('Dato numerico ausente o invalido') from None
    if not n.is_finite() or n <= 0:
        raise ValueError('Precio/cantidad no positivo o no finito')
    return n

def edad(timestamp, ahora):
    dt = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        raise ValueError('Timestamp sin zona horaria')
    return (ahora - dt).total_seconds()

class Alpaca:
    def __init__(self, modo):
        if modo != 'paper':
            raise ValueError('Esta integracion admite exclusivamente paper trading')
        self.base = 'https://paper-api.alpaca.markets'
        # Tambien funciona al lanzar directamente un script de esta subcarpeta.
        raiz = str(BASE.parent)
        if raiz not in sys.path:
            sys.path.insert(0, raiz)
        from configuracion_alpaca import resolver_credenciales
        headers, _, _ = resolver_credenciales()
        self.headers = dict(headers, **{'Content-Type': 'application/json'})

    def request(self, path, params=None, payload=None, data=False, method=None):
        if self.base != 'https://paper-api.alpaca.markets' or not path.startswith('/') or path.startswith('//'):
            raise ValueError('Endpoint no permitido')
        base = 'https://data.alpaca.markets' if data else self.base
        url = base + path + ('?' + urlencode(params) if params else '')
        req = Request(url, headers=self.headers, data=json.dumps(payload).encode() if payload else None, method=method)
        for intento in range(3):
            try:
                with urlopen(req, timeout=20) as response:
                    body = response.read()
                    return json.loads(body) if body else {}
            except (URLError, TimeoutError, ConnectionError, ssl.SSLError) as exc:
                transitorio = not isinstance(exc, HTTPError) or exc.code in (429,500,502,503,504)
                if req.get_method() != 'GET' or not transitorio or intento == 2:
                    raise
                print(f'Consulta temporalmente interrumpida; reintento {intento+1}/2.', flush=True)
                time.sleep(2 ** intento)

def preparar(fila, contrato, cotizacion, ahora, cantidad=1, feed='opra', config=None):
    config = config or {}
    if feed not in ('opra', 'indicative'):
        raise ValueError('Feed desconocido')
    if not isinstance(cantidad, int) or isinstance(cantidad, bool) or cantidad < 1:
        raise ValueError('Cantidad debe ser un entero positivo')
    edad_modelo = 1800 if feed == 'indicative' else 900
    edad_modelo = min(edad_modelo, config.get('max_edad_modelo_segundos', edad_modelo))
    edad_quote = 1200 if feed == 'indicative' else 60
    edad_quote = min(edad_quote, config.get('max_edad_quote_entrada',edad_quote))
    if fila['lado'] != 'COMPRAR':
        raise ValueError('Solo se ejecutan senales COMPRAR')
    if str(fila.get('viol_estatica', '')).lower() != 'false':
        raise ValueError('Violacion estatica o diagnostico ausente')
    if not 0 <= edad(fila.get('quote_timestamp', ''), ahora) <= edad_modelo:
        raise ValueError('Quote del modelo antigua; actualizar datos y recalibrar')
    if fila.get('modelo_cotizacion_mas_antigua') and not 0 <= edad(fila['modelo_cotizacion_mas_antigua'], ahora) <= edad_modelo:
        raise ValueError('Superficie del modelo desactualizada')
    if fila.get('modelo_fecha') != ahora.date().isoformat():
        raise ValueError('Fecha base del modelo desactualizada')
    if contrato.get('symbol') != fila['contrato'] or not contrato.get('tradable') or contrato.get('status') != 'active':
        raise ValueError('Contrato no operable')
    if contrato.get('type') != fila['tipo'] or numero(contrato['strike_price']) != numero(fila['strike']):
        raise ValueError('Contrato no coincide con tipo/strike del modelo')
    from plazos_opciones import permite_entrada
    if contrato.get('expiration_date') != fila['venc'] or not permite_entrada(fila['venc'], config, ahora):
        raise ValueError('Vencimiento incorrecto, vencido o vence hoy')
    if numero(contrato['size']) != 100:
        raise ValueError('Solo contratos estandar de multiplicador 100')
    if not 0 <= edad(cotizacion['t'], ahora) <= edad_quote:
        raise ValueError('Cotizacion actual demasiado antigua para el feed elegido')
    bid, ask = numero(cotizacion['bp']), numero(cotizacion['ap'])
    if bid > ask or (ask - bid) / ((ask + bid) / 2) > Decimal(str(config.get('liq_spread_exec', '.20'))):
        raise ValueError(f"Spread cruzado o superior a {float(config.get('liq_spread_exec',.20)):.0%}")
    if numero(cotizacion['as']) < cantidad:
        raise ValueError('Cantidad superior al ask size')
    teorico = numero(fila['arbol'])
    margen_modelo = Decimal(str(fila.get('margen_modelo_precio', 0)))
    if not margen_modelo.is_finite() or margen_modelo < 0:
        raise ValueError('Falta margen de incertidumbre de modelo válido')
    if margen_modelo and teorico - ask <= margen_modelo + ask * Decimal(str(config.get('umbral_senal', '.02'))):
        raise ValueError('Ventaja de compra insuficiente frente a incertidumbre del modelo')
    if config.get('exigir_margen_numerico'):
        margen = Decimal(str(fila.get('margen_numerico', 'NaN')))
        if not margen.is_finite() or margen < 0:
            raise ValueError('Falta margen numerico verificado')
        if teorico - ask <= margen + margen_modelo + ask * Decimal(str(config.get('umbral_senal', '.02'))):
            raise ValueError('Edge insuficiente frente al margen numerico y costos de ejecucion')
    if teorico / ask - 1 < Decimal(str(config.get('umbral_senal', '.02'))):
        raise ValueError(f"Ya no hay edge de compra de al menos {float(config.get('umbral_senal',.02)):.1%}")
    # El contrato recotizado confirma ppind; sin ese booleano no asumir pennies.
    from politica_salida import tick_opcion
    tick = tick_opcion(ask, contrato.get('ppind') if config.get('usar_ticks_contrato') else None)
    limite = (ask / tick).to_integral_value(rounding=ROUND_CEILING if config.get('limite_ejecutable') else ROUND_FLOOR) * tick
    numero(limite)
    if margen_modelo and teorico - limite <= margen_modelo + limite * Decimal(str(config.get('umbral_senal', '.02'))):
        raise ValueError('Límite de compra sin ventaja frente a incertidumbre del modelo')
    if config.get('limite_ejecutable'):
        umbral=Decimal(str(config.get('umbral_senal','.02')))
        margen=Decimal(str(fila.get('margen_numerico',0))) if config.get('exigir_margen_numerico') else Decimal(0)
        if teorico/limite-1<umbral or teorico-limite<=margen+margen_modelo+umbral*limite:
            raise ValueError('El limite ejecutable consume la ventaja minima del modelo')
    minimo_neto=config.get('ganancia_min_entrada_usd')
    if minimo_neto is not None:
        comision=Decimal(str(config.get('comision_opcion_contrato',.65)))
        minimo=Decimal(str(minimo_neto))
        if not comision.is_finite() or comision<0 or not minimo.is_finite() or minimo<0:
            raise ValueError('Costos/ventaja minima de entrada invalidos')
        if (teorico-limite-margen_modelo)*100-2*comision < minimo:
            raise ValueError('El limite de compra no conserva ventaja neta despues de costos estimados')
    modelo = fila.get('modelo_precio')
    if modelo is not None and modelo not in ('bs', 'ibt', 'heston'):
        raise ValueError('Modelo de entrada desconocido')
    identidad = ahora.date().isoformat() + fila['contrato'] + '-buy'
    prefijo = 'fer-'
    if modelo:
        identidad += '-' + modelo
        prefijo += modelo + '-'
    client_id = prefijo + hashlib.sha256(identidad.encode()).hexdigest()[:36]
    return {'symbol': fila['contrato'], 'qty': str(cantidad), 'side': 'buy', 'type': 'limit',
            'limit_price': str(limite), 'time_in_force': 'day', 'position_intent': 'buy_to_open',
            'client_order_id': client_id}, limite * 100 * cantidad

