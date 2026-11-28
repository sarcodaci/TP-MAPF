"""Referencia común BS/Heston sin ningún strike del paquete evaluado."""
import math
import numpy as np
import pandas as pd
from operativa_bs import _ajustar, _evaluar
from simulaciones.modelos import griegas_bs
from plazos_opciones import cierre_vencimiento


class ReferenciasPaquetesBS:
    def __init__(self,rows,cfg,ahora,revisar=None):
        self.df=pd.DataFrame(rows)
        self.cfg,self.ahora,self.revisar=cfg,ahora,revisar
        self.modelos={};self.tasas={};self.ajustes=0
        self.modelo=cfg.get('modelo_precio','bs')
        if self.modelo=='heston':
            from operativa_heston import _ajustar as ajustar, _evaluar as evaluar
            self.ajustar,self.evaluar=ajustar,evaluar
        elif self.modelo=='bs':self.ajustar,self.evaluar=_ajustar,_evaluar
        else:raise ValueError('Modelo de referencia de paquetes no soportado')

    def valuar(self,symbols):
        d=self.df
        required={'contract_symbol','underlying','expiration_date','option_type','strike',
                  'bid','ask','bid_size','ask_size','underlying_close','quote_date',
                  'quote_timestamp','underlying_timestamp'}
        if not required.issubset(d.columns):raise ValueError('Snapshot insuficiente para referencia comun de paquete')
        patas=d[d.contract_symbol.isin(symbols)].set_index('contract_symbol')
        if len(patas)!=len(symbols) or not patas.index.is_unique:
            raise ValueError('Patas ausentes o duplicadas en snapshot de recalibracion')
        patas=patas.loc[symbols]
        if any(patas[c].nunique()!=1 for c in ('underlying','expiration_date','option_type','quote_date','underlying_close')):
            raise ValueError('Patas sin contexto comun de valuacion')
        ticker=patas.underlying.iloc[0];venc=str(patas.expiration_date.iloc[0])[:10]
        strikes=tuple(sorted(set(map(float,patas.strike))))
        key=(ticker,venc,strikes)
        if key not in self.modelos:
            if self.revisar:self.revisar()
            g=d[(d.underlying==ticker)&(d.expiration_date.astype(str).str[:10]==venc)&~d.strike.isin(strikes)].copy()
            g=g[np.isfinite(g[['strike','bid','ask']]).all(axis=1)&(g.strike>0)&(g.bid>0)&(g.ask>=g.bid)]
            if g.empty:raise ValueError('Sin strikes externos para recalibrar paquete')
            g['mid']=(g.bid+g.ask)/2
            spot=float(patas.underlying_close.iloc[0]);fecha=str(patas.quote_date.iloc[0])[:10]
            if fecha not in self.tasas:
                import ibt_mapf
                self.tasas[fecha]=ibt_mapf.tasa_libre_riesgo(fecha,self.cfg)[0]
            r=self.tasas[fecha]
            T=(cierre_vencimiento(venc,self.cfg,self.ahora)-self.ahora).total_seconds()/(365*86400)
            if T<=0:raise ValueError('Paquete vencido')
            if self.modelo=='heston':
                m=self.ajustar(g,spot,r,T,self.cfg,self.revisar,self.ahora)
            else:m=self.ajustar(g,spot,r,T,self.cfg,self.revisar)
            self.ajustes+=1
            if not m['confiable']:raise ValueError('Referencia comun sin suficientes strikes externos o calidad')
            self.modelos[key]=(m,spot,r,T)
        m,spot,r,T=self.modelos[key];precios=[];margenes=[]
        for f in patas.to_dict('records'):
            e=self.evaluar(f,m,spot,r,T,self.cfg)
            if not e['soporte']:raise ValueError('Pata fuera del soporte de la referencia comun excluida')
            if self.modelo=='heston':
                # Este ajuste excluye todas las patas. El error de entrenamiento
                # se informa como tal; el detector conserva además el mayor
                # margen cruzado de cada pata, nunca reduce su incertidumbre.
                margen=max(float(self.cfg.get('heston_margen_modelo_min',self.cfg.get('bs_margen_modelo_min',.01))),
                           float(self.cfg.get('heston_margen_modelo_factor',self.cfg.get('bs_margen_modelo_factor',1)))*m['rmse_precio'])+2*e.get('error_numerico',0)
            else:
                vega=griegas_bs(spot,m['F'],float(f['strike']),r,e['sigma'],T,f['option_type'])['vega']
                margen=max(float(self.cfg.get('bs_margen_modelo_min',.01)),
                           float(self.cfg.get('bs_margen_modelo_factor',1))*abs(vega)*m['rmse_iv_loo'])
            if not math.isfinite(margen):raise ValueError('Incertidumbre no finita de referencia comun')
            precios.append(str(e['precio']));margenes.append(str(margen))
        referencia=dict(modelo_precio=self.modelo,modelo_vol='heston_excluye_paquete' if self.modelo=='heston' else 'smile_excluye_paquete',
                version_modelo='Heston_paquete_excluido_v1' if self.modelo=='heston' else 'BS_paquete_excluido_v1',
                grupo_validacion='strikes_excluidos',F=str(m['F']),strikes_excluidos=list(strikes),
                puntos_entrenamiento=m['puntos'])
        if self.modelo=='heston':referencia.update(rmse_precio_entrenamiento=m['rmse_precio'],parametros_heston=m['params'],heston_carry_q=m.get('q'))
        else:referencia['rmse_iv_loo']=m['rmse_iv_loo']
        return dict(precios_bs=precios,precios_modelo=precios,margenes_modelo=margenes,modelo_timestamp=m['timestamp'],
                    referencia_calibracion=referencia)
