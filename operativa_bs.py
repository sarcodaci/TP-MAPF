"""B&S europeo con smile cruzada por strike; no supone alpha ni ejercicio americano."""
from datetime import datetime, timezone
import numpy as np
import pandas as pd
from scipy.optimize import brentq
from simulaciones.modelos import precio_bs, griegas_bs
from plazos_opciones import cierre_vencimiento, permite_entrada


def _forward(g, spot, r, T, cfg):
    """El forward usa exclusivamente el conjunto de entrenamiento recibido."""
    rango=g.strike.between(spot*cfg.get('moneyness_min',.7),spot*cfg.get('moneyness_max',1.35))
    calls=g[(g.option_type=='call') & rango].groupby('strike')['mid'].median()
    puts=g[(g.option_type=='put') & rango].groupby('strike')['mid'].median()
    ks=sorted(set(calls.index)&set(puts.index))
    if len(ks)<3:
        return float(spot*np.exp(r*T)), 'spot_tasa_sin_dividendos_no_observados'
    fs=np.array([k+(calls[k]-puts[k])*np.exp(r*T) for k in ks])
    pesos=np.exp(-np.square(np.log(np.array(ks)/spot))/.02)
    orden=np.argsort(fs)
    F=float(fs[orden][np.searchsorted(np.cumsum(pesos[orden])/pesos.sum(),.5)])
    return F,'paridad_call_put_mediana_entrenamiento'


def _ajustar(g, spot, r, T, cfg, revisar=None):
    """Ajuste suave vega-ponderado, sin usar contratos del grupo retenido."""
    F,fuente=_forward(g,spot,r,T,cfg)
    m=dict(confiable=False,F=F,fuente_forward=fuente,sigma_atm=None,rmse_iv=None,
           x_min=None,x_max=None,puntos=0,coefs=None,timestamp=None)
    if not np.isfinite(F) or F<=0:return m
    otm=((g.option_type=='call')&(g.strike>=F))|((g.option_type=='put')&(g.strike<=F))
    rango=g.strike.between(spot*cfg.get('moneyness_min',.7),spot*cfg.get('moneyness_max',1.35))
    profundidad=g[['bid_size','ask_size']].min(axis=1)
    spread=(g.ask-g.bid)/g.mid
    # Los contratos descartados por OTM/liquidez nunca entran al ajuste. No
    # invertir su IV ni convertir toda la cadena (incluidas columnas ajenas al
    # modelo) a diccionarios en cada uno de los tres ajustes cruzados.
    ajuste=g.loc[otm&rango&(profundidad>=cfg.get('liq_prof_calib',2))&
        ((spread<=cfg.get('spread_max',.25))|((g.ask-g.bid)/spot<=cfg.get('spread_abs_max',.004))),
        ['strike','mid','option_type']].copy()
    ivs=[]
    for i,(K,mid,tipo) in enumerate(zip(ajuste.strike.to_numpy(),ajuste.mid.to_numpy(),ajuste.option_type.to_numpy())):
        if revisar and i%32==0:revisar()
        K=float(K);mid=float(mid)
        try:
            ivs.append(brentq(lambda s:precio_bs(spot,F,K,r,s,T,tipo)-mid,
                              cfg['iv_min'],cfg['iv_max'],xtol=1e-7))
        except (ValueError,OverflowError):ivs.append(np.nan)
    ajuste['iv']=ivs
    ajuste=ajuste[ajuste.iv.notna()]
    ajuste['x']=np.log(ajuste.strike/F)
    m['puntos']=len(ajuste)
    if len(ajuste)<cfg.get('min_pts_smile',5) or ajuste.x.max()-ajuste.x.min()<cfg.get('rango_x_min',.06):return m
    v=ajuste.iv.to_numpy()*np.sqrt(T)
    d1=(-ajuste.x.to_numpy()+v*v/2)/v
    vegas=F*np.exp(-r*T)*np.exp(-d1*d1/2)/np.sqrt(2*np.pi)*np.sqrt(T)
    coefs=np.polyfit(ajuste.x,ajuste.iv,min(2,len(ajuste)-1),w=np.sqrt(np.maximum(vegas,1e-8)))
    rmse=float(np.sqrt(np.mean(np.square(np.polyval(coefs,ajuste.x)-ajuste.iv))))
    matriz=np.vander(ajuste.x.to_numpy(),len(coefs))*np.sqrt(np.maximum(vegas,1e-8))[:,None]
    leverage=np.clip(np.einsum('ij,ji->i',matriz,np.linalg.pinv(matriz)),0,1)
    residuos_loo=(np.polyval(coefs,ajuste.x)-ajuste.iv)/np.maximum(1-leverage,1e-6)
    rmse_loo=float(np.sqrt(np.mean(np.square(residuos_loo))))
    sigma=float(np.clip(np.polyval(coefs,0),cfg['iv_min'],cfg['iv_max']))
    usados=g[rango]
    timestamp=min(pd.Timestamp(x) for c in ('quote_timestamp','underlying_timestamp') for x in usados[c]).isoformat()
    m.update(coefs=coefs,sigma_atm=sigma,rmse_iv=rmse,rmse_iv_loo=rmse_loo,x_min=float(ajuste.x.min()),x_max=float(ajuste.x.max()),
             timestamp=timestamp,confiable=bool(np.isfinite(sigma) and rmse<=cfg.get('bs_rmse_iv_max',.15)
                 and (fuente=='paridad_call_put_mediana_entrenamiento' or not cfg.get('bs_exigir_forward_observado',True))))
    return m


