"""Verticales y butterflies de calls/puts en un unico multileg PAPER.

El payoff teorico es acotado; asignacion anticipada/financiacion no son eliminadas
por una orden multileg. Las reducciones conservan todas las patas y sus ratios.
Un cierre de riesgo obsoleto se cancela y confirma antes de otra revision.
"""
import hashlib
import json
import math
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import datetime, timezone, date
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING
from urllib.error import HTTPError
from uuid import uuid4
from comprar_alpaca import edad
from riesgo import validar_open_interest
from ordenes_abiertas import consultar_ordenes_abiertas
from filtros_salida import validar_quote, confirmar_stop
from reentradas import validar_reentrada

TERMINALES={'filled','canceled','expired','rejected','replaced'}
MODELOS_VALUACION=frozenset(('bs','heston'))


def _es_modelo(p):
    return p.get('modelo_precio') in MODELOS_VALUACION


def _etiqueta_modelo(p):
    return 'Heston' if p.get('modelo_precio')=='heston' else 'B&S'


def numero(x, positivo=False):
    n=Decimal(str(x))
    if not n.is_finite() or (positivo and n<=0):raise ValueError('Numero invalido')
    return n


def stop_paquetes_activo(cfg):
    return cfg.get('cerrar_paquetes_por_perdida',cfg.get('cerrar_por_perdida',True))


def configuracion(cfg):
    c=dict(comision=cfg.get('butterfly_comision_contrato',.65),
           ganancia_min=cfg.get('butterfly_ganancia_min_usd',5),
           paquetes=cfg.get('butterfly_max_paquetes',1),
           presupuesto=cfg.get('butterfly_presupuesto_usd',1000),
           max_abiertas=cfg.get('butterfly_max_abiertas',3),
           edad=cfg.get('butterfly_edad_quote_segundos',60),
           desfase=cfg.get('butterfly_desfase_segundos',2),
           cierre_dias=cfg.get('dias_min_venc',3),
           stop=cfg.get('butterfly_stop_usd',50),
           spread=cfg.get('liq_spread_exec',.20),
           min_oi=cfg.get('butterfly_min_open_interest',100),
           edge_min=cfg.get('paquete_edge_min_usd',cfg.get('butterfly_ganancia_min_usd',5)),
           take_profit=cfg.get('paquete_take_profit_usd',cfg.get('butterfly_ganancia_min_usd',5)),
           holgura_stop=cfg.get('paquete_holgura_stop_usd',5),
           holgura_stop_frac=cfg.get('paquete_holgura_stop_frac',.10),
           tick=cfg.get('paquete_tick_precio',.01),
           cfg=cfg)
    if cfg.get('paquetes_sin_minimo'):
        c.update(ganancia_min=0,edge_min=0,take_profit=0)
    if not stop_paquetes_activo(cfg):
        c['stop']=0
    if cfg.get('feed_opciones')=='indicative' and 'butterfly_desfase_indicative_segundos' in cfg:
        c['desfase']=cfg['butterfly_desfase_indicative_segundos']
    for k,v in c.items():
        if k=='cfg' or v is None:continue
        if not math.isfinite(float(v)) or float(v)<0:raise ValueError('Configuracion butterfly invalida: '+k)
    for k in ('paquetes','max_abiertas'):
        if c[k] is None:continue
        if type(c[k]) is not int or c[k]<1:raise ValueError('Cantidad butterfly invalida: '+k)
    if (c['edad']<=0 or (c['presupuesto'] is not None and c['presupuesto']<=0)
            or c['tick']<=0
            or (not cfg.get('paquetes_sin_minimo') and min(c['ganancia_min'],c['edge_min'],c['take_profit'])<=0)
            or (stop_paquetes_activo(cfg) and c['stop']<=0)):
        raise ValueError('Limites butterfly deben ser positivos')
    return c


def _latido(revisar):
    contador=0;ultimo=time.monotonic()
    def paso():
        nonlocal contador,ultimo
        contador+=1;ahora=time.monotonic()
        if revisar and (contador%32==0 or ahora-ultimo>=5):
            revisar();ultimo=time.monotonic()
    return paso


def clasificar(p):
    """Clasificacion explicita sin cambiar los nombres de tablas historicos."""
    estructura='vertical' if len(p['symbols'])==2 else 'butterfly'
    prefijo='modelo' if _es_modelo(p) else 'inconsistencia'
    tipo=p.get('tipo','call')
    return dict(familia=prefijo+'_'+estructura,estructura=estructura,
                estrategia=p.get('clase_estrategia',estructura),tipo=tipo,numero_patas=len(p['symbols']),
                etiqueta_estrategia=('Vertical' if estructura=='vertical' else 'Butterfly')+' '+tipo+
                    (' '+('Heston' if p.get('modelo_precio')=='heston' else 'BS') if prefijo=='modelo' else ' por limites de payoff'))


def ordenar_candidatas(candidatas):
    """Payoff primero; alterna tickers/estructuras y no duplica las mismas patas."""
    unicas={}
    for p in candidatas:
        clave=tuple(sorted(zip(p['symbols'],p['signos'])))
        previo=unicas.get(clave)
        if previo is None or (_es_modelo(previo) and not _es_modelo(p)):
            unicas[clave]=p
    out=[]
    for modelo in (False,True):
        grupos=defaultdict(list)
        for p in unicas.values():
            if _es_modelo(p)==modelo:
                grupos[(clasificar(p)['estructura'],p['ticker'],p.get('tipo','call'))].append(p)
        def score(p):return numero(p.get('ventaja_bs_usd',p.get('piso_neto_usd',0)))
        for grupo in grupos.values():grupo.sort(key=lambda p:(score(p),p['id']),reverse=True)
        claves=sorted(grupos,key=lambda k:(-score(grupos[k][0]),k))
        for i in range(max((len(v) for v in grupos.values()),default=0)):
            out.extend(grupos[k][i] for k in claves if i<len(grupos[k]))
    return out


def _estructura(p):
    ks=list(map(numero,p['strikes']));signos=p['signos'];symbols=p['symbols'];tipo=p.get('tipo','call')
    if tipo not in ('call','put') or any(k<=0 for k in ks) or len(ks)!=len(symbols) or len(ks)!=len(signos) or len(set(symbols))!=len(symbols):
        raise ValueError('Estructura de paquete invalida')
    if len(ks)==2:
        if ks[0]==ks[1] or signos not in ([1,-1],[-1,1]):raise ValueError('Vertical exige dos strikes y ratios 1:1')
    elif len(ks)==3:
        if not ks[0]<ks[1]<ks[2] or ks[1]-ks[0]!=ks[2]-ks[1] or signos not in ([1,-2,1],[-1,2,-1]):
            raise ValueError('Butterfly exige tres strikes equidistantes y ratios 1:2:1')
    else:raise ValueError('Paquete exige dos o tres patas protegidas')
    payoffs=[sum((max(s-k,Decimal(0)) if tipo=='call' else max(k-s,Decimal(0)))*n for k,n in zip(ks,signos)) for s in [Decimal(0),*ks,max(ks)*2]]
    piso=min(payoffs);techo=max(payoffs)
    if 'piso_payoff' in p and numero(p['piso_payoff'])!=piso:raise ValueError('Piso payoff inconsistente con las patas')
    return piso,techo


def _politica(p,c):
    guardada=p.get('politica_salida_paquete') or {}
    politica={k:numero(guardada.get(k,c[v])) for k,v in (
        ('stop_usd','stop'),('take_profit_usd','take_profit'),('comision_contrato','comision'),
        ('tick_precio','tick'),('holgura_stop_usd','holgura_stop'),('holgura_stop_frac','holgura_stop_frac'))}
    if not stop_paquetes_activo(c['cfg']):
        politica['stop_usd']=Decimal(0)
    if c['cfg'].get('paquetes_sin_minimo'):
        # Reemplaza tambien pisos guardados antes del cambio de configuracion.
        objetivo=Decimal(0)
        if _es_modelo(p) and 'ventaja_bs_usd' in p:
            fraccion=numero(c['cfg'].get('paquete_tp_fraccion_edge',c['cfg'].get('tp_frac',.6)),True)
            if fraccion>1:raise ValueError('Fraccion TP de paquete debe estar entre cero y uno')
            objetivo=max(Decimal(0),numero(p['ventaja_bs_usd']))*fraccion
        politica['take_profit_usd']=objetivo
    return politica


def _redondear(debito,tick,redondeo):
    return (debito/tick).to_integral_value(rounding=redondeo)*tick


def _limite_apertura(debito,techo,c):
    """Precio firmado ejecutable, con holgura limitada por la ventaja minima."""
    tick=numero(c['tick'],True)
    holgura=numero(c['cfg'].get('paquete_holgura_entrada_ticks',0))
    if holgura not in (0,1):raise ValueError('Holgura de entrada debe ser cero o un tick')
    ejecutable=_redondear(debito,tick,ROUND_CEILING)
    maximo=_redondear(techo,tick,ROUND_FLOOR)
    if ejecutable>maximo:return None
    return min(ejecutable+holgura*tick,maximo)


def _referencia_modelo(f):
    ref=dict(modelo_precio=f.get('modelo_precio'),modelo_vol=f.get('modelo_vol'),version_modelo=f.get('version_modelo',f.get('modelo_version')),
                grupo_validacion=f.get('grupo_validacion'),F=str(numero(f['F'])) if f.get('F') is not None else None)
    if f.get('modelo_precio')=='heston':
        ref.update(parametros_heston=f.get('parametros_heston'),heston_carry_q=f.get('heston_carry_q'))
    return ref


def _margen_fila_modelo(f):
    """Heston conserva incertidumbre empirica y la tolerancia de cuadratura."""
    margen=numero(f.get('margen_modelo_precio',0))
    if margen<0:raise ValueError('Margen de modelo del paquete invalido')
    if f.get('modelo_precio')=='heston':
        numerico=numero(f.get('margen_numerico',0))
        if numerico<0:raise ValueError('Margen numerico del paquete invalido')
        margen+=numerico
    return margen


