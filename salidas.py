"""Resumenes visibles; los archivos tecnicos permanecen en cada corrida."""
from pathlib import Path

RAIZ = Path(__file__).resolve().parent


def guardar_resumen(carpeta, lineas, tipo):
    carpeta = Path(carpeta).resolve()
    carpeta.mkdir(parents=True, exist_ok=True)
    texto = '\n'.join(lineas) + '\n'
    (carpeta / 'RESUMEN.txt').write_text(texto, encoding='utf-8')
    visibles = RAIZ / 'Resultados'
    visibles.mkdir(exist_ok=True)
    (visibles / f'{tipo}.txt').write_text(
        texto + f'\nCarpeta de esta corrida: {carpeta}\n', encoding='utf-8')


def _detalle_venta_individual(decision):
    detalle = '    Venta individual: ' + str(decision.get('estado', 'sin estado'))
    if decision.get('motivo'):
        detalle += ' | ' + str(decision['motivo'])
    respuesta = decision.get('respuesta') or {}
    if respuesta.get('status'):
        detalle += ' | broker ' + str(respuesta['status'])
    orden = decision.get('orden') or {}
    if orden.get('qty') is not None:
        detalle += ' | cantidad ' + str(orden['qty'])
    if orden.get('limit_price') is not None:
        detalle += ' | limite ' + str(orden['limit_price'])
    if decision.get('garantia_reservada_usd') is not None:
        detalle += ' | garantia USD ' + str(decision['garantia_reservada_usd'])
    return detalle


