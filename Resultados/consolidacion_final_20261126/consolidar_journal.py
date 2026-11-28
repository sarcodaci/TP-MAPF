from pathlib import Path
from collections import defaultdict, deque, Counter
from decimal import Decimal as D
import sqlite3,json,csv

ROOT=Path(r'C:\Users\jimol\Documents\TP_1_final\TP_1_final')
OUT=Path(__file__).parent
db=sqlite3.connect((ROOT/'08_Paper_trading/paper_ordenes.sqlite3').as_uri()+'?mode=ro',uri=True)
db.row_factory=sqlite3.Row
attrs={(r['cuenta'],r['client_id']):json.loads(r['datos']) for r in db.execute('select * from atribucion_ordenes')}
events=[]; seen=set(); raw_counts=Counter(); dup=[]
for table,cidcol in [('ordenes','client_id'),('bf_ordenes','cid'),('hedge_ordenes','cid')]:
    for r in db.execute('select * from '+table):
        p=json.loads(r['payload']); b=json.loads(r['respuesta'] or '{}'); account=r['cuenta']; cid=r[cidcol]
        raw_counts[(account,table,b.get('status','desconocido'))]+=1
        for leg in b.get('legs') or [b]:
            q=D(str(leg.get('filled_qty') or '0')); price=leg.get('filled_avg_price')
            if q<=0 or price is None: continue
            key=(account,leg.get('id') or leg.get('client_order_id') or cid)
            if key in seen: dup.append(key); continue
            seen.add(key)
            symbol=leg.get('symbol') or p.get('symbol'); side=leg.get('side') or p.get('side')
            intent=leg.get('position_intent') or p.get('position_intent')
            if not intent:
                intent={'buy':'buy_to_open','sell':'sell_to_close','sell_short':'sell_to_open'}.get(side,side)
            stamp=leg.get('filled_at') or b.get('filled_at') or leg.get('created_at') or b.get('created_at') or r.get('creado')
            model=attrs.get((account,cid),{}).get('modelo_precio','no_atribuido')
            events.append(dict(account=account,table=table,cid=cid,symbol=symbol,side=side,intent=intent,qty=q,price=D(str(price)),stamp=stamp,model=model))
events.sort(key=lambda e:e['stamp'])
lots=defaultdict(deque); closed=[]; unmatched=[]
for e in events:
    is_long=e['intent'] in ['buy_to_open','sell_to_close']; opening=e['intent'].endswith('open'); kind='long' if is_long else 'short'; key=(e['account'],e['symbol'],kind); qty=e['qty']; mult=D('1') if e['table']=='hedge_ordenes' else D('100')
    if opening:
        lots[key].append([qty,e]);continue
    while qty and lots[key]:
        lqty,o=lots[key][0]; n=min(qty,lqty); pnl=(e['price']-o['price'])*n*mult*(1 if is_long else -1)
        closed.append(dict(account=e['account'],fecha=e['stamp'][:10],symbol=e['symbol'],kind=kind,qty=n,entrada=o['price'],salida=e['price'],pnl_bruto=pnl,open_cid=o['cid'],close_cid=e['cid'],modelo=o['model'],table=e['table'],entrada_utc=o['stamp'],salida_utc=e['stamp']))
        qty-=n; lqty-=n
        if lqty: lots[key][0][0]=lqty
        else:lots[key].popleft()
    if qty:unmatched.append({**e,'qty_unmatched':qty})
daily=defaultdict(lambda:dict(pnl_opciones=D(0),pnl_acciones=D(0),qty_cierre=D(0),segmentos=0))
for x in closed:
    v=daily[x['account'],x['fecha']];v['pnl_acciones' if x['table']=='hedge_ordenes' else 'pnl_opciones']+=x['pnl_bruto'];v['qty_cierre']+=x['qty'];v['segmentos']+=1
output=dict(raw_counts=[dict(account=a,tabla=t,estado=s,n=n) for (a,t,s),n in raw_counts.items()],daily=[dict(account=a,fecha=f,**v) for (a,f),v in sorted(daily.items())],closed=closed,unmatched=unmatched,open_lots=[dict(account=a,symbol=s,kind=k,qty=q,price=o['price'],date=o['stamp'],cid=o['cid']) for (a,s,k),ls in lots.items() for q,o in ls],duplicate_fill_ids=dup)
(OUT/'journal_consolidado.json').write_text(json.dumps(output,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
with (OUT/'cierres_journal.csv').open('w',newline='',encoding='utf-8-sig') as f:
    w=csv.DictWriter(f,fieldnames=list(closed[0]));w.writeheader();w.writerows(closed)
print(json.dumps({'daily':output['daily'],'unmatched':unmatched,'duplicates':dup},ensure_ascii=False,indent=2,default=str))