def _tiempo_quote(q,c,now):
    # Una busqueda usa la misma foto y el mismo reloj para todas las combinaciones.
    # El cache vive solo en esa busqueda; la recotizacion siempre valida de nuevo.
    cache=c.get('_cache_quotes')
    clave=id(q)
    if cache is not None and clave in cache:
        tiempo,error=cache[clave]
        if error is not None:raise error[0](*error[1])
        return tiempo
    try:
        bid,ask=numero(q['bp'],True),numero(q['ap'],True)
        if ask<bid or (ask-bid)/((ask+bid)/2)>numero(c['spread']):raise ValueError('Spread ancho/cruzado')
        if not 0<=edad(q['t'],now)<=c['edad']:raise ValueError('Quote antigua/futura')
        tiempo=datetime.fromisoformat(q['t'].replace('Z','+00:00'))
    except (ValueError,ArithmeticError) as exc:
        if cache is not None:cache[clave]=(None,(type(exc),exc.args))
        raise
    if cache is not None:cache[clave]=(tiempo,None)
    return tiempo


def validar_liquidacion_inicial(p,quotes,c):
    """No abrir ya dentro del stop: bid/ask, comisiones, tick y holgura netos."""
    _estructura(p)
    if len(quotes)!=len(p['symbols']):raise ValueError('Quotes incompletas del paquete')
    politica=_politica(p,c);signos=p['signos'];n_contratos=sum(abs(n) for n in signos)
    cierre=sum((numero(q['ap'] if n<0 else q['bp'])*(-n) for q,n in zip(quotes,signos)),Decimal(0))
    cierre=_redondear(cierre,politica['tick_precio'],ROUND_CEILING)
    if cierre==0:cierre=politica['tick_precio']
    costos=politica['comision_contrato']*n_contratos*2
    # El tick adicional preserva holgura tras discretizacion y no amplia el stop.
    perdida=max(Decimal(0),(numero(p['limite'])+cierre)*100+costos+politica['tick_precio']*100)
    holgura=max(politica['holgura_stop_usd'],politica['stop_usd']*politica['holgura_stop_frac'])
    prof_entrada=min(int(numero(q['as'] if n>0 else q['bs'])/abs(n)) for q,n in zip(quotes,signos))
    prof_salida=min(int(numero(q['bs'] if n>0 else q['as'])/abs(n)) for q,n in zip(quotes,signos))
    if prof_salida<1:raise ValueError('Profundidad de salida insuficiente para una unidad completa')
    if stop_paquetes_activo(c['cfg']) and perdida+holgura>=politica['stop_usd']:
        raise ValueError(f'Liquidacion inicial y holgura consumen stop: {perdida}+{holgura} >= {politica["stop_usd"]} USD/unidad')
    return dict(perdida_liquidacion_inicial_usd=str(perdida),holgura_stop_usd=str(holgura),
                debito_liquidacion_inicial=str(cierre),profundidad_entrada=prof_entrada,
                profundidad_salida=prof_salida,paquetes_profundidad=min(prof_entrada,prof_salida),
                politica_salida_paquete={k:str(v) for k,v in politica.items()})


def construir(ticker,venc,strikes,symbols,quotes,c,now,tipo='call'):
    ks=list(map(numero,strikes))
    if len(set(symbols))!=3 or not ks[0]<ks[1]<ks[2] or ks[1]-ks[0]!=ks[2]-ks[1]:
        raise ValueError('Butterfly exige tres strikes equidistantes distintos')
    if (date.fromisoformat(venc)-now.date()).days<=c['cierre_dias']:
        raise ValueError('Vida insuficiente para cierre supervisado')
    tiempos=[]
    for q in quotes:
        tiempo=_tiempo_quote(q,c,now)
        if numero(q['bs'])<1 or numero(q['as'])<1:raise ValueError('Sin profundidad')
        tiempos.append(tiempo)
    if (max(tiempos)-min(tiempos)).total_seconds()>c['desfase']:raise ValueError('Quotes no sincronizadas')
    ancho=ks[1]-ks[0]
    costos=numero(c['comision'])*8 # 4 contratos abrir + 4 cerrar por paquete.
    found=[]
    for sentido,signos,piso in [('larga',[1,-2,1],Decimal(0)),('inversa',[-1,2,-1],-ancho)]:
        debito=sum((numero(q['ap'])*n if n>0 else numero(q['bp'])*n for q,n in zip(quotes,signos)),Decimal(0))
        # El precio firmado maximo aceptable preserva el piso neto configurado.
        techo=piso-(costos+numero(c['edge_min']))/100
        if debito>techo:continue
        limite=_limite_apertura(debito,techo,c)
        if limite is None:continue
        if (piso-limite)*100-costos<=0:continue
        prof=min(int(numero(q['as'] if n>0 else q['bs'])/abs(n)) for q,n in zip(quotes,signos))
        if prof<1:continue
        key=hashlib.sha256(('|'.join(symbols)+sentido).encode()).hexdigest()[:24]
        p=dict(id=key,ticker=ticker,venc=venc,tipo=tipo,strikes=list(map(str,ks)),symbols=symbols,
                          sentido=sentido,signos=signos,ancho=str(ancho),debito_ejecutable=str(debito),
                          limite=str(limite),piso_payoff=str(piso),piso_neto_usd=str((piso-limite)*100-costos),
                          techo_economico_entrada=str(techo),holgura_entrada_usd=str((limite-debito)*100),
                          paquetes_profundidad=prof,quote_timestamp=max(tiempos).isoformat(),
                          clase_estrategia='butterfly',clasificacion='inconsistencia_payoff_teorico_con_riesgo_de_asignacion')
        p.update(validar_liquidacion_inicial(p,quotes,c));p.update(clasificar(p));found.append(p)
    return found


def construir_vertical(ticker,venc,tipo,strikes,symbols,quotes,c,now):
    """Monotonicidad y cota del ancho, sin precios BS ni patas descubiertas."""
    ks=list(map(numero,strikes))
    if len(ks)!=2 or not ks[0]<ks[1] or tipo not in ('call','put'):
        raise ValueError('Vertical exige dos strikes ordenados y tipo call/put')
    if (date.fromisoformat(venc)-now.date()).days<=c['cierre_dias']:
        raise ValueError('Vida insuficiente para cierre supervisado')
    tiempos=[]
    for q in quotes:
        tiempo=_tiempo_quote(q,c,now)
        if min(numero(q['bs']),numero(q['as']))<1:raise ValueError('Sin profundidad')
        tiempos.append(tiempo)
    if (max(tiempos)-min(tiempos)).total_seconds()>c['desfase']:raise ValueError('Quotes no sincronizadas')
    ancho=ks[1]-ks[0];costos=numero(c['comision'])*4;found=[]
    largos=[1,-1] if tipo=='call' else [-1,1]
    for sentido,signos,piso in [('vertical_larga',largos,Decimal(0)),('vertical_inversa',[-n for n in largos],-ancho)]:
        debito=sum((numero(q['ap'] if n>0 else q['bp'])*n for q,n in zip(quotes,signos)),Decimal(0))
        techo=piso-(costos+numero(c['edge_min']))/100
        if debito>techo:continue
        limite=_limite_apertura(debito,techo,c)
        if limite is None:continue
        if (piso-limite)*100-costos<=0:continue
        key=hashlib.sha256(('|'.join(symbols)+sentido).encode()).hexdigest()[:24]
        p=dict(id=key,ticker=ticker,venc=venc,tipo=tipo,strikes=list(map(str,ks)),symbols=symbols,
               sentido=sentido,signos=signos,ancho=str(ancho),debito_ejecutable=str(debito),
               limite=str(limite),piso_payoff=str(piso),piso_neto_usd=str((piso-limite)*100-costos),
               techo_economico_entrada=str(techo),holgura_entrada_usd=str((limite-debito)*100),
               quote_timestamp=max(tiempos).isoformat(),clase_estrategia='vertical_payoff',
               condicion_payoff='monotonicidad' if piso==0 else 'cota_ancho',
               clasificacion='inconsistencia_payoff_teorico_con_riesgo_de_asignacion')
        p.update(validar_liquidacion_inicial(p,quotes,c));p.update(clasificar(p));found.append(p)
    return found


def detectar(rows,cfg,now=None,revisar=None):
    now=now or datetime.now(timezone.utc);c=configuracion(cfg);grupos={};out=[];latido=_latido(revisar)
    c['_cache_quotes']={}
    analizadas=Counter();descartes=Counter();por_grupo=defaultdict(Counter)
    for r in rows:
        try:
            latido()
            if r['option_type'] not in ('call','put'):continue
            quote=dict(bp=r['bid'],ap=r['ask'],bs=r['bid_size'],**{'as':r['ask_size']},t=r['quote_timestamp'])
            key=(r['underlying'],r['expiration_date'],r['option_type'])
            strike=numero(r['strike'],True)
            grupos.setdefault(key,{})[strike]=(r['contract_symbol'],quote)
        except (KeyError,ValueError,ArithmeticError):continue
    for (ticker,venc,tipo),group in grupos.items():
        strikes=sorted(group)
        for j,k2 in enumerate(strikes if cfg.get('butterfly_habilitada',True) else []):
            for k1 in strikes[:j]:
                k3=2*k2-k1
                if k3 not in group:continue
                latido();analizadas['butterfly_'+tipo]+=1
                symbols,quotes=zip(*(group[k] for k in (k1,k2,k3)))
                try:out.extend(construir(ticker,venc,[k1,k2,k3],list(symbols),list(quotes),c,now,tipo))
                except (ValueError,ArithmeticError) as exc:descartes[str(exc)]+=1
        if cfg.get('verticales_arbitraje',False):
            for i,k1 in enumerate(strikes):
                for k2 in strikes[i+1:]:
                    latido();analizadas['vertical_'+tipo]+=1
                    symbols,quotes=zip(*(group[k] for k in (k1,k2)))
                    try:out.extend(construir_vertical(ticker,venc,tipo,[k1,k2],list(symbols),list(quotes),c,now))
                    except (ValueError,ArithmeticError) as exc:descartes[str(exc)]+=1
    for p in out:por_grupo[p['ticker']][p['estructura']+'_'+p['tipo']]+=1
    cfg['diagnostico_paquetes_payoff']=dict(familia='inconsistencia_payoff',analizadas=dict(analizadas),por_familia=dict(Counter(p['familia'] for p in out)),
        descartes=dict(descartes),oportunidades=len(out),por_ticker={k:dict(v) for k,v in por_grupo.items()})
    return ordenar_candidatas(out)


