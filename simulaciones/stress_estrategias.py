"""Stress de long opción - delta acciones: BS, IBT y sin cobertura, caminos pareados.

Escenarios Q con sigma/carry congelados. Árbol IBT europeo congelado; delta
interpolada en log-spot en sus niveles, extremos constantes y uso fuera del rango
registrado. No modela ejercicio anticipado, cola, latencia ni margen del broker.
"""
from pathlib import Path
from copy import deepcopy
from datetime import datetime, timezone
import argparse
import json
import hashlib
import numpy as np
import pandas as pd
from simulaciones.modelos import _delta_vector, _entero
import ibt_mapf_parte2 as p2

ESCENARIOS={
    'base_Q':dict(factor_vol=1.,shock_spot=0.),
    'caida_10pct':dict(factor_vol=1.,shock_spot=-.10),
    'suba_10pct':dict(factor_vol=1.,shock_spot=.10),
    'volatilidad_x1_5':dict(factor_vol=1.5,shock_spot=0.),
}


def simular_largo(S0,F,K,r,sigma,T,tipo,prima,*,N=12,n=5000,semilla=2026,
                   metodo='bs',replica=None,costo=.001,financiacion=.10,caja_tasa=0.,shorting=.03,
                   factor_vol=1.,shock_spot=0.,contratos=1):
    """P&L incremental con capital inicial cero y prima común pagada al ask.

    Préstamo/deposito diferenciados, stock borrow, acciones enteras y costos de
    apertura/rebalanceo/cierre. Carry continuo pagado en caja, supuesto sintético.
    La opción se liquida por payoff europeo, sin atribuir rentabilidad observada.
    """
    p2.precio_bs(S0,F,K,r,sigma,T,tipo)
    _entero(N,'N'); _entero(n,'n',2); _entero(contratos,'contratos')
    _entero(semilla,'semilla',0)
    if (sigma<=0 or T<=0 or metodo not in ('bs','ibt','sin_cobertura') or
            not np.isfinite([prima,costo,financiacion,caja_tasa,shorting,factor_vol,shock_spot]).all()
            or min(prima,costo,financiacion,shorting,factor_vol)<0 or shock_spot<=-1):
        raise ValueError('Parametros de stress invalidos')
    if metodo=='ibt' and (replica is None or set(replica.nivel.unique())!=set(range(N))):
        raise ValueError('Replica IBT debe cubrir exactamente los niveles de rebalanceo')
    dt=T/N; q=r-np.log(F/S0)/T; mult=100*contratos
    rng=np.random.default_rng(semilla)
    fuera=np.zeros(n,dtype=int)
    def delta(j,spots):
        if metodo=='sin_cobertura': return np.zeros_like(spots)
        if metodo=='bs': return _delta_vector(spots,K,r,q,sigma,T-j*dt,tipo)
        nivel=replica[replica.nivel==j].sort_values('S')
        nodos=nivel.S.to_numpy(); valores=nivel.delta.to_numpy()
        if j: fuera[:]+=((spots<nodos[0]) | (spots>nodos[-1]))
        return np.interp(np.log(spots),np.log(nodos),valores)
    S=np.full(n,float(S0)); acciones=np.rint(-mult*delta(0,S))
    costos=costo*np.abs(acciones)*S
    cash=-prima*mult-acciones*S-costos
    carry_total=np.zeros(n); financ_total=np.zeros(n)
    S*=1+shock_spot
    for j in range(1,N+1):
        tasa=np.where(cash<0,financiacion,caja_tasa)
        interes=cash*np.expm1(tasa*dt)
        cash+=interes; financ_total-=interes
        borrow=shorting*np.maximum(-acciones,0)*S*dt
        cash-=borrow; financ_total+=borrow
        div=acciones*S*np.expm1(q*dt)
        cash+=div; carry_total+=div
        S*=np.exp((r-q-.5*(sigma*factor_vol)**2)*dt+sigma*factor_vol*np.sqrt(dt)*rng.standard_normal(n))
        nueva=np.zeros(n) if j==N else np.rint(-mult*delta(j,S))
        cambio=nueva-acciones
        costo_j=costo*np.abs(cambio)*S
        cash-=cambio*S+costo_j; costos+=costo_j; acciones=nueva
    payoff=np.maximum(S-K,0) if tipo=='call' else np.maximum(K-S,0)
    pnl=cash+mult*payoff
    return pd.DataFrame(dict(S_final=S,pnl_usd=pnl,costos_usd=costos,
        financiacion_y_borrow_usd=financ_total,carry_sintetico_usd=carry_total,
        pasos_fuera_rango_ibt=fuera))


def metricas(sim):
    pnl=sim.pnl_usd.to_numpy(); p5=float(np.quantile(pnl,.05))
    return dict(pnl_medio=float(pnl.mean()),se_media=float(pnl.std(ddof=1)/np.sqrt(len(pnl))),
        percentil_5=p5,percentil_50=float(np.quantile(pnl,.5)),percentil_95=float(np.quantile(pnl,.95)),
        media_cola_5=float(pnl[pnl<=p5].mean()),prob_perdida=float(np.mean(pnl<0)),
        costo_medio=float(sim.costos_usd.mean()),
        financiacion_borrow_medio=float(sim.financiacion_y_borrow_usd.mean()),
        fraccion_caminos_fuera_rango_ibt=float(np.mean(sim.pasos_fuera_rango_ibt>0)))


