from pathlib import Path
from collections import defaultdict
import json,statistics
ROOT=Path(r'C:\Users\jimol\Documents\TP_1_final\TP_1_final')
groups=defaultdict(list);long=[];total=0;last=[]
for f in (ROOT/'08_Paper_trading/corridas_api').glob('*/detalle/resultado.json'):
 try:d=json.loads(f.read_text(encoding='utf-8'))
 except Exception:continue
 total+=1;date=str(d.get('fecha',''))[:10]
 t=d.get('rendimiento',{}).get('duracion_trabajo_segundos')
 if isinstance(t,(int,float)):
  groups[date,d.get('modelo_precio','desconocido'),d.get('aperturas_habilitadas','desconocido')].append(t)
 if t and t>=600:
  long.append({'path':str(f.relative_to(ROOT)),'fecha':d.get('fecha'),'duracion_s':t,'etapas':d.get('tiempos_segundos'),'aperturas':d.get('aperturas_habilitadas')})
report={'records':total,'groups':[{'date':date,'model':model,'aperturas':ap,'n':len(v),'media_s':statistics.mean(v),'mediana_s':statistics.median(v),'min_s':min(v),'max_s':max(v),'entre_10_y_20min':sum(600<=x<=1200 for x in v),'mas20min':sum(x>1200 for x in v)} for (date,model,ap),v in sorted(groups.items(),key=lambda x:str(x[0]))],'largos':long}
Path(__file__).with_name('tiempos_consolidados.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(report,ensure_ascii=False,indent=2))