def construir_bs(p, quotes, c, now):
    """Valida el paquete contra su modelo; nombres *_bs conservan el journal legado."""
    from plazos_opciones import permite_entrada
    if not permite_entrada(p['venc'],c['cfg'],now):
        raise ValueError('Vencimiento fuera de rango u horario de entrada')
    if not 0 <= edad(p['modelo_timestamp'],now) <= c['cfg'].get('max_edad_modelo_segundos',1200):
        raise ValueError('Modelo '+_etiqueta_modelo(p)+' del paquete desactualizado')
    tiempos=[]
    for q in quotes:
        bid,ask=numero(q['bp'],True),numero(q['ap'],True)
        if ask<bid or (ask-bid)/((ask+bid)/2)>numero(c['spread']):raise ValueError('Spread ancho/cruzado')
        if not 0<=edad(q['t'],now)<=c['edad']:raise ValueError('Quote antigua/futura')
        if min(numero(q['bs']),numero(q['as']))<c['cfg'].get('liq_prof_exec',5):raise ValueError('Profundidad insuficiente')
        tiempos.append(datetime.fromisoformat(q['t'].replace('Z','+00:00')))
    if (max(tiempos)-min(tiempos)).total_seconds()>c['desfase']:raise ValueError('Quotes no sincronizadas')
    signos=p['signos']; contratos=sum(abs(n) for n in signos)
    _estructura(p)
    debito=sum((numero(q['ap'] if n>0 else q['bp'])*n for q,n in zip(quotes,signos)),Decimal(0))
    teorico=sum((numero(v)*n for v,n in zip(p['precios_bs'],signos)),Decimal(0))
    costos=numero(c['comision'])*contratos*2
    margenes=p.get('margenes_modelo',[0]*len(signos))
    if len(margenes)!=len(signos) or any(numero(m)<0 for m in margenes):raise ValueError('Margen de modelo del paquete invalido')
    margen_modelo=sum((numero(m)*abs(n) for m,n in zip(margenes,signos)),Decimal(0))*100
    ventaja_bruta=(teorico-debito)*100-costos
    ventaja=ventaja_bruta-margen_modelo
    sin_minimo=c['cfg'].get('paquetes_sin_minimo',False)
    umbral=Decimal(0) if sin_minimo else numero(c['cfg'].get('umbral_senal',.02))*max(abs(teorico),Decimal('.01'))*100
    ventaja_minima=max(numero(c['edge_min']),umbral)
    if c['cfg'].get('politica_salida_unificada',False) and not sin_minimo:
        objetivo_guardado=(p.get('politica_salida_paquete') or {}).get('take_profit_usd',c['take_profit'])
        ventaja_minima=max(ventaja_minima,numero(objetivo_guardado))
    if ventaja<=0 or ventaja < ventaja_minima:return None
    if p['clase_estrategia']=='venta_cubierta' and debito>=0:return None
    techo=teorico-(costos+margen_modelo+ventaja_minima)/100
    limite=_limite_apertura(debito,techo,c)
    if limite is None or limite==0 or (p['clase_estrategia']=='venta_cubierta' and limite>0):return None
    ventaja_bruta=(teorico-limite)*100-costos
    ventaja=ventaja_bruta-margen_modelo
    if ventaja<=0:return None
    perdida=max(Decimal(0),limite-numero(p['piso_payoff']))*100+costos
    if perdida<=0:raise ValueError('Garantia de riesgo invalida')
    prof=min(int(numero(q['as'] if n>0 else q['bs'])/abs(n)) for q,n in zip(quotes,signos))
    actual=dict(p,limite=str(limite),debito_ejecutable=str(debito),valor_bs=str(teorico),
                precios_modelo=list(p['precios_bs']),
                ventaja_bs_usd=str(ventaja),ventaja_bs_bruta_usd=str(ventaja_bruta),margen_modelo_usd=str(margen_modelo),piso_neto_usd=str((numero(p['piso_payoff'])-limite)*100-costos),
                techo_economico_entrada=str(techo),holgura_entrada_usd=str((limite-debito)*100),
                perdida_maxima_usd=str(perdida),paquetes_profundidad=prof,
                quote_timestamp=max(tiempos).isoformat(),clasificacion='convergencia_'+('Heston' if p.get('modelo_precio')=='heston' else 'BS')+'_no_arbitraje_garantizado',
                valor_modelo=str(teorico),ventaja_modelo_usd=str(ventaja),ventaja_modelo_bruta_usd=str(ventaja_bruta))
    actual.update(validar_liquidacion_inicial(actual,quotes,c));actual.update(clasificar(actual))
    if c['cfg'].get('politica_salida_unificada',False):
        politica=actual['politica_salida_paquete']
        fraccion=numero(c['cfg'].get('paquete_tp_fraccion_edge',c['cfg'].get('tp_frac',.6)))
        if not 0<fraccion<=1:raise ValueError('Fraccion TP de paquete debe estar entre cero y uno')
        objetivo=(ventaja*fraccion if sin_minimo else
                  numero(p['politica_salida_paquete']['take_profit_usd']) if p.get('politica_salida_paquete') else
                  max(numero(c['take_profit']),ventaja*fraccion))
        if objetivo>ventaja:raise ValueError('Objetivo neto del paquete supera ventaja neta disponible')
        politica.update(version=2,take_profit_usd=str(objetivo))
        if stop_paquetes_activo(c['cfg']):
            perdida_nominal=numero(politica['stop_usd']);pbe=perdida_nominal/(perdida_nominal+objetivo)
            maximo=numero(c['cfg'].get('p_be_max',.85))
            if not 0<maximo<1:raise ValueError('pBE maximo de paquete invalido')
            if pbe>maximo:raise ValueError(f'pBE neto nominal de paquete {pbe:.1%} supera maximo {maximo:.1%}')
            actual['pbe_neto_nominal']=str(pbe)
        actual['objetivo_neto_usd_por_unidad']=str(objetivo)
    return actual


