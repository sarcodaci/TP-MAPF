"""Exportacion comun, tambien utilizable sobre un CSV ya generado."""
import csv
from pathlib import Path

COLUMNAS = 'contrato,venc,T,tipo,strike,bid,ask,arbol,lado,edge,spread_rel,moneyness,viol_estatica,ticker,quote_timestamp,source_feed,modelo_fecha'.split(',')

def exportar(filas, directorio, columnas=None):
    filas = sorted(list(filas), key=lambda f: float(f['edge']), reverse=True)
    columnas = columnas or list(dict.fromkeys(COLUMNAS + [k for f in filas for k in f]))
    destino = Path(directorio)
    destino.mkdir(parents=True, exist_ok=True)
    grupos = {'senales': filas, 'senales_compra': [f for f in filas if f['lado'] == 'COMPRAR'],
              'senales_venta': [f for f in filas if f['lado'] == 'VENDER']}
    for nombre, grupo in grupos.items():
        with (destino / (nombre + '.csv')).open('w', newline='', encoding='utf-8-sig') as archivo:
            writer = csv.DictWriter(archivo, fieldnames=columnas)
            writer.writeheader()
            writer.writerows(grupo)
    return {nombre: len(grupo) for nombre, grupo in grupos.items()}

if __name__ == '__main__':
    ruta = Path(__file__).with_name('senales.csv')
    with ruta.open(encoding='utf-8-sig', newline='') as archivo:
        lector = csv.DictReader(archivo)
        columnas = lector.fieldnames
        filas = list(lector)
    print(exportar(filas, ruta.parent, columnas))