def stress_acciones_actuales(estado):
    """Escenarios deterministas sobre posiciones actuales; sin asumir una sigma histórica."""
    rows=[]
    for pos in estado['posiciones']:
        if pos.get('asset_class')!='us_equity':
            raise ValueError('La cartera real incluye opciones: requieren recalibracion y stress específico')
        qty=float(pos['qty']); precio=float(pos['current_price'])
        for shock in (-.20,-.10,0.,.10,.20):
            rows.append(dict(symbol=pos['symbol'],cantidad=qty,precio_marca=precio,shock=shock,
                pnl_desde_marca=qty*precio*shock,fecha_marca=estado['fecha_utc'],
                alcance='escenario_determinista_cartera_actual_sin_costos'))
    return pd.DataFrame(rows)


def ejecutar(snapshot=None,salida=None,n=5000,semilla=2026,posiciones=None):
    cfg=deepcopy(p2.CONFIG)
    if snapshot: cfg['csv_snapshot']=str(Path(snapshot).resolve())
    foto=p2.resolver_snapshot(cfg); cfg['csv_snapshot']=str(foto)
    out=Path(salida or Path(__file__).resolve().parents[1]/'Parte_2'/'stress_estrategias')/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    out.mkdir(parents=True,exist_ok=False)
    filas=[]; diferencias=[]; excluidos={}
    for ticker in cfg['tickers']:
        try:
            res=p2.parte1.procesar(ticker,cfg,verbose=False)
            if not res['confiable']:
                excluidos[ticker]=res['motivo_calidad']; continue
            F=float(res['F_curva'](res['T_obj'])); sigma=float(res['vol'](F,res['T_obj']))
            candidatas=res['df'][np.isclose(res['df']['T'],res['T_obj']) & res['df'].liq_exec & ~res['df'].viol_alguna]
            for tipo,grupo in candidatas.groupby('option_type'):
                f=grupo.loc[np.abs(np.log(grupo.strike/F)).idxmin()]
                replica=p2.parte1.replicar_ibt(res['ibt'],float(f.strike),res['T_obj'],tipo,americana=False)
                for escenario,shock in ESCENARIOS.items():
                    referencia=None; terminal=None
                    for metodo in ('sin_cobertura','bs','ibt'):
                        sim=simular_largo(res['S0_eff'],F,float(f.strike),res['r'],sigma,res['T_obj'],tipo,float(f.ask),
                            N=res['N'],n=n,semilla=semilla,metodo=metodo,replica=replica,**shock)
                        clave=dict(ticker=ticker,contrato=f.contract_symbol,tipo=tipo,escenario=escenario,metodo=metodo,
                            N=res['N'],trayectorias=n,prima_ask=float(f.ask),semilla=semilla)
                        filas.append(dict(**clave,**metricas(sim)))
                        if metodo=='bs': referencia=sim.pnl_usd.to_numpy(); terminal=sim.S_final.to_numpy()
                        elif metodo=='ibt':
                            if not np.array_equal(terminal,sim.S_final.to_numpy()): raise RuntimeError('Caminos no pareados')
                            d=sim.pnl_usd.to_numpy()-referencia
                            diferencias.append(dict(ticker=ticker,contrato=f.contract_symbol,escenario=escenario,
                                diferencia_media_ibt_menos_bs=float(d.mean()),se_diferencia_pareada=float(d.std(ddof=1)/np.sqrt(n))))
        except (ValueError,KeyError,ArithmeticError) as exc:
            excluidos[ticker]=str(exc)
    pd.DataFrame(filas).to_csv(out/'stress_long_opciones.csv',index=False)
    pd.DataFrame(diferencias).to_csv(out/'diferencias_pareadas.csv',index=False)
    if posiciones:
        estado=json.loads(Path(posiciones).read_text(encoding='utf-8'))
        stress_acciones_actuales(estado).to_csv(out/'stress_cartera_actual.csv',index=False)
    ibt_filas=[f['fraccion_caminos_fuera_rango_ibt'] for f in filas if f['metodo']=='ibt']
    meta=dict(estado='completado_con_limitaciones' if filas else 'sin_resultados',filas=len(filas),excluidos=excluidos,
        fraccion_media_caminos_fuera_grid_ibt=float(np.mean(ibt_filas)) if ibt_filas else None,
        snapshot=str(foto),sha256_snapshot=hashlib.sha256(foto.read_bytes()).hexdigest(),
        fecha_snapshot=p2._revisar_snapshot(foto,cfg)['fecha_ref'],escenarios=ESCENARIOS,
        supuestos=dict(costo_acciones_por_lado=.001,financiacion=.10,caja_tasa=0.,shorting=.03),
        alcance='stress_simulado_Q_opciones_long_europeas_hipoteticas; cartera_actual_por_separado',
        limitaciones=['No acredita fills ni rentabilidad','IBT congelado con interpolacion y extremos constantes',
            'Sin ejercicio anticipado, dividendos discretos, cola ni margen broker','Contratos ilustrativos liquidos, no posiciones ejecutadas',
            'Caminos entre tickers no representan una cartera correlacionada; resultados por contrato'],ordenes_enviadas=0)
    (out/'estado.json').write_text(json.dumps(meta,indent=2,ensure_ascii=False),encoding='utf-8')
    print(json.dumps(meta,indent=2,ensure_ascii=False)); print('Detalle:',out)
    return out


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--snapshot'); p.add_argument('--salida'); p.add_argument('--posiciones')
    p.add_argument('--simulaciones',type=int,default=5000); p.add_argument('--semilla',type=int,default=2026)
    a=p.parse_args()
    ejecutar(a.snapshot,a.salida,a.simulaciones,a.semilla,a.posiciones)