def detectar_bs(rows,senales,cfg,now=None,revisar=None):
    """Butterflies y ventas mediante vertical cubierto en un unico MLeg."""
    now=now or datetime.now(timezone.utc);c=configuracion(cfg)
    modelo=cfg.get('modelo_precio','bs')
    if modelo not in MODELOS_VALUACION:
        raise ValueError('Modelo de paquetes no soportado: '+str(modelo))
    modelos={f['contrato']:f for f in senales if f.get('modelo_precio')==modelo and f.get('modelo_confiable')}
    comun=None
    if rows and 'underlying_close' in rows[0] and any(f.get('modelo_vol') in ('smile_cruzada_por_strike','heston_cruzado_por_strike') for f in modelos.values()):
        from referencia_paquetes import ReferenciasPaquetesBS
        comun=ReferenciasPaquetesBS(rows,cfg,now,revisar)
    latido=_latido(revisar)
    grupos={};out=[];motivos=Counter();analizadas=Counter();rechazos_ventas={}
    analizadas_ticker=defaultdict(Counter);descartes_ticker=defaultdict(Counter)
    for r in rows:
        latido()
        f=modelos.get(r['contract_symbol'])
        if not f or not f.get('evaluable_paquete',f.get('evaluable_entrada')):continue
        clave=(r['underlying'],r['expiration_date'],r['option_type'])
        quote=dict(bp=r['bid'],ap=r['ask'],bs=r['bid_size'],**{'as':r['ask_size']},t=r['quote_timestamp'])
        grupos.setdefault(clave,{})[numero(r['strike'])]=(f,quote)
    def agregar(ticker,venc,tipo,ks,signos,clase,sentido,piso):
        latido()
        analizadas[clase]+=1
        analizadas_ticker[ticker][clase]+=1
        fs,qs=zip(*(grupo[k] for k in ks))
        symbols=[f['contrato'] for f in fs]
        referencias=[_referencia_modelo(f) for f in fs]
        distintas=any(r!=referencias[0] for r in referencias)
        if distintas and comun is None:
            rechazo='referencias de calibracion distintas'
            motivos[rechazo]+=1;descartes_ticker[ticker][rechazo]+=1
            if clase=='venta_cubierta':rechazos_ventas.setdefault(symbols[0],Counter())[rechazo]+=1
            return
        if referencias[0]['modelo_vol'] and any('margen_modelo_precio' not in f for f in fs):
            rechazo='incertidumbre del modelo ausente en una pata'
            motivos[rechazo]+=1;descartes_ticker[ticker][rechazo]+=1
            return
        try:margenes=[str(_margen_fila_modelo(f)) for f in fs]
        except (ValueError,ArithmeticError) as exc:
            rechazo=str(exc);motivos[rechazo]+=1;descartes_ticker[ticker][rechazo]+=1
            return
        key=hashlib.sha256(('|'.join(symbols)+sentido+modelo).encode()).hexdigest()[:24]
        p=dict(id=key,ticker=ticker,venc=str(venc),tipo=tipo,strikes=list(map(str,ks)),symbols=symbols,
               signos=signos,sentido=sentido,ancho=str(max(ks)-min(ks)),piso_payoff=str(piso),
               precios_bs=[str(f['arbol']) for f in fs],modelo_timestamp=min(f['modelo_cotizacion_mas_antigua'] for f in fs),
               precios_modelo=[str(f['arbol']) for f in fs],
               margenes_modelo=margenes,
               referencia_calibracion=referencias[0],
               clase_estrategia=clase,modelo_precio=modelo)
        if clase=='venta_cubierta':p['contrato_vendido']=symbols[0]
        rechazo=''
        try:
            if distintas:
                # Cribado económico barato antes de un ajuste por combinación.
                # Nunca se abre usando la mezcla: la referencia final excluye
                # TODOS los strikes del paquete, también sus pares call/put.
                debito=sum((numero(q['ap'] if n>0 else q['bp'])*n for q,n in zip(qs,signos)),Decimal(0))
                teorico=sum((numero(f['arbol'])*n for f,n in zip(fs,signos)),Decimal(0))
                costos=numero(c['comision'])*sum(abs(n) for n in signos)*2
                incertidumbre=sum((_margen_fila_modelo(f)*abs(n) for f,n in zip(fs,signos)),Decimal(0))*100
                preliminar=(teorico-debito)*100-costos-incertidumbre
                if preliminar<=0 or preliminar<numero(c['edge_min']):
                    raise ValueError('ventaja preliminar neta insuficiente para recalibrar paquete')
                p['limite']=str(_redondear(debito,numero(c['tick']),ROUND_FLOOR))
                validar_liquidacion_inicial(p,list(qs),c)
                ref=comun.valuar(symbols)
                ref['margenes_modelo']=[str(max(numero(a),numero(b))) for a,b in zip(p['margenes_modelo'],ref['margenes_modelo'])]
                p.update(ref)
            candidata=construir_bs(p,list(qs),c,now)
            if candidata:out.append(candidata)
            else:rechazo='ventaja '+_etiqueta_modelo(p)+' neta insuficiente o venta sin credito'
        except (ValueError,ArithmeticError) as exc:rechazo=str(exc)
        if rechazo:
            motivos[rechazo]+=1
            descartes_ticker[ticker][rechazo]+=1
            if clase=='venta_cubierta':rechazos_ventas.setdefault(symbols[0],Counter())[rechazo]+=1
    for (ticker,venc,tipo),grupo in grupos.items():
        strikes=sorted(grupo)
        if cfg.get('butterfly_habilitada'):
            for j,k2 in enumerate(strikes):
                for k1 in strikes[:j]:
                    k3=2*k2-k1
                    if k3 not in grupo:continue
                    agregar(ticker,venc,tipo,[k1,k2,k3],[1,-2,1],'butterfly','larga',Decimal(0))
                    agregar(ticker,venc,tipo,[k1,k2,k3],[-1,2,-1],'butterfly','inversa',-(k2-k1))
        if cfg.get('ventas_cubiertas'):
            for k in strikes:
                if not cfg.get('verticales_por_paquete') and grupo[k][0]['lado']!='VENDER':continue
                protecciones=[j for j in strikes if (j>k if tipo=='call' else j<k)]
                if not protecciones:motivos['venta sin opcion protectora liquida/valida']+=1
                for protector in protecciones:
                    agregar(ticker,venc,tipo,[k,protector],[-1,1],'venta_cubierta','vertical_credito',-abs(protector-k))
    # Cada paquete conserva sus patas; el orden alterna estructuras y tickers.
    ventas={}
    for f in senales:
        if f.get('lado')!='VENDER':continue
        protectoras=[g for g in senales if g.get('ticker')==f['ticker'] and g.get('venc')==f['venc']
                     and g.get('tipo')==f['tipo'] and (g['strike']>f['strike'] if f['tipo']=='call' else g['strike']<f['strike'])]
        aprobadas=[g for g in protectoras if g.get('evaluable_paquete',g.get('evaluable_entrada'))]
        candidatos=[p for p in out if p.get('contrato_vendido')==f['contrato']]
        if candidatos:
            motivo=f'{len(candidatos)} spreads cubiertos candidatos; ver resultado del ejecutor.'
        elif not aprobadas:
            descartes=Counter(g.get('motivo_senal') or 'proteccion no aprobada' for g in protectoras)
            motivo='SIN ENTRADA: ninguna opcion protectora aprobada'
            if descartes:motivo+=' ('+'; '.join(f'{n} {m}' for m,n in descartes.most_common())+')'
            else:motivo+=' del mismo vencimiento y tipo'
        else:
            descartes=rechazos_ventas.get(f['contrato'],{})
            motivo='SIN ENTRADA: '+('; '.join(f'{n} spreads: {m}' for m,n in descartes.items()) or 'ningun spread cubierto aprobado')
        ventas[f['contrato']]=motivo
    por_ticker={t:dict(analizadas=dict(analizadas_ticker[t]),descartes=dict(descartes_ticker[t]),
                      candidatos=sum(p['ticker']==t for p in out)) for t in sorted({f['ticker'] for f in senales})}
    cfg['diagnostico_paquetes_bs']=dict(analizadas=dict(analizadas),descartes=dict(motivos),oportunidades=len(out),ventas=ventas,por_ticker=por_ticker,por_familia=dict(Counter(p['familia'] for p in out)),
        ajustes_referencia_comun=comun.ajustes if comun is not None else 0,modelo_precio=modelo)
    cfg['diagnostico_paquetes_modelo']=cfg['diagnostico_paquetes_bs']
    return ordenar_candidatas(out)


class Libro:
    def __init__(self,registro):
        self.reg=registro;self.db=registro.db;self.cuenta=registro.account
        self.db.execute('CREATE TABLE IF NOT EXISTS bf_paquetes(cuenta TEXT,id TEXT,datos TEXT,PRIMARY KEY(cuenta,id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS bf_ordenes(cuenta TEXT,cid TEXT,paquete TEXT,clase TEXT,dia TEXT,payload TEXT,respuesta TEXT,PRIMARY KEY(cuenta,cid))')
        self.db.commit()
    def ordenes(self):
        return [dict(r) for r in self.db.execute('SELECT * FROM bf_ordenes WHERE cuenta=? ORDER BY rowid',(self.cuenta,))]
    def paquetes(self):
        return {r['id']:json.loads(r['datos']) for r in self.db.execute('SELECT * FROM bf_paquetes WHERE cuenta=?',(self.cuenta,))}
    def registrar(self,p,order,clase,now):
        with self.db:
            if clase=='apertura':
                self.db.execute('INSERT INTO bf_paquetes VALUES (?,?,?) ON CONFLICT(cuenta,id) DO UPDATE SET datos=excluded.datos',
                                (self.cuenta,p['id'],json.dumps(p)))
            meta={'_intento_creado_utc':now.isoformat()}
            if p.get('politica_salida_paquete'):meta['_politica_salida_paquete']=p['politica_salida_paquete']
            if clase=='cierre' and p.get('motivo_cierre'):meta['_motivo_cierre']=p['motivo_cierre']
            self.db.execute('INSERT INTO bf_ordenes VALUES (?,?,?,?,?,?,?)',(self.cuenta,order['client_order_id'],p['id'],clase,now.date().isoformat(),json.dumps(order),json.dumps(meta)))
    def actualizar(self,cid,resp):
        fila=self.db.execute('SELECT respuesta FROM bf_ordenes WHERE cuenta=? AND cid=?',(self.cuenta,cid)).fetchone()
        anterior=json.loads(fila['respuesta']) if fila else {}
        guardada=dict(resp)
        for k in ('_intento_creado_utc','_politica_salida_paquete','_motivo_cierre',
                  '_cancelacion_apertura_revisar'):
            if k not in guardada and k in anterior:guardada[k]=anterior[k]
        with self.db:self.db.execute('UPDATE bf_ordenes SET respuesta=? WHERE cuenta=? AND cid=?',(json.dumps(guardada),self.cuenta,cid))


def _validar_frescura_apertura(p,cfg):
    if not (cfg or {}).get('freno_riesgo_activo',False):return
    desfase=cfg.get('butterfly_desfase_indicative_segundos',30) if p.get('feed')=='indicative' else cfg.get('butterfly_desfase_segundos',2)
    ventana=max(0,float(cfg.get('butterfly_edad_quote_segundos',60))-float(desfase))
    if not 0<=edad(p['quote_timestamp'],datetime.now(timezone.utc))<=ventana:
        raise ValueError('Quote de paquete antigua antes del POST')


def enviar(api,libro,p,order,clase,now,cfg=None):
    # Journal antes del POST. Nunca reenviar una respuesta incierta.
    cid=order['client_order_id']
    try:api.request('/v2/orders:by_client_order_id',{'client_order_id':cid})
    except HTTPError as exc:
        if exc.code!=404:raise
    else:raise ValueError('Client id ya existe en el broker; requiere reconciliacion')
    if clase == 'apertura':
        import paper_bot as bot
        import freno_riesgo
        if bot.STOP.exists() or ((cfg or {}).get('freno_riesgo_activo', False) and freno_riesgo.PAUSA.exists()):
            raise ValueError('Aperturas pausadas antes de reservar paquete')
        _validar_frescura_apertura(p,cfg)
    libro.registrar(p,order,clase,now)
    if clase == 'apertura' and (bot.STOP.exists() or ((cfg or {}).get('freno_riesgo_activo', False) and freno_riesgo.PAUSA.exists())):
        libro.actualizar(cid, dict(status='rejected', filled_qty='0', motivo='No enviada: pausa detectada antes del POST'))
        raise ValueError('Aperturas pausadas antes del POST')
    if clase == 'apertura':
        try:_validar_frescura_apertura(p,cfg)
        except (ValueError,KeyError) as exc:
            libro.actualizar(cid,dict(status='rejected',filled_qty='0',motivo='No enviada: quote vencida antes del POST'))
            raise ValueError('Quote de paquete antigua antes del POST') from exc
    try:
        resp=api.request('/v2/orders',payload=order)
        if not isinstance(resp,dict) or not resp.get('id') or not resp.get('status'):raise ValueError('Respuesta POST incompleta')
        libro.actualizar(cid,resp)
        return resp
    except HTTPError as exc:
        if exc.code in (400,401,403,422):libro.actualizar(cid,{'status':'rejected','filled_qty':'0','http_code':exc.code})
        raise


def payload(p,qty,limite,clase,cid):
    _estructura(p)
    if clase not in ('apertura','cierre') or numero(qty,True)!=int(numero(qty,True)):
        raise ValueError('Clase o cantidad invalida para paquete atomico')
    opening=clase=='apertura'
    signs=p['signos'] if opening else [-n for n in p['signos']]
    return dict(order_class='mleg',qty=str(qty),type='limit',limit_price=str(limite),time_in_force='day',client_order_id=cid,
                legs=[dict(symbol=s,ratio_qty=str(abs(n)),side='buy' if n>0 else 'sell',
                           position_intent=('buy_to_open' if n>0 else 'sell_to_open') if opening else ('buy_to_close' if n>0 else 'sell_to_close')) for s,n in zip(p['symbols'],signs)])


