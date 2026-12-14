import json,math
from datetime import datetime,timezone
from pathlib import Path
from pc28.db import DB
from pc28.config import load
from pc28.maintenance import covered_gap
from pc28.model import wilson_interval
root=Path(__file__).resolve().parents[1];db=DB(root/load(root)['database'])
raw=db.query('SELECT id,draw_utc,total,size,parity,verification FROM draws ORDER BY id');bad={r['draw_id'] for r in db.query('SELECT draw_id FROM conflicts WHERE resolved=0')}
segments=[];h=[];excluded=0
for r in raw:
 try:
  t=datetime.fromisoformat(r['draw_utc']);assert t.tzinfo and t<=datetime.now(timezone.utc) and r['id'] not in bad and r['verification'] in ('full_keno','crosschecked_abc')
  assert r['size']==('大' if r['total']>=14 else '小') and r['parity']==('单' if r['total']%2 else '双')
 except Exception:
  if h:segments.append(h);h=[]
  excluded+=1;continue
 r['_time']=t
 if h and not(r['id']==h[-1]['id']+1 and (0<(t-h[-1]['_time']).total_seconds()<=480 or t>h[-1]['_time'] and covered_gap(h[-1]['_time'],t))):segments.append(h);h=[]
 h.append(r)
if h:segments.append(h)
events=[]
for h in segments:
 for axis in ('size','parity'):
  start=0
  for j in range(1,len(h)):
   if h[j][axis]==h[j-1][axis]:continue
   length=j-start
   if start>0 and length>=4 and j+1<len(h):
    after=[r[axis] for r in h[j:j+4]]
    events.append({'axis':axis,'original':h[j-1][axis],'length':length,'break_id':h[j]['id'],'time':h[j]['draw_utc'],'continue':h[j+1][axis]==h[j][axis],'next3':after if len(after)==4 else None})
   start=j
def summarize(es):
 n=len(es);wins=sum(e['continue'] for e in es);v=[e for e in es if e['next3']];cont=sum(len(set(e['next3']))==1 for e in v);alt=sum(all(a!=b for a,b in zip(e['next3'],e['next3'][1:])) for e in v)
 return {'events':n,'continue':wins,'jump_back':n-wins,'continue_rate':wins/n if n else None,'ci95':wilson_interval(wins,n),'next3_events':len(v),'all3_continue':cont,'all3_alternate':alt,'mixed':len(v)-cont-alt}
result={'rows':len(raw),'segments':len(segments),'excluded':excluded,'first':raw[0]['draw_utc'],'last':raw[-1]['draw_utc'],'definitions':'每条完整长龙只取首次断龙；长度>=4；断龙期之后一期继续断龙方向 vs 跳回原方向；后3期路径含断龙期共4个结果；跨缺期和异常时间不拼接；观察窗口从区间开始不能确认龙头的样本不计。','directions':{d:summarize([e for e in events if e['original']==d]) for d in ['大','小','单','双']},'axes':{a:summarize([e for e in events if e['axis']==a]) for a in ['size','parity']},'lengths':{a:{str(k):summarize([e for e in events if e['axis']==a and (e['length']==k if k<8 else e['length']>=8)]) for k in [4,5,6,7,8]} for a in ['size','parity']},'recent10000':{a:summarize([e for e in events if e['axis']==a and e['break_id']>=raw[-10000]['id']]) for a in ['size','parity']}}
p=root/'data/exports/dragon-break-analysis.json';p.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps(result,ensure_ascii=True))