def _evaluar(f, m, spot, r, T, cfg):
    if not m['confiable']:return dict(precio=0.,delta=0.,sigma=None,x=0.,soporte=False)
    x=float(np.log(float(f['strike'])/m['F']))
    sigma=float(np.clip(np.polyval(m['coefs'],x),cfg['iv_min'],cfg['iv_max']))
    griegas=griegas_bs(spot,m['F'],float(f['strike']),r,sigma,T,f['option_type'])
    return dict(precio=griegas['precio'],delta=griegas['delta'],sigma=sigma,x=x,
                soporte=bool(m['x_min']<=x<=m['x_max']))


def calibrar(rows, cfg, destino, ahora=None, revisar=None):
    """Smile B&S con dos grupos alternados de strikes y margen monetario.

    Para cada contrato se excluyen del forward y del ajuste su strike completo
    (call y put) y los otros strikes de su grupo. La referencia sigue siendo
    contemporanea/europea: evita autoajuste directo, NO acredita alpha ni OOS
    temporal. La delta mantiene la sigma local fija. El margen empirico no es
    cota matematica ni cubre ejercicio, dividendos o riesgo de cola.
    """
    import ibt_mapf as base
    from politica_salida import limite_opcion
    ahora=ahora or datetime.now(timezone.utc)
    df=pd.DataFrame(rows)
    todas,diagnosticos,planes=[],[],[]
    factor=float(cfg.get('bs_margen_modelo_factor',1.))
    piso=float(cfg.get('bs_margen_modelo_min',.01))
    minimo_validacion=int(cfg.get('bs_min_puntos_validacion',4))
    base_error=cfg.get('bs_base_error_modelo','mid')
    if base_error not in ('mid','intervalo'):
        raise ValueError('Base de error B&S inválida; usar mid o intervalo')
    if cfg.get('bs_modelo_vol','smile_cruzada') not in ('smile_cruzada','smile_cruzada_por_strike'):
        raise ValueError('Modelo de volatilidad B&S no soportado; usar smile_cruzada')
    if not np.isfinite([factor,piso]).all() or factor<0 or piso<0 or minimo_validacion<2:
        raise ValueError('Parametros de incertidumbre B&S invalidos')
    for ticker in cfg['tickers']:
        if revisar:revisar()
        d=df[df.underlying==ticker].copy() if 'underlying' in df else pd.DataFrame()
        if d.empty:
            diagnosticos.append(dict(ticker=ticker,confiable=False,motivo='sin cotizaciones',modelo_precio='bs'));continue
        fecha=str(d.quote_date.iloc[0])[:10]
        r,fuente_r=base.tasa_libre_riesgo(fecha,cfg)
        spot=float(d.underlying_close.iloc[0])
        timestamp=min(pd.Timestamp(x) for c in ('quote_timestamp','underlying_timestamp') for x in d[c]).isoformat()
        filas_ticker,calidad=[],[]
        for venc,g in d.groupby('expiration_date'):
            if revisar:revisar()
            venc=str(venc)[:10]
            T=(cierre_vencimiento(venc,cfg,ahora)-ahora).total_seconds()/(365*86400)
            if T<=0:continue
            g=g.copy()
            g=g[np.isfinite(g[['strike','bid','ask']]).all(axis=1)&(g.strike>0)&(g.bid>0)&(g.ask>=g.bid)]
            if g.empty:continue
            g['mid']=(g.bid+g.ask)/2
            completo=_ajustar(g,spot,r,T,cfg,revisar)
            # Agrupar por strike impide filtrar el propio precio a traves de su par.
            grupos={k:i%2 for i,k in enumerate(sorted(g.strike.unique()))}
            g['grupo']=g.strike.map(grupos)
            modelos={i:_ajustar(g[g.grupo.ne(i)],spot,r,T,cfg,revisar) for i in (0,1)}
            registros=g.to_dict('records')
            evaluaciones=[_evaluar(f,modelos[f['grupo']],spot,r,T,cfg) for f in registros]
            validacion=[dict(strike=float(f['strike']),residuo_mid=e['precio']-float(f['mid']),
                residuo_intervalo=max(e['precio']-float(f['ask']),float(f['bid'])-e['precio'],0.))
                for f,e in zip(registros,evaluaciones) if e['soporte']]
            rmse_cv=float(np.sqrt(np.mean([v['residuo_mid']**2 for v in validacion]))) if validacion else None
            # Cada contrato usa solo su modelo retenido. Que el otro grupo sea
            # insuficiente no invalida un ajuste independiente que sí pasó calidad.
            fiable=bool(any(m['confiable'] for m in modelos.values()) and len(validacion)>=minimo_validacion)
            motivo='' if fiable else 'smile cruzada B&S insuficiente o RMSE de IV excesivo'
            if not fiable and cfg.get('bs_exigir_forward_observado',True) and any(
                    m['fuente_forward']!='paridad_call_put_mediana_entrenamiento' for m in modelos.values()):
                motivo='sin pares call-put suficientes para forward cruzado observado'
            calidad.append(dict(venc=venc,puntos=completo['puntos'],sigma_atm=completo['sigma_atm'],
                rmse_iv=completo['rmse_iv'],confiable=fiable,motivo=motivo,modelo_vol='smile_cruzada_por_strike',
                puntos_validacion=len(validacion),rmse_precio_cruzado=rmse_cv,
                puntos_grupo_0=modelos[0]['puntos'],puntos_grupo_1=modelos[1]['puntos'],
                grupos_confiables=sum(bool(m['confiable']) for m in modelos.values()),
                fuente_validacion='grupos_strikes_intercalados_contemporaneos_no_OOS_temporal'))
            for i,(f,e) in enumerate(zip(registros,evaluaciones)):
                if revisar and i%32==0:revisar()
                K=float(f['strike']);bid=float(f['bid']);ask=float(f['ask']);m=modelos[f['grupo']]
                errores=[v for v in validacion if v['strike']!=K]
                # Estar dentro de un spread amplio no convierte el error en cero.
                # El error al mid retenido incorpora esa imprecisión; sigue siendo
                # contemporáneo, nunca una probabilidad predictiva ni una cota.
                campo_error='residuo_mid' if base_error=='mid' else 'residuo_intervalo'
                error_modelo=float(np.sqrt(np.mean([v[campo_error]**2 for v in errores]))) if errores else None
                margen=max(piso,factor*error_modelo) if error_modelo is not None else piso
                fiable_fila=bool(fiable and m['confiable'])
                valida=bool(fiable_fila and e['soporte'] and len(errores)>=minimo_validacion)
                precio,delta=e['precio'],e['delta']
                sigma_atm=completo['sigma_atm']
                benchmark=precio_bs(spot,completo['F'],K,r,sigma_atm,T,f['option_type']) if completo['confiable'] else None
                spr=(ask-bid)/((ask+bid)/2);prof=min(float(f['bid_size']),float(f['ask_size']))
                volumen=float(f.get('daily_volume') or 0)
                observado=bool(pd.notna(f.get('daily_volume')) and np.isfinite(volumen))
                if not np.isfinite(volumen):volumen=0.
                ec=precio/ask-1;ev=bid/precio-1 if precio>0 else -1.
                ppind=f.get('ppind') if type(f.get('ppind')) is bool else None
                opciones_tick={'ppind':ppind} if cfg.get('usar_ticks_contrato') is True else {}
                limite_estimado=float(limite_opcion(ask,comprar=True,**opciones_tick))
                ventaja_ejecutable=(precio-limite_estimado-margen)*100-2*cfg.get('comision_opcion_contrato',.65)
                motivo_senal=''
                if not permite_entrada(venc,cfg,ahora):motivo_senal='fuera del rango de vencimientos o del horario de entrada'
                elif not fiable_fila:motivo_senal=motivo or 'grupo de calibracion insuficiente para este contrato'
                elif not valida:motivo_senal='strike fuera del rango cruzado o validacion insuficiente'
                elif prof<cfg.get('liq_prof_exec',5):motivo_senal='profundidad insuficiente'
                elif spr>min(cfg.get('liq_spread_exec',.2),cfg.get('spread_senal',.2)):motivo_senal='spread excesivo'
                elif cfg.get('liq_exigir_vol',True) and not observado and not cfg.get('volumen_desconocido_permitido'):motivo_senal='volumen del dia no disponible'
                elif cfg.get('liq_exigir_vol',True) and observado and volumen<cfg.get('liq_vol_exec',1):motivo_senal='volumen del dia insuficiente'
                paquete_evaluable=bool(permite_entrada(venc,cfg,ahora) and valida and prof>=cfg.get('liq_prof_exec',5) and
                    spr<=min(cfg.get('liq_spread_exec',.2),cfg.get('spread_senal',.2)))
                lado='MANTENER';evaluable=not motivo_senal
                if evaluable:
                    if precio-ask>margen+cfg['umbral_senal']*ask:
                        ventaja_neta=(precio-ask-margen)*100-2*cfg.get('comision_opcion_contrato',.65)
                        minimo=cfg.get('ganancia_min_entrada_usd')
                        if minimo is not None and ventaja_neta<minimo:motivo_senal='ventaja B&S insuficiente despues de costos estimados e incertidumbre'
                        else:lado='COMPRAR'
                    elif bid-precio>margen+cfg['umbral_senal']*precio:lado='VENDER'
                    else:motivo_senal='sin ventaja minima despues de incertidumbre del modelo'
                fila=dict(contrato=f['contract_symbol'],ticker=ticker,tipo=f['option_type'],strike=K,venc=venc,T=T,
                    bid=bid,ask=ask,arbol=precio,lado=lado,edge=ec if lado=='COMPRAR' else ev if lado=='VENDER' else 0.,
                    motivo_senal=motivo_senal or 'ventaja B&S cruzada supera incertidumbre estimada',evaluable_entrada=evaluable,evaluable_paquete=paquete_evaluable,
                    edge_compra=ec,edge_venta=ev,spread_rel=spr,profundidad=prof,volumen_dia=volumen,volumen_observado=observado,
                    viol_estatica=False,modelo_precio='bs',modelo_confiable=valida,modelo_fecha=fecha,
                    quote_timestamp=f['quote_timestamp'],source_feed=f['source_feed'],
                    ppind=ppind,ppind_fuente=f.get('ppind_fuente') if isinstance(f.get('ppind_fuente'),str) else None,
                    ppind_fecha=f.get('ppind_fecha') if isinstance(f.get('ppind_fecha'),str) else None,
                    modelo_cotizacion_mas_antigua=m['timestamp'] or timestamp,delta_ibt=delta,B_ibt=precio-delta*spot,
                    replica_ejercicio=False,spot_arbol=spot,margen_numerico=0.,sigma_referencia=e['sigma'],
                    sigma_atm_benchmark=sigma_atm,precio_atm_benchmark=benchmark,forward_atm_benchmark=completo['F'],
                    modelo_vol='smile_cruzada_por_strike',version_modelo='BS_smile_cruzada_v1',
                    modelo_version='BS_smile_cruzada_v1',
                    sigma_modelo=e['sigma'],grupo_validacion=int(f['grupo']),
                    fuente_sigma='ajuste_cuadratico_vega_otros_strikes',fuente_forward=m['fuente_forward'],fuente_tasa=fuente_r,
                    margen_modelo_precio=margen,margen_incertidumbre_precio=margen,rmse_precio_otros_strikes=error_modelo,
                    margen_modelo_factor=factor,margen_modelo_piso=piso,
                    limite_compra_estimado=limite_estimado,ventaja_compra_ejecutable_usd=ventaja_ejecutable,
                    minimo_ventaja_compra_usd=cfg.get('ganancia_min_entrada_usd'),
                    puntos_validacion_otros_strikes=len(errores),rmse_precio_cruzado=rmse_cv,
                    residuo_precio_cruzado=precio-float(f['mid']),
                    fuente_precio='BS_europeo_smile_suave_sin_strikes_del_grupo_evaluado',
                    fuente_margen_modelo=('RMSE_mid_cruzado_otros_strikes_mas_piso' if base_error=='mid' else 'RMSE_distancia_bid_ask_cruzada_otros_strikes_mas_piso'),
                    base_error_modelo=base_error,
                    convencion_delta='BS_sigma_por_strike_fija',aproximacion_ejercicio='europea_BS_smile_cruzada',
                    x=e['x'],x_min_cal=m['x_min'] or 0.,x_max_cal=m['x_max'] or 0.,F=m['F'],senal_generada_utc=ahora.isoformat())
                fila['modelos_por_precio']={'bs':{k:fila[k] for k in ('delta_ibt','B_ibt','replica_ejercicio','modelo_confiable')}}
                filas_ticker.append(fila)
        entradas=pd.DataFrame([f for f in filas_ticker if f['lado']=='COMPRAR'])
        plan=base.plan_operativo(entradas,ticker,cfg,fecha_ref=fecha)
        if not plan.empty:planes.append(plan)
        todas.extend(filas_ticker)
        pd.DataFrame(calidad).to_csv(destino/f'calidad_bs_{ticker}.csv',index=False)
        ok=sum(bool(c['confiable']) for c in calidad)
        diagnosticos.append(dict(ticker=ticker,confiable=bool(ok),motivo='' if ok else 'ningun vencimiento con smile cruzada B&S valida',modelo_precio='bs'))
        print(f'B&S {ticker}: {len(calidad)} vencimientos, {ok} calibrados, {len(filas_ticker)} contratos',flush=True)
    plan=base.aplicar_tope_cartera(pd.concat(planes,ignore_index=True),cfg) if planes else pd.DataFrame()
    por_contrato={f['contrato']:f for f in plan.to_dict('records')}
    for f in todas:
        p=por_contrato.get(f['contrato'],{})
        f.update(riesgo_aprobado=bool(p.get('operar',False)),cantidad_plan=int(p.get('contratos',0)),
            motivo_plan=p.get('motivo_no','venta mediante spread cubierto' if f['lado']=='VENDER' else 'sin entrada aprobada'),
            stop_loss_plan=p.get('stop_loss'),cerrar_antes_de=p.get('cerrar_antes_de'),politica_salida_plan=p.get('politica_salida'))
    plan.to_csv(destino/'plan_operativo.csv',index=False)
    pd.DataFrame(diagnosticos).to_csv(destino/'calibracion.csv',index=False)
    pd.DataFrame(todas).to_csv(destino/'senales.csv',index=False)
    return todas