def reconciliar(api,libro,comision=Decimal('.65')):
    paquetes=libro.paquetes();res={k:dict(neto=0,pendiente=False,error='',cash=Decimal(0),operados=0,
                                        cash_posicion=Decimal(0),costos_posicion=Decimal(0),
                                        cash_total=Decimal(0),operados_total=0,costos=Decimal(0),costos_total=Decimal(0)) for k in paquetes}
    for row in libro.ordenes():
        p=paquetes[row['paquete']];item=res[row['paquete']]
        order=json.loads(row['payload']);stored=json.loads(row['respuesta'])
        resp=stored
        if not stored.get('id') and stored.get('status')=='rejected':continue
        final_completo=stored.get('status') in TERMINALES and (
            not numero(stored.get('filled_qty') or 0) or bool(stored.get('legs')))
        if not final_completo:
            try:
                resp=api.request('/v2/orders:by_client_order_id',{'client_order_id':row['cid']})
                if resp.get('id'):resp=api.request('/v2/orders/'+resp['id'],{'nested':'true'})
                libro.actualizar(row['cid'],resp)
            except HTTPError as exc:
                if exc.code!=404:raise
                item['error']='orden_no_reconciliada';item['pendiente']=True;continue
        estado=resp.get('status')
        if estado not in TERMINALES:item['pendiente']=True
        try:
            qty=numero(resp.get('filled_qty') or 0)
            if qty<0 or qty!=int(qty) or qty>numero(order['qty']):raise ValueError('Cantidad de paquete invalida')
            if qty:
                legs={l['symbol']:l for l in (resp.get('legs') or [])}
                for l in order['legs']:
                    actual=legs[l['symbol']]
                    if actual.get('side')!=l['side'] or numero(actual.get('filled_qty') or 0)!=qty*numero(l['ratio_qty']):
                        raise ValueError('Fills de patas no respetan la proporcion')
                debito=sum((numero(legs[l['symbol']]['filled_avg_price'],True)*numero(l['ratio_qty'])*(1 if l['side']=='buy' else -1) for l in order['legs']),Decimal(0))
                # El id del paquete se reutiliza tras cerrar. Cada nueva
                # posicion comienza su propio PnL; el historial sigue intacto.
                if row['clase']=='apertura' and item['neto']==0:
                    item['cash']=Decimal(0);item['operados']=0;item['costos']=Decimal(0)
                    item['cash_posicion']=Decimal(0);item['costos_posicion']=Decimal(0)
                item['cash']-=debito*qty*100
                operados=int(qty)*sum(int(l['ratio_qty']) for l in order['legs'])
                item['operados']+=operados
                item['cash_total']-=debito*qty*100
                item['operados_total']+=operados
                politica=stored.get('_politica_salida_paquete') or {}
                costo=numero(politica.get('comision_contrato',comision))*operados
                item['costos']+=costo;item['costos_total']+=costo
                if row['clase']=='apertura':
                    item['cash_posicion']-=debito*qty*100
                    item['costos_posicion']+=costo
                else:
                    if qty>item['neto']:raise ValueError('Cierre excede unidades propias')
                    factor=(Decimal(item['neto'])-qty)/Decimal(item['neto'])
                    item['cash_posicion']*=factor;item['costos_posicion']*=factor
            item['neto']+=int(qty)*(1 if row['clase']=='apertura' else -1)
        except (KeyError,ValueError,ArithmeticError):item['error']='fills_inconsistentes';item['pendiente']=True
    for item in res.values():
        if item['neto']<0:item['error']='cantidad_neta_negativa'
    return res


def simbolos_ordenes(orders):
    symbols=set()
    for o in orders:
        if o.get('symbol'):symbols.add(o['symbol'])
        symbols.update(simbolos_ordenes(o.get('legs') or []))
    return symbols


def cotizar(api,p,feed,c,now,apertura=True,*,temporal=False,cantidad=1,detalle=False,riesgo=False):
    response=api.request('/v1beta1/options/quotes/latest',{'symbols':','.join(p['symbols']),'feed':feed},data=True)
    quotes=[response['quotes'][s] for s in p['symbols']]
    if apertura:
        def valorar():
            instante=datetime.now(timezone.utc)
            if _es_modelo(p):
                return construir_bs(p,quotes,c,instante)
            if len(p['symbols'])==2:
                actuales=construir_vertical(p['ticker'],p['venc'],p.get('tipo','call'),p['strikes'],p['symbols'],quotes,c,instante)
            else:
                actuales=construir(p['ticker'],p['venc'],p['strikes'],p['symbols'],quotes,c,instante,p.get('tipo','call'))
            return next((x for x in actuales if x['sentido']==p['sentido']),None)
        # Primero comprobar que la oportunidad siga existiendo. Consultar los
        # contratos de cada pata antes de esta cuenta multiplicaba los GET de
        # paquetes cuyo precio ejecutable ya habia consumido toda la ventaja.
        actual=valorar()
        if not actual:return None
        hilos=c['cfg'].get('hilos_datos',1)
        if type(hilos) is not int or hilos<1:
            raise ValueError('Cantidad de hilos de datos invalida')
        trabajadores=min(hilos,len(p['symbols']))
        def consultar_contrato(symbol):
            return api.request('/v2/options/contracts/'+symbol)
        if trabajadores>1:
            # Solo GET independientes: validar y enviar la orden permanece en
            # el hilo del journal. map conserva el orden original de las patas.
            with ThreadPoolExecutor(max_workers=trabajadores) as pool:
                contratos=list(pool.map(consultar_contrato,p['symbols']))
        else:
            contratos=map(consultar_contrato,p['symbols'])
        oi_sin_verificar=[]
        for s,k,contract in zip(p['symbols'],p['strikes'],contratos):
            if (contract.get('symbol')!=s or not contract.get('tradable') or contract.get('status')!='active'
                    or contract.get('type')!=p.get('tipo','call') or contract.get('expiration_date')!=p['venc']
                    or contract.get('underlying_symbol')!=p['ticker'] or numero(contract['strike_price'])!=numero(k)
                    or numero(contract.get('size',0))!=100):raise ValueError('Contrato butterfly invalido/no estandar')
            verificado=validar_open_interest(contract,now,c['min_oi'],permitir_desconocido=not c['cfg'].get('oi_obligatorio',True))
            if not verificado:oi_sin_verificar.append(s)
        # La consulta de metadatos tambien tarda: conservar la comprobacion de
        # antiguedad y coherencia de precios al terminar, antes de abrir.
        actual=valorar()
        if actual and _es_modelo(p):
            actual.update(oi_verificado=not oi_sin_verificar,oi_sin_verificar=oi_sin_verificar)
        return actual
    # Las quotes pueden cambiar mientras se completa la consulta al proveedor.
    now=datetime.now(timezone.utc)
    signs=[-n for n in p['signos']];times=[]
    for q,n in zip(quotes,signs):
        if c['cfg'].get('filtros_salida'):
            validar_quote(q,now,c['cfg'],cantidad*abs(n),comprar=n>0,temporal=temporal,riesgo=riesgo)
        if not 0<=edad(q['t'],now)<=c['edad'] or not 0<numero(q['bp'])<=numero(q['ap']):raise ValueError('Quote de cierre invalida/antigua')
        times.append(datetime.fromisoformat(q['t'].replace('Z','+00:00')))
    if (max(times)-min(times)).total_seconds()>c['desfase']:raise ValueError('Cierre con quotes desfasadas')
    debito=sum((numero(q['ap'] if n>0 else q['bp'])*n for q,n in zip(quotes,signs)),Decimal(0))
    prof=min(int(numero(q['as'] if n>0 else q['bs'])/abs(n)) for q,n in zip(quotes,signs))
    if detalle:return debito,prof,json.dumps([t.isoformat() for t in times])
    return debito,prof


def _revisar_cierre_pendiente(api,libro,p,e,c,feed,now,enviar_ordenes):
    """Cancelar un cierre de riesgo obsoleto; nunca reenviar en esta revisión."""
    pendientes=[r for r in libro.ordenes() if r['paquete']==p['id'] and r['clase']=='cierre'
                and json.loads(r['respuesta']).get('status') not in TERMINALES]
    if not pendientes:return None
    if len(pendientes)!=1:return dict(estado='cierres_pendientes_requieren_revision')
    row=pendientes[0];respuesta=json.loads(row['respuesta']);order=json.loads(row['payload'])
    if respuesta.get('status') in ('pending_cancel','pending_replace'):
        return dict(estado='cancelacion_cierre_paquete_pendiente')
    plazo=float(c['cfg'].get('reevaluar_cierres_segundos',30))
    if not math.isfinite(plazo) or plazo<0:raise ValueError('Plazo de revision de cierres invalido')
    creado=respuesta.get('created_at') or respuesta.get('submitted_at') or respuesta.get('_intento_creado_utc')
    if not plazo or not creado or not 0<=edad(creado,now) or edad(creado,now)<plazo:return None
    from plazos_opciones import debe_cerrar
    temporal=debe_cerrar(p['venc'],c['cfg'],now)
    debito,prof=cotizar(api,p,feed,c,now,False,temporal=temporal,cantidad=1,riesgo=True)
    politica=_politica(p,c);contratos=sum(abs(n) for n in p['signos'])
    pnl=e['cash_posicion']-debito*100*e['neto']-e['costos_posicion']-politica['comision_contrato']*contratos*e['neto']
    riesgo=temporal or (stop_paquetes_activo(c['cfg']) and politica['stop_usd']>0 and pnl<=-politica['stop_usd']*e['neto'])
    limite=_redondear(debito,politica['tick_precio'],ROUND_CEILING)
    if limite==0:limite=politica['tick_precio']
    if not riesgo or limite<=numero(order['limit_price']):return None
    out=dict(estado='propuesta_cancelar_cierre_paquete',motivo='Cierre de riesgo por debajo del precio ejecutable actual',
             limite_anterior=order['limit_price'],limite_actual=str(limite),enviado=False)
    if not enviar_ordenes:return out
    actual=api.request('/v2/orders:by_client_order_id',{'client_order_id':row['cid']})
    libro.actualizar(row['cid'],actual)
    if actual.get('status') in TERMINALES:
        out['estado']='cierre_terminal_revisar_posicion';return out
    if not actual.get('id') or actual.get('status') in ('pending_cancel','pending_replace'):
        out['estado']='cancelacion_cierre_paquete_pendiente';return out
    libro.actualizar(row['cid'],dict(actual,status='pending_cancel'))
    try:api.request('/v2/orders/'+actual['id'],method='DELETE')
    except HTTPError as exc:
        if exc.code!=422:raise
    final=api.request('/v2/orders:by_client_order_id',{'client_order_id':row['cid']})
    libro.actualizar(row['cid'],final)
    out.update(enviado=True,estado_broker=final.get('status'),
        estado='cierre_cancelado_revisar_posicion' if final.get('status')=='canceled' else
               'cierre_terminal_revisar_posicion' if final.get('status') in TERMINALES else 'cancelacion_cierre_paquete_pendiente')
    return out


