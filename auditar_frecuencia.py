"""Compara corridas y filtros archivados. Offline: no consulta ni opera Alpaca."""
import argparse
from collections import Counter, defaultdict
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo
import io
import json
import re
import sqlite3
import sys
import pandas as pd

BASE=Path(__file__).resolve().parent
sys.path.insert(0,str(BASE/'08_Paper_trading/_api'))
import butterfly
from operativa_bs import calibrar


def auditar(fecha,muestras=12):
    rutas=sorted((BASE/'08_Paper_trading/corridas_api').glob('*/**/resultado.json'))
    resumen=defaultdict(Counter);unicas=defaultdict(set);rechazos=Counter();listas=[]
    for p in rutas:
        if not (p.parent/'senales.csv').exists():continue
        try:
            e=json.loads(p.read_text(encoding='utf-8'))
            dia=str(e['fecha'])[:10]
            s=pd.read_csv(p.parent/'senales.csv')
        except (ValueError,KeyError,OSError):continue
        modelo='BS actual' if (p.parent/'calidad_bs_COP.csv').exists() else 'ruta anterior'
        for t,g in s.groupby('ticker'):
            resumen[(dia,modelo,t)].update(g.lado.value_counts().to_dict())
            unicas[(dia,modelo,t)].update(g.loc[g.lado!='MANTENER','contrato'])
        if dia!=fecha or modelo!='BS actual':continue
        if all((p.parent/n).exists() for n in ('datos_actuales.json','parametros.json','tasa_libre_riesgo.csv','snapshot_modelo.csv')):
            listas.append(p.parent)
        rechazos.update(e.get('busqueda_paquetes',{}).get('descartes',{}))
    if not listas:raise ValueError('No hay capturas B&S completas para esa fecha')
    indices=sorted({round(i*(len(listas)-1)/max(1,muestras-1)) for i in range(min(muestras,len(listas)))})
    replay=[];candidatos=defaultdict(set)
    for i in indices:
        p=listas[i];cfg=json.loads((p/'parametros.json').read_text())['modelo']
        now=datetime.fromisoformat(json.loads((p/'datos_actuales.json').read_text())['captura_utc'])
        rows=pd.read_csv(p/'snapshot_modelo.csv').to_dict('records')
        viejas=pd.read_csv(p/'senales.csv').to_dict('records')
        anterior=dict(cfg,verticales_por_paquete=False,butterfly_desfase_indicative_segundos=2)
        for f in viejas:f['evaluable_paquete']=bool(f.get('evaluable_entrada'))
        nueva=dict(cfg,verticales_por_paquete=True,butterfly_desfase_indicative_segundos=30,
                   csv_tasa=str(p/'tasa_libre_riesgo.csv'))
        with TemporaryDirectory() as tmp,redirect_stdout(io.StringIO()):
            nuevas=calibrar(rows,nueva,Path(tmp),now)
        fila={'captura':p.parent.name,'escenarios':{}}
        for nombre,c,ss in (('anterior',anterior,viejas),('mejorado',nueva,nuevas)):
            ps=butterfly.detectar_bs(rows,ss,c,now)
            cuentas=Counter(p['ticker'] for p in ps)
            fila['escenarios'][nombre]=dict(cuentas)
            for paquete in ps:candidatos[(nombre,paquete['ticker'])].add(paquete['id'])
        replay.append(fila)
        print(f"Replay {len(replay)}/{len(indices)}: {p.parent.name} {fila['escenarios']}",flush=True)
    diario=defaultdict(Counter)
    db=BASE/'08_Paper_trading/paper_ordenes.sqlite3'
    if db.exists():
        con=sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True)
        try:
            for creado,cuenta,payload,respuesta in con.execute('SELECT creado,cuenta,payload,respuesta FROM ordenes'):
                o=json.loads(payload);r=json.loads(respuesta)
                if o.get('position_intent')!='buy_to_open':continue
                t=re.match(r'[A-Z.]+',o.get('symbol',''))
                if not t:continue
                k=(creado[:10],cuenta,t.group())
                diario[k]['intentos']+=1
                diario[k]['con_fills']+=bool(float(r.get('filled_qty') or 0))
        finally:con.close()
    out=BASE/'Resultados'/('auditoria_entradas_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    out.mkdir(parents=True)
    datos=dict(fecha=fecha,corridas_bs=len(listas),replay=replay,
               candidatos_unicos=[dict(escenario=e,ticker=t,candidatos=len(s)) for (e,t),s in sorted(candidatos.items())],
               rechazos_paquetes=dict(rechazos),
               diario=[dict(fecha=d,cuenta=c,ticker=t,**v) for (d,c,t),v in sorted(diario.items())],
               resumen_senales=[dict(fecha=d,ruta=m,ticker=t,**v,opciones_unicas=len(unicas[(d,m,t)])) for (d,m,t),v in sorted(resumen.items())],
               limite='Candidatos antes de recotizacion, OI, permisos y fondos. No son fills ni PnL; capturas repetidas de una misma sesion.')
    (out/'comparacion.json').write_text(json.dumps(datos,indent=2),encoding='utf-8')
    md=['# Revision de entradas PAPER',f'Fecha analizada: {fecha}. Corridas B&S: {len(listas)}. Replay: {len(replay)} capturas.',
        '',datos['limite'],'','## Paquetes candidatos distintos en el replay','',
        '| Ticker | Antes | Mejorado |','|---|---:|---:|']
    for t in ('COP','EOG','MPC','VLO'):md.append(f'| {t} | {len(candidatos[("anterior",t)])} | {len(candidatos[("mejorado",t)])} |')
    md+=['','## Diagnostico y cambios','',
         '- Una compra limitada por debajo del ask puede quedar pendiente. El limite nuevo redondea hacia arriba solo si conserva el edge y el margen exigidos.',
         '- Entradas B&S propias sin fills se revisan despues de 90 segundos. Se confirma la cancelacion antes de permitir otro intento; no se tocan manuales, parciales, cierres ni hedge.',
         '- Para paquetes se usa liquidez cotizada y se valida open interest al enviar; el volumen historico demorado deja de excluir por si solo una pata protectora.',
         '- Cada vertical se evalua como paquete por su credito, valor B&S, costos y garantia, sin exigir VENDER individual.',
         '- Indicative admite desfase de patas de hasta 30 segundos, manteniendo antiguedad maxima de 60 segundos por quote; OPRA conserva 2 segundos.',
         '- La frescura del modelo se calcula por vencimiento con sus entradas de calibracion, no por el ala mas vieja de otro vencimiento.',
         '- B&S, spread maximo, profundidad minima, calidad, OI, garantia, stop y umbrales de ventaja se conservan.',
         '', '## Historial de compras con fills registrados','',
         '| Fecha | Cuenta (hash local) | Ticker | Intentos | Ordenes con fills |','|---|---|---|---:|---:|']
    for (d,c,t),v in sorted(diario.items()):md.append(f"| {d} | {c} | {t} | {v['intentos']} | {v['con_fills']} |")
    md+=['','## Interpretacion por activo','',
         'La calibracion ya se realiza por ticker y vencimiento. Separar procesos no crea oportunidades y fragmenta el control de posiciones y fondos.',
         'MPC solo tiene los vencimientos mensuales observados en el catalogo. EOG/MPC/VLO no generaron compras individuales en las corridas B&S revisadas; spreads y butterflies amplian la busqueda sin forzar compras.',
         'El historial de septiembre no demuestra que repetir sus parametros hoy sea rentable: cambiaron sesion, datos, modelo y cuenta. El feed indicative modifica cotizaciones.',
         '', 'Fuente de datos: https://docs.alpaca.markets/us/docs/historical-option-data']
    (out/'INFORME.md').write_text('\n'.join(md)+'\n',encoding='utf-8')
    print('INFORME:',out/'INFORME.md')
    return out


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fecha',default=datetime.now(ZoneInfo('America/New_York')).date().isoformat())
    parser.add_argument('--muestras',type=int,default=12)
    args=parser.parse_args()
    if args.muestras<1:parser.error('--muestras debe ser positivo')
    auditar(args.fecha,args.muestras)
