"""BS e IBT: misma muestra cronológica, ejecución/costos y selección solo en IS.

No inventa historia ni usa barras OHLC como bid/ask. Un perfil de spread estimado
es opcional y debe estar calibrado antes de TODA la muestra; se etiqueta separado.
"""
from pathlib import Path
from copy import deepcopy
from datetime import datetime, timezone
import argparse
import hashlib
import json
import ibt_mapf as base
import ibt_mapf_parte2 as parte2

ROOT=Path(__file__).resolve().parent


def ejecutar(*, panel=None, perfil=None, entrada_mid=False, salida=None):
    out=Path(salida or ROOT/'07_In_sample_out_of_sample'/'comparacion')/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    out.mkdir(parents=True,exist_ok=False)
    opts=deepcopy(base.VALIDACION)
    opts.update(usar_parte2=True,cubrir_delta=True)
    if panel: opts['panel_csv']=str(Path(panel).resolve())
    if perfil:
        opts.update(perfil_costos_csv=str(Path(perfil).resolve()),entrada_mid_estimado=entrada_mid)
    manifiesto=dict(estado='pendiente',alcance='backtest_por_quotes_con_cobertura_y_costos',
        modelos={},ordenes_enviadas=0,advertencia='Fills hipoteticos, no demuestra ejecucion broker; IS y OOS parten sin posiciones')
    try:
        datos=base.cargar_panel_validacion(opts)
        base.separar_validacion(datos,opts['fraccion_is'],opts['min_dias'])
        columnas={'underlying_bid','underlying_ask','dividendo_intervalo'}
        if not columnas.issubset(datos):
            raise ValueError('Faltan quotes bid/ask de acciones o dividendos_intervalo para cobertura')
        manifiesto.update(fechas=sorted(datos.dia.unique()),filas=len(datos),
            sha256_panel=hashlib.sha256(datos.to_csv(index=False).encode()).hexdigest())
        for modelo in ('bs','ibt'):
            cfg=deepcopy(parte2.CONFIG); cfg['modelo_precio']=modelo
            carpeta=base.ejecutar_validacion(cfg,dict(opts,salida=str(out/modelo)))
            estado=json.loads((carpeta/'estado.json').read_text(encoding='utf-8'))
            manifiesto['modelos'][modelo]=dict(carpeta=str(carpeta),**estado)
        manifiesto['estado']='completado' if all(m['estado']=='simulacion_completada' for m in manifiesto['modelos'].values()) else 'incompleto'
        # No elegir ganador si falta validacion de cualquiera de los dos modelos.
        if manifiesto['estado']=='completado':
            metricas={m:json.loads((Path(v['carpeta'])/'comparacion.json').read_text()) for m,v in manifiesto['modelos'].items()}
            (out/'metricas_modelos.json').write_text(json.dumps(metricas,indent=2),encoding='utf-8')
    except (ValueError,FileNotFoundError) as exc:
        manifiesto.update(estado='datos_insuficientes',motivo=str(exc))
    (out/'estado.json').write_text(json.dumps(manifiesto,indent=2,ensure_ascii=False),encoding='utf-8')
    print(json.dumps(manifiesto,indent=2,ensure_ascii=False)); print('Detalle:',out)
    return out


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--panel',help='CSV de quotes; por defecto snapshots archivados')
    p.add_argument('--perfil-costos',help='CSV de spreads calibrados antes de la muestra')
    p.add_argument('--entrada-mid-estimado',action='store_true',help='Reconoce bid/ask ESTIMADOS a partir de mid, no observados')
    p.add_argument('--salida')
    a=p.parse_args()
    if a.entrada_mid_estimado and not a.perfil_costos: p.error('Falta --perfil-costos')
    return ejecutar(panel=a.panel,perfil=a.perfil_costos,entrada_mid=a.entrada_mid_estimado,salida=a.salida)


if __name__=='__main__': main()