def supervisar(api,reg,cfg,feed,enviar_ordenes=False,detenido=False):
    c=configuracion(cfg);libro=Libro(reg);now=datetime.now(timezone.utc)
    estado=reconciliar(api,libro,c['comision']);paquetes=libro.paquetes();out=[]
    if not estado:return out
    con_posicion=any(e['neto']>0 for e in estado.values())
    reales={p['symbol']:numero(p['qty']) for p in api.request('/v2/positions')} if con_posicion else {}
    esperado={}
    for key,e in estado.items():
        if e['neto']>0:
            for s,n in zip(paquetes[key]['symbols'],paquetes[key]['signos']):esperado[s]=esperado.get(s,Decimal(0))+e['neto']*n
    mercado=api.request('/v2/clock')['is_open'] if con_posicion else False
    for key,e in estado.items():
        p=paquetes[key];politica=_politica(p,c)
        item=dict(paquete=key,neto=e['neto'],estado='vigilando',**clasificar(p));out.append(item)
        if e['error'] or e['pendiente']:
            confirmar_stop(reg,'paquete:'+key,'','',cfg,activo=False)
            item['estado']=e['error'] or 'orden_pendiente'
            if not e['error'] and e['neto']>0 and mercado and not detenido:
                try:
                    revision=_revisar_cierre_pendiente(api,libro,p,e,c,feed,now,enviar_ordenes)
                    if revision:item.update(revision)
                except (ValueError,KeyError,ArithmeticError,HTTPError,TimeoutError,ConnectionError,OSError) as exc:
                    item.update(estado='revision_cierre_paquete_bloqueada',motivo=str(exc))
            continue
        if e['neto']==0:
            confirmar_stop(reg,'paquete:'+key,'','',cfg,activo=False)
            item.update(estado='sin_posicion',pnl_realizado_usd=str(e['cash_total']-e['costos_total']));continue
        if any(reales.get(s,0)!=esperado.get(s,0) for s in p['symbols']):
            item['estado']='bloqueado_asignacion_o_posicion_ajena';continue
        if not mercado or detenido:
            item['estado']='mercado_cerrado' if not mercado else 'detenido';continue
        try:
            from plazos_opciones import debe_cerrar
            temporal=debe_cerrar(p['venc'],cfg,now)
            debito,prof,quote_id=cotizar(api,p,feed,c,now,False,temporal=temporal,cantidad=1,detalle=True,riesgo=True)
            n_contratos=sum(abs(n) for n in p['signos'])
            pnl=e['cash_posicion']-debito*100*e['neto']-e['costos_posicion']-politica['comision_contrato']*n_contratos*e['neto']
            item['pnl_liquidacion_usd']=str(pnl)
            item['pnl_ciclo_liquidado_usd']=str(e['cash']-debito*100*e['neto']-e['costos']-politica['comision_contrato']*n_contratos*e['neto'])
            stop_activo=stop_paquetes_activo(cfg) and politica['stop_usd']>0
            item['cierre_por_perdida_activo']=stop_activo
            item.update(stop_usd_por_unidad=str(politica['stop_usd']),take_profit_usd_por_unidad=str(politica['take_profit_usd']))
            motivo='cierre_temporal' if temporal else ('stop_paquete' if stop_activo and pnl<=-politica['stop_usd']*e['neto'] else ('beneficio_neto' if pnl>0 and pnl>=politica['take_profit_usd']*e['neto'] else ''))
            generacion=json.dumps([str(e['neto']),str(e['cash']),
                [r['cid'] for r in libro.ordenes() if r['paquete']==key and r['clase']=='apertura']])
            emergencia=(motivo=='stop_paquete' and pnl<=-politica['stop_usd']*e['neto']*
                        (1+numero(cfg.get('stop_emergencia_pct',.10))))
            confirmado,cuenta_confirmaciones=confirmar_stop(reg,'paquete:'+key,generacion,quote_id,cfg,
                activo=motivo=='stop_paquete',emergencia=emergencia)
            if motivo=='stop_paquete' and not confirmado:
                item.update(estado='stop_pendiente_confirmacion',confirmaciones=cuenta_confirmaciones,
                            confirmaciones_necesarias=cfg.get('confirmaciones_stop',1))
                continue
            if not motivo:continue
            if motivo=='beneficio_neto':
                # Para tomar beneficio se conserva toda la calidad estricta.
                # La recotizacion puede mover el precio: el PnL se revalida abajo.
                debito,prof,quote_id=cotizar(api,p,feed,c,datetime.now(timezone.utc),False,
                    temporal=temporal,cantidad=e['neto'],detalle=True,riesgo=False)
            cantidad=e['neto']
            if motivo in ('stop_paquete','cierre_temporal') and cfg.get('salida_riesgo_parcial',False):
                cantidad=min(cantidad,prof)
            if cantidad<1 or prof<cantidad:raise ValueError('Profundidad insuficiente para cerrar paquete completo')
            # Cierre completo, precio maximo al centavo hacia arriba; costo incluido al decidir take profit.
            limite=_redondear(debito,politica['tick_precio'],ROUND_CEILING)
            if limite==0:limite=politica['tick_precio']
            pnl_lim=e['cash_posicion']-limite*100*e['neto']-e['costos_posicion']-politica['comision_contrato']*n_contratos*e['neto']
            if motivo=='beneficio_neto' and (pnl_lim<=0 or pnl_lim<politica['take_profit_usd']*e['neto']):continue
            prev=[r for r in libro.ordenes() if r['paquete']==key and r['clase']=='cierre']
            if any(json.loads(r['respuesta']).get('status')=='rejected' for r in prev):raise ValueError('Cierre rechazado: requiere revision')
            cid='fer-bfc-'+hashlib.sha256((key+str(len(prev))).encode()).hexdigest()[:28]
            order=payload(p,cantidad,limite,'cierre',cid)
            item.update(estado=motivo,motivo_cierre=motivo,orden=order,enviado=False,
                        cantidad_total=e['neto'],cantidad_cierre=cantidad,remanente_previsto=e['neto']-cantidad)
            if enviar_ordenes:
                resp=enviar(api,libro,dict(p,motivo_cierre=motivo),order,'cierre',now);item.update(enviado=True,estado=resp['status'])
        except (ValueError,KeyError,ArithmeticError,HTTPError) as exc:
            confirmar_stop(reg,'paquete:'+key,'','',cfg,activo=False)
            item.update(estado='cierre_bloqueado',motivo=str(exc))
    return out