def resumen_paper(carpeta, estado, senales):
    from collections import Counter
    lados = Counter(f.get('lado') for f in senales)
    decisiones = Counter(f.get('estado') for f in estado.get('decisiones', []))
    lineas = ['PAPER - ' + ('ENVIO HABILITADO' if estado['enviar'] else 'VISTA PREVIA'),
              f"Fecha: {estado['fecha']}",
              f"Senales: comprar {lados['COMPRAR']} | vender {lados['VENDER']} | mantener {lados['MANTENER']}",
              'Decisiones del ejecutor: ' + (str(dict(decisiones)) if decisiones else 'sin nuevas compras.'),
              ('VENDER: spreads y ventas individuales con efectivo/acciones disponibles; sin ventas descubiertas.'
               if 'ventas_garantizadas' in estado else
               'VENDER: busca un spread con opcion protectora; exige nivel 3 y garantia disponible.'),
              f"Paquetes del modelo detectados: {estado.get('paquetes_detectados', 0)}. Coberturas/cierres: 09_Monitoreo_y_stop_loss/."]
    if estado.get('modelo_precio'):
        lineas.insert(2, 'Modelo de nuevas referencias: ' + str(estado['modelo_precio']).upper())
    if estado.get('aperturas_habilitadas') is False:
        lineas.insert(2,'APERTURAS PAUSADAS: '+estado.get('motivo_pausa_aperturas','se conserva la supervision de salidas'))
    ejecucion=estado.get('ejecucion_paquetes')
    if ejecucion is not None:
        lineas.append(f"Ejecucion de paquetes: {ejecucion['aperturas_aceptadas_hoy']} aperturas aceptadas hoy | "
                      f"{ejecucion['aperturas_con_fills_hoy']} con fills | "
                      f"{ejecucion['pendientes_sin_fills']} pendientes sin fills | "
                      f"{ejecucion['parciales_activas']} parciales activas.")
        lineas.append('  Orden aceptada no significa operacion ejecutada; los fills los confirma el broker.')
    if estado.get('busquedas'):
        lineas.append('BUSQUEDAS EN ESTA MISMA CORRIDA (candidata no significa fill):')
        for info in estado['busquedas'].values():
            detalle = f"  {info['etiqueta']}: "
            detalle += f"{info['candidatas']} candidatas" if info['habilitada'] else 'desactivada para este modo/configuracion'
            if 'planes_aprobados' in info:detalle+=f" | {info['planes_aprobados']} planes aprobados"
            lineas.append(detalle)
        lineas.append('  2 patas = vertical; 3 patas = butterfly 1:2:1 (4 contratos por unidad). La estructura no acredita ventaja.')
    if estado.get('busqueda_butterfly_arbitraje'):
        lineas.append(f"Inconsistencias de precios en paquetes: {estado.get('butterflies_arbitraje_detectadas', 0)} candidatas (verticales y butterflies habilitadas).")
    import json
    auditoria=Path(carpeta)/'detalle'/'auditoria_descarga.json'
    if auditoria.exists():
        datos=json.loads(auditoria.read_text(encoding='utf-8'))
        lineas.append(f"Datos: {datos['contratos_recibidos']} recibidos -> {datos['contratos_frescos']} frescos -> {datos['contratos_validos']} validos | "
                      f"volumen observado {datos['volumen_observado']}, desconocido {datos['volumen_desconocido']}")
        for ticker,d in datos['por_ticker'].items():
            lineas.append(f"  {ticker}: {d['recibidos']} recibidos, {d['validos']} validos; vencimientos: "+', '.join(d['vencimientos']))
    busqueda=estado.get('busqueda_paquetes',{})
    if busqueda:
        etiqueta_modelo = 'Heston' if estado.get('modelo_precio') == 'heston' else 'B&S'
        lineas.append('Busqueda ' + etiqueta_modelo + ': ' + ', '.join(f'{n} {k}' for k,n in busqueda.get('analizadas',{}).items()))
        lineas.append('Paquetes descartados: ' + ('; '.join(f'{n} {k}' for k,n in busqueda.get('descartes',{}).items()) or 'ninguno'))
    for ticker in sorted({f.get('ticker', '?') for f in senales}):
        filas = [f for f in senales if f.get('ticker', '?') == ticker]
        conteos = Counter(f.get('lado') for f in filas)
        lineas.append(f"{ticker}: {len(filas)} contratos | comprar {conteos['COMPRAR']} | "
                      f"vender {conteos['VENDER']} | mantener {conteos['MANTENER']}")
        perfil=busqueda.get('por_ticker',{}).get(ticker)
        if perfil:
            lineas.append('  Paquetes: '+', '.join(f'{n} {k}' for k,n in perfil['analizadas'].items())+
                          f" | candidatos {perfil['candidatos']}")
            if perfil['descartes']:
                lineas.append('  Descartes de paquetes: '+'; '.join(f'{n} {m}' for m,n in Counter(perfil['descartes']).most_common(3)))
        motivos = Counter(f.get('motivo_senal') or 'sin diagnostico de senal'
                          for f in filas if f.get('lado') == 'MANTENER')
        if motivos:
            lineas.append('  Sin entrada (motivo principal por contrato): ' +
                          '; '.join(f'{n} {motivo}' for motivo, n in motivos.most_common(5)))
        evaluables = [f for f in filas if f.get('evaluable_entrada') and f.get('edge_compra') is not None]
        if evaluables:
            mejor = max(evaluables, key=lambda f: f['edge_compra'])
            lineas.append(f"  Mejor margen de compra evaluable: {mejor['contrato']} "
                          f"{mejor['edge_compra']:+.2%} (modelo {mejor['arbol']:.4f}, ask {mejor['ask']:.4f})")
            if mejor.get('ventaja_compra_ejecutable_usd') is not None:
                lineas.append(f"    Margen anterior BRUTO. Al limite {mejor['limite_compra_estimado']:.2f}, "
                    f"menos comision e incertidumbre: USD {mejor['ventaja_compra_ejecutable_usd']:+.2f}/contrato; "
                    f"minimo exigido USD {mejor.get('minimo_ventaja_compra_usd')}. No es ganancia esperada estimada.")
        for fila in filas:
            if fila.get('lado') not in ('COMPRAR', 'VENDER'):
                continue
            edge = fila.get('edge')
            margen = f' | margen {edge:+.2%}' if edge is not None else ''
            lineas.append(f"  OPORTUNIDAD {fila['lado']} {fila['contrato']}{margen}")
            if fila['lado'] == 'VENDER':
                diagnostico=busqueda.get('ventas',{}).get(fila['contrato'])
                if 'ventas_garantizadas' in estado:
                    ventas = estado['ventas_garantizadas']
                    del_contrato = [d for d in ventas if
                        (d.get('contrato') or (d.get('orden') or {}).get('symbol')) == fila['contrato']]
                    generales = [d for d in ventas if
                        not (d.get('contrato') or (d.get('orden') or {}).get('symbol'))]
                    decisiones_venta = del_contrato or generales
                    if decisiones_venta:
                        lineas.extend(_detalle_venta_individual(d) for d in decisiones_venta)
                    else:
                        lineas.append('    Venta individual: sin evaluacion registrada para este contrato.')
                    if diagnostico:
                        lineas.append('    Spread: ' + str(diagnostico))
                else:
                    lineas.append('    '+(diagnostico or 'Venta mediante spread cubierto: ver resultados de paquetes; no se envia la pata short sola.'))
            elif fila.get('riesgo_aprobado') is False:
                lineas.append('    PLAN DESCARTADO: ' + str(fila.get('motivo_plan') or 'no aprobado'))
            elif fila.get('riesgo_aprobado'):
                lineas.append(f"    Plan aprobado: hasta {fila.get('cantidad_plan', '?')} contratos; sujeto a validacion del ejecutor.")
    todas_decisiones=estado.get('entradas_revisadas', []) + estado.get('paquetes_revisados', []) + estado.get('decisiones', []) + estado.get('butterflies', [])
    omitidas=Counter((d.get('etiqueta_estrategia') or d.get('estrategia') or 'individual', d.get('motivo') or 'sin detalle')
                     for d in todas_decisiones if d.get('estado')=='omitida')
    if omitidas:
        lineas.append('Resumen de descartes del ejecutor (detalle completo en resultado.json):')
        for (familia,motivo),n in omitidas.most_common(10):
            lineas.append(f'  {n} {familia}: {motivo}')
    # Mostrar todas las decisiones operativas, sin cientos de repeticiones de descartes.
    for decision in todas_decisiones:
        if decision.get('estado')=='omitida':continue
        etiqueta = decision.get('contrato') or decision.get('paquete') or 'modelo'
        detalle = f"  EJECUTOR {etiqueta}: {decision.get('estado', 'sin estado')}"
        if decision.get('motivo'):
            detalle += ' | ' + str(decision['motivo'])
        if decision.get('discrepancias'):
            detalle += ' | ' + '; '.join(
                f"{d.get('contrato',d.get('symbol','?'))}: esperado {d.get('cantidad_esperada','?')}, broker {d.get('cantidad_broker','?')}"
                for d in decision['discrepancias'][:5])
        orden = decision.get('orden') or {}
        if orden:
            detalle += f" | cantidad {orden.get('qty', '?')} | limite {orden.get('limit_price', '?')}"
        if decision.get('etiqueta_estrategia') or decision.get('estrategia'):
            detalle += ' | ' + str(decision.get('etiqueta_estrategia') or decision['estrategia'])
        if decision.get('numero_patas'):
            detalle += f" | {decision['numero_patas']} patas"
        if decision.get('busqueda'):
            detalle += ' | ' + ({'modelo_bs':'B&S','modelo_heston':'Heston'}.get(decision['busqueda'],'inconsistencia de precios'))
        if decision.get('garantia_reservada_usd'):
            detalle += ' | garantia USD ' + decision['garantia_reservada_usd']
        if decision.get('oi_verificado') is False:detalle+=' | OI no verificado: permitido por configuracion PAPER'
        lineas.append(detalle)
    import csv
    calidad = Path(carpeta) / 'detalle' / 'calibracion.csv'
    if calidad.exists():
        with calidad.open(encoding='utf-8', newline='') as f:
            for fila in csv.DictReader(f):
                if fila.get('confiable', '').lower() != 'true':
                    lineas.append(f"ATENCION {fila['ticker']}: {fila.get('motivo', 'modelo no confiable')}")
    if estado.get('error_calibracion'):
        lineas.append('ERROR de calibracion: ' + estado['error_calibracion'])
    guardar_resumen(carpeta, lineas, 'paper')
    return lineas