def reevaluar_pendientes(api,reg,senales,cfg,feed,enviar_ordenes=False,detenido=False):
    """Retira aperturas propias obsoletas sin fills; nunca envia su reemplazo."""
    plazo=cfg.get('reevaluar_pendientes_segundos')
    if not plazo or detenido:return []
    plazo=float(plazo)
    max_espera=float(cfg.get('max_espera_paquete_segundos',120))
    if not math.isfinite(plazo) or plazo<0 or not math.isfinite(max_espera) or max_espera<0:
        raise ValueError('Plazo de revision de aperturas invalido')
    libro=Libro(reg);paquetes=libro.paquetes();modelos={f['contrato']:f for f in senales}
    c=configuracion(cfg);out=[];now=datetime.now(timezone.utc);comunes={}
    def fila_propietaria(symbol,modelo):
        f=modelos.get(symbol)
        if not f:return None
        if f.get('modelo_precio')==modelo:return f
        alternativa=f.get('modelos_por_precio',{}).get(modelo)
        return dict(f,**dict(alternativa,modelo_precio=modelo)) if alternativa else None
    def con_fills(r):
        return numero(r.get('filled_qty') or 0)>0 or any(numero(l.get('filled_qty') or 0)>0 for l in r.get('legs') or [])
    for r in libro.ordenes():
        p=paquetes[r['paquete']];resp=json.loads(r['respuesta']);o=json.loads(r['payload'])
        if (r['clase']!='apertura' or not resp.get('id') or
            resp.get('status') in TERMINALES|{'pending_cancel','pending_replace'} or con_fills(resp)):continue
        try:
            creado=resp.get('created_at') or resp.get('submitted_at') or resp.get('_intento_creado_utc')
            if not creado or not 0<=edad(creado,now) or edad(creado,now)<plazo:continue
            antiguedad=edad(creado,now)
            agotada=max_espera>0 and antiguedad>=max_espera
            es_modelo=_es_modelo(p)
            fs=[fila_propietaria(s,p['modelo_precio']) for s in p['symbols']] if es_modelo else []
            usa_comun=(p.get('referencia_calibracion') or {}).get('modelo_vol') in ('smile_excluye_paquete','heston_excluye_paquete')
            if not agotada and es_modelo:
                if not usa_comun and any(not f or not f.get('modelo_confiable') for f in fs):
                    out.append(dict(paquete=p['id'],estado='revision_paquete_bloqueada',
                        modelo_precio=p['modelo_precio'],motivo='Sin referencia actual confiable del modelo propietario del paquete'))
                    continue
                if not usa_comun and any(not 0<=edad(f['modelo_cotizacion_mas_antigua'],now)<=cfg.get('max_edad_modelo_segundos',1200) for f in fs):continue
            try:
                if agotada:
                    motivo=f'Espera maxima sin fills agotada ({antiguedad:.0f}s >= {max_espera:g}s)'
                    actual_p=None
                elif not es_modelo:
                    actual_p=p
                elif usa_comun:
                    modelo_propietario=p['modelo_precio']
                    if modelo_propietario not in comunes:
                        import pandas as pd
                        from referencia_paquetes import ReferenciasPaquetesBS
                        ruta=Path(cfg.get('csv_snapshot',''))
                        if not ruta.is_file():raise ValueError('Sin snapshot actual para recalibrar paquete pendiente')
                        comunes[modelo_propietario]=ReferenciasPaquetesBS(pd.read_csv(ruta).to_dict('records'),dict(cfg,modelo_precio=modelo_propietario),now)
                    ref=comunes[modelo_propietario].valuar(p['symbols'])
                    anteriores=p.get('margenes_modelo',[0]*len(fs))
                    ref['margenes_modelo']=[str(max(_margen_fila_modelo(f) if f else Decimal(0),numero(a),numero(m)))
                        for f,a,m in zip(fs,anteriores,ref['margenes_modelo'])]
                    actual_p=dict(p,**ref)
                else:
                    referencias=[_referencia_modelo(f) for f in fs]
                    if any(ref!=referencias[0] for ref in referencias):raise ValueError('referencias de calibracion distintas')
                    anterior_ref=p.get('referencia_calibracion') or {}
                    if any(anterior_ref.get(k)!=referencias[0].get(k) for k in ('modelo_vol','version_modelo','grupo_validacion')):
                        raise ValueError('referencia de calibracion cambio; cancelar antes de recalibrar entrada')
                    if referencias[0]['modelo_vol'] and any('margen_modelo_precio' not in f for f in fs):
                        raise ValueError('incertidumbre del modelo ausente en una pata')
                    actual_p=dict(p,precios_bs=[str(f['arbol']) for f in fs],referencia_calibracion=referencias[0],
                        margenes_modelo=[str(_margen_fila_modelo(f)) for f in fs],
                        modelo_timestamp=min(f['modelo_cotizacion_mas_antigua'] for f in fs))
                if actual_p is not None:
                    actual=cotizar(api,actual_p,feed,c,now,True)
                    if actual is None:motivo='el paquete ya no conserva ventaja neta '+(_etiqueta_modelo(p) if es_modelo else 'de payoff')
                    elif _redondear(numero(actual['debito_ejecutable']),numero(c['tick']),ROUND_CEILING)>numero(o['limit_price']):motivo='limite del paquete por debajo del precio ejecutable actual'
                    elif actual['paquetes_profundidad']<int(o['qty']):motivo='cantidad pendiente superior a la profundidad actual'
                    else:continue
            except ValueError as exc:motivo='el paquete ya no pasa la validacion actual: '+str(exc)
            item=dict(paquete=p['id'],symbols=p['symbols'],estado='propuesta_cancelar_paquete',motivo=motivo,
                modelo_precio=p['modelo_precio'] if es_modelo else 'payoff',antiguedad_segundos=round(antiguedad,3),
                limite_anterior=o['limit_price'],cantidad_anterior=o['qty'])
            out.append(item)
            if not enviar_ordenes:continue
            ultima=api.request('/v2/orders/'+resp['id'],{'nested':'true'})
            libro.actualizar(r['cid'],ultima)
            if ultima.get('id')!=resp['id'] or not ultima.get('status'):
                raise ValueError('Estado de apertura incompleto antes de cancelar; requiere reconciliacion')
            if ultima.get('status') in TERMINALES or con_fills(ultima):
                item['estado']='conservado_por_cambio_de_estado';continue
            if ultima.get('status') in ('pending_cancel','pending_replace'):
                item['estado']='cancelacion_paquete_pendiente';continue
            libro.actualizar(r['cid'],dict(ultima,status='pending_cancel',_cancelacion_apertura_revisar=True))
            try:api.request('/v2/orders/'+ultima['id'],method='DELETE')
            except HTTPError as exc:
                if exc.code!=422:raise
            final=api.request('/v2/orders/'+ultima['id'],{'nested':'true'})
            libro.actualizar(r['cid'],final)
            item.update(estado='paquete_ejecutado_durante_cancelacion' if con_fills(final) else
                        'paquete_cancelado_para_reevaluar' if final.get('status')=='canceled' else 'cancelacion_paquete_pendiente',estado_broker=final.get('status'))
        except (ValueError,KeyError,ArithmeticError,HTTPError,TimeoutError,ConnectionError,OSError) as exc:
            out.append(dict(paquete=p['id'],estado='revision_paquete_bloqueada',motivo=str(exc)))
    return out


def tickers_hedge_incierto(reg):
    """Reservas anteriores al POST y ajustes no terminales: bloqueo por ticker."""
    existe=reg.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hedge_ordenes'").fetchone()
    if not existe:return set()
    bloqueados=set()
    for r in reg.db.execute('SELECT payload,respuesta FROM hedge_ordenes WHERE cuenta=?',(reg.account,)):
        p=json.loads(r['payload']);respuesta=json.loads(r['respuesta'] or '{}')
        if respuesta.get('status') not in TERMINALES:
            if not p.get('symbol'):raise ValueError('Hedge incierto sin ticker; requiere conciliacion')
            bloqueados.add(p['symbol'])
    return bloqueados


def abrir(api,reg,candidatas,cfg,feed,presupuesto,max_trades,enviar_ordenes=False,detenido=False,revisar=None):
    import paper_bot as bot
    import freno_riesgo
    c=configuracion(cfg);libro=Libro(reg);now=datetime.now(timezone.utc);out=[]
    if detenido or bot.STOP.exists() or not candidatas:return out
    cfg_guard=dict(cfg)
    if revisar:revisar()
    try:hedges_inciertos=tickers_hedge_incierto(reg)
    except (ValueError,KeyError) as exc:return [dict(estado='bloqueado_verificacion_hedge',motivo=str(exc))]
    cuenta=api.request('/v2/account')
    if (int(cuenta.get('options_trading_level') or 0)<3 or cuenta.get('status')!='ACTIVE'
            or any(cuenta.get(k) for k in ('trading_blocked','account_blocked','trade_suspended_by_user'))):
        return [dict(estado='bloqueado_cuenta_o_nivel_3')]
    if not api.request('/v2/clock')['is_open']:return [dict(estado='mercado_cerrado')]
    status=reconciliar(api,libro,c['comision'])
    if revisar:revisar()
    if any(e['error'] for e in status.values()):return [dict(estado='bloqueado_reconciliacion')]
    anteriores=libro.paquetes();orders=libro.ordenes()
    pending_uncertain=any(not json.loads(o['respuesta']).get('status') for o in orders)
    if pending_uncertain:return [dict(estado='bloqueado_post_incierto')]
    activos={k for k,e in status.items() if e['neto'] or e['pendiente']}
    # Reserva ancho completo + costos por paquete, aun cuando el payoff ideal sea positivo.
    reservado=sum((numero(anteriores[k]['reserva_usd']) for k in activos),Decimal(0))
    reales=api.request('/v2/positions')
    esperados={}
    for k in activos:
        e=status[k]
        for s,n in zip(anteriores[k]['symbols'],anteriores[k]['signos']):
            esperados[s]=esperados.get(s,Decimal(0))+e['neto']*n
    posiciones={p['symbol']:numero(p['qty']) for p in reales}
    discrepancias=[dict(contrato=s,cantidad_esperada=str(n),cantidad_broker=str(posiciones.get(s,Decimal(0))))
                   for s,n in esperados.items() if posiciones.get(s,Decimal(0))!=n]
    if discrepancias:
        return [dict(estado='bloqueado_asignacion_o_posicion_ajena',discrepancias=discrepancias)]
    try:abiertos=consultar_ordenes_abiertas(api)
    except ValueError as exc:return [dict(estado='bloqueado_verificacion_ordenes',motivo=str(exc))]
    if revisar:revisar()
    if len(abiertos)>=500:return [dict(estado='bloqueado_paginacion_ordenes')]
    # Una cancelacion necesita una pasada posterior de conciliacion/posiciones.
    # Esta pasada consume la marca, pero sus contratos esperan a la siguiente
    # invocacion de abrir; el resto del universo puede seguir operando.
    revision_cancelaciones=set()
    for row in orders:
        respuesta=json.loads(row['respuesta'])
        if row['clase']!='apertura' or not respuesta.get('_cancelacion_apertura_revisar'):continue
        if respuesta.get('status') not in TERMINALES:continue
        paquete=anteriores[row['paquete']]
        revision_cancelaciones.update(paquete['symbols'])
        if (any(posiciones.get(s,Decimal(0)) for s in paquete['symbols'])
                or any(o.get('client_order_id')==row['cid'] for o in abiertos)):
            continue
        libro.actualizar(row['cid'],dict(respuesta,_cancelacion_apertura_revisar=False))
    ocupados={p['symbol'] for p in reales}|simbolos_ordenes(abiertos)
    for k in activos:ocupados.update(anteriores[k]['symbols'])
    reserva_individual_preview=Decimal(0);operaciones_individual_preview=0
    if not enviar_ordenes:
        reserva_individual_preview=numero(cfg.get('reserva_individual_preview_usd',0))
        operaciones_individual_preview=cfg.get('operaciones_individual_preview',0)
        if (reserva_individual_preview<0 or type(operaciones_individual_preview) is not int
                or operaciones_individual_preview<0):
            raise ValueError('Reservas de vista previa individuales invalidas')
        ocupados.update(cfg.get('simbolos_individual_preview') or [])
    # Los limites explicitos siguen contabilizando todos los intentos del dia;
    # un intento terminado no impide volver a operar ese contrato.
    dia=now.date().isoformat()
    intentos=[o for o in orders if o['dia']==dia and o['clase']=='apertura']
    riesgo_dia=sum((reserva_intento(anteriores[o['paquete']],o) for o in intentos),Decimal(0))
    singles_cost,singles_n=reg.consumo(dia)
    singles_cost+=reserva_individual_preview
    singles_n+=operaciones_individual_preview
    otros=reserva_individual_preview
    symbols_bf={s for k in activos for s in anteriores[k]['symbols']}
    from ventas_garantizadas import propias, OCC
    ventas_propias=propias(reg)
    for p in reales:
        if p.get('asset_class')=='us_option' and p['symbol'] not in symbols_bf:
            cantidad=numero(p['qty'])
            if cantidad<0:
                contrato=OCC.fullmatch(p['symbol'])
                if not contrato or ventas_propias.get(p['symbol'],0)!=-cantidad:
                    return [dict(estado='bloqueado_short_ajeno')]
                # Reconocer la venta propia no libera su garantia para otro paquete.
                otros+=numero(contrato[4])/1000*100*(-cantidad)
            else:
                otros+=abs(cantidad*numero(p['avg_entry_price'])*100)
    for o in abiertos:
        if o.get('order_class')=='mleg':
            if o.get('client_order_id') not in {r['cid'] for r in orders}:return [dict(estado='bloqueado_multileg_ajeno')]
        elif o.get('symbol') and o.get('side')=='buy' and o.get('position_intent')=='buy_to_open':
            otros+=max(numero(o['qty'])-numero(o.get('filled_qty') or 0),0)*numero(o['limit_price'])*100
    tope=Decimal('Infinity') if c['presupuesto'] is None else numero(c['presupuesto'])
    global_tope=Decimal('Infinity') if presupuesto is None else numero(presupuesto)
    disponible=min(tope-reservado,tope-riesgo_dia,
                   global_tope-reservado-otros,global_tope-singles_cost-riesgo_dia,
                   numero(cuenta.get('options_buying_power') or 0)-reserva_individual_preview)
    restantes=min(float('inf') if c['max_abiertas'] is None else c['max_abiertas']-len(activos),
                  float('inf') if max_trades is None else max_trades-singles_n-len(intentos))
    for p in ordenar_candidatas(candidatas):
        if revisar:revisar()
        registradas_antes=len(libro.ordenes())
        item=dict(paquete=p['id'],ticker=p['ticker'],estado='omitida',**clasificar(p),symbols=p['symbols'],
                  busqueda='modelo_'+p['modelo_precio'] if _es_modelo(p) else 'arbitraje_payoff',modelo_precio=p.get('modelo_precio','payoff'),
                  contrato_vendido=p.get('contrato_vendido'));out.append(item)
        try:
            if bot.STOP.exists():raise ValueError('Detención solicitada durante apertura de paquetes')
            if cfg.get('freno_riesgo_activo', False) and freno_riesgo.PAUSA.exists():
                raise ValueError('Aperturas pausadas por PAUSAR_ENTRADAS')
            if _es_modelo(p) and cfg.get('permitir_entradas_modelo', True) is False:
                raise ValueError('Entradas del modelo pausadas hasta validar señales y ejecución')
            if restantes<=0:raise ValueError('Cupo de paquetes/ordenes agotado')
            if any(s in revision_cancelaciones for s in p['symbols']):
                raise ValueError('Conciliacion posterior a cancelacion: esperar otra revision antes de abrir estos contratos')
            if p['ticker'] in hedges_inciertos:raise ValueError('Hedge del ticker pendiente de finalizar o reconciliar')
            if p['id'] in activos or any(s in ocupados for s in p['symbols']):raise ValueError('Contrato/paquete con posicion u orden abierta')
            validar_reentrada(reg,p['symbols'],cfg,datetime.now(timezone.utc))
            # El ancho y los ratios no cambian al recotizar. Si esta garantia
            # minima ya excede los fondos, ninguna consulta de precio lo habilita.
            minimo_unitario=numero(p['ancho'])*100+numero(c['comision'])*sum(abs(n) for n in p['signos'])*2
            if p['id'] in anteriores:
                anterior=anteriores[p['id']]
                minimo_unitario=max(minimo_unitario,numero(anterior['reserva_usd'])/max(numero(anterior.get('qty',1)),Decimal(1)))
            item.update(presupuesto_disponible_usd=str(max(disponible,0)),
                        reserva_minima_paquete_usd=str(minimo_unitario),
                        reserva_otras_posiciones_usd=str(otros))
            if max(disponible,0)<minimo_unitario:
                raise ValueError(f'Presupuesto insuficiente: disponible USD {max(disponible,0):.2f}; '
                                 f'reserva minima del paquete USD {minimo_unitario:.2f}; '
                                 f'otras posiciones/ordenes reservan USD {otros:.2f}')
            actual=cotizar(api,p,feed,c,datetime.now(timezone.utc),True)
            if revisar:revisar()
            if not actual:raise ValueError('La inconsistencia desaparecio al recotizar')
            unit=max(numero(actual['ancho'])*100+numero(c['comision'])*sum(abs(n) for n in actual['signos'])*2,
                     numero(actual.get('perdida_maxima_usd',0)))
            if p['id'] in anteriores:
                anterior=anteriores[p['id']]
                unit=max(unit,numero(anterior['reserva_usd'])/max(numero(anterior.get('qty',1)),Decimal(1)))
            qty=min(actual['paquetes_profundidad'],int(max(disponible,0)/unit))
            if c['paquetes'] is not None:qty=min(qty,c['paquetes'])
            if qty<1:
                item.update(reserva_minima_paquete_usd=str(unit),
                            paquetes_profundidad=actual['paquetes_profundidad'])
                raise ValueError(f'Presupuesto/profundidad insuficiente: disponible USD {max(disponible,0):.2f}; '
                                 f'reserva por unidad USD {unit:.2f}; profundidad {actual["paquetes_profundidad"]}')
            if qty>actual['profundidad_salida']:raise ValueError('Cantidad superior a profundidad de salida completa')
            actual.update(reserva_usd=str(unit*qty),qty=qty,feed=feed,
                          evidencia='simulacion_indicative' if feed=='indicative' else 'quotes_opra_sin_garantia_de_fill')
            cid='fer-bfo-'+uuid4().hex
            order=payload(actual,qty,actual['limite'],'apertura',cid)
            guard=None
            perdida_maxima=freno_riesgo.perdida_maxima_paquete(actual['strikes'], actual['signos'],
                actual.get('tipo', 'call'), actual['limite'], qty, c['comision'])
            if cfg.get('freno_riesgo_activo', False):
                guard=freno_riesgo.validar_apertura(api,reg,cfg_guard,feed,perdida_maxima,
                    simbolos=actual['symbols'],ticker=actual['ticker'],ahora=datetime.now(timezone.utc),
                    p_breakeven=actual.get('pbe_neto_nominal'))
                if not 0 <= edad(actual['quote_timestamp'], datetime.now(timezone.utc)) <= max(0, c['edad']-c['desfase']):
                    raise ValueError('Quote de paquete antigua después de verificar el freno de riesgo')
            item.update(estado='vista_previa',orden=order,piso_neto_usd=actual['piso_neto_usd'],evidencia=actual['evidencia'],
                        garantia_reservada_usd=str(unit*qty),valor_bs=actual.get('valor_bs'),ventaja_bs_usd=actual.get('ventaja_bs_usd'),
                        valor_modelo=actual.get('valor_modelo'),ventaja_modelo_usd=actual.get('ventaja_modelo_usd'),
                        margen_modelo_usd=actual.get('margen_modelo_usd'),perdida_liquidacion_inicial_usd=actual.get('perdida_liquidacion_inicial_usd'),
                        holgura_entrada_usd=actual.get('holgura_entrada_usd'),techo_economico_entrada=actual.get('techo_economico_entrada'),
                        holgura_stop_usd=actual.get('holgura_stop_usd'),profundidad_salida=actual.get('profundidad_salida'),
                        oi_verificado=actual.get('oi_verificado'),oi_sin_verificar=actual.get('oi_sin_verificar',[]),
                        freno_riesgo=guard,perdida_maxima_usd=str(perdida_maxima))
            if enviar_ordenes:
                if not api.request('/v2/clock')['is_open']:raise ValueError('Mercado cerrado antes del POST')
                if bot.STOP.exists() or (cfg.get('freno_riesgo_activo', False) and freno_riesgo.PAUSA.exists()):
                    raise ValueError('Aperturas pausadas antes del POST')
                resp=enviar(api,libro,actual,order,'apertura',now,cfg=cfg)
                item.update(estado=resp['status'],enviado=True)
            elif cfg.get('freno_riesgo_activo', False):
                cfg_guard['riesgo_reservado_preview_usd']=str(numero(cfg_guard.get('riesgo_reservado_preview_usd',0))+perdida_maxima)
                reservas=dict(cfg_guard.get('riesgo_reservado_ticker_preview_usd',{}))
                reservas[p['ticker']]=str(numero(reservas.get(p['ticker'],0))+perdida_maxima)
                cfg_guard['riesgo_reservado_ticker_preview_usd']=reservas
            ocupados.update(p['symbols']);disponible-=unit*qty;restantes-=1
        except (ValueError,KeyError,ArithmeticError,HTTPError) as exc:
            item.update(motivo=str(exc))
            # Tras intento fallido registrado se deja de abrir en este ciclo.
            posteriores=libro.ordenes()
            if len(posteriores)>registradas_antes:
                respuesta=json.loads(posteriores[-1]['respuesta'] or '{}')
                item['estado']=respuesta.get('status') if respuesta.get('status') in TERMINALES else 'pendiente_reconciliar'
                break
            item['estado']='omitida'
    return out

def reserva_intento(paquete,orden_registrada):
    """Garantia historica proporcional a la cantidad de cada intento."""
    unit=numero(paquete['reserva_usd'])/max(numero(paquete.get('qty',1)),Decimal(1))
    return unit*numero(json.loads(orden_registrada['payload'])['qty'])


def reserva_y_contratos(reg):
    """Reserva conservadora compartida con el ejecutor de opciones individuales."""
    libro=Libro(reg);paquetes=libro.paquetes();rows=libro.ordenes();net={};pending=set();ocupados=set()
    hoy=datetime.now(timezone.utc).date().isoformat();intentos=[]
    for row in rows:
        r=json.loads(row['respuesta']);key=row['paquete']
        q=numero(r.get('filled_qty') or 0)
        net[key]=net.get(key,Decimal(0))+q*(1 if row['clase']=='apertura' else -1)
        if r.get('status') not in TERMINALES:pending.add(key)
        if row['clase']=='apertura' and row['dia']==hoy:intentos.append(row)
    activos={k for k,q in net.items() if q>0}|pending
    for k in activos:ocupados.update(paquetes[k]['symbols'])
    reserva=sum((numero(paquetes[k]['reserva_usd']) for k in activos),Decimal(0))
    dia=sum((reserva_intento(paquetes[r['paquete']],r) for r in intentos),Decimal(0))
    return max(reserva,dia),ocupados,len(intentos)
