"""Reproducible pattern parameter search; official replay verifies selected results."""
import copy,csv,hashlib,itertools,json,random,subprocess,sys,time
from collections import Counter
from datetime import datetime,timezone,timedelta
from pathlib import Path
from pc28.config import load
from pc28.db import DB
from pc28 import pattern_alert,maintenance
from pc28.history_backtest import source_window,replay
from pc28.model import direction_hits,settlement,utcnow

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'data/exports/pattern-search-10000'
OUT.mkdir(exist_ok=True,parents=True)
DIRECTIONS=['大','小','单','双','大单','小双','大双','小单']
KINDS=['break','long','double','single']
AXES={'size':'大小','parity':'单双','combo':'四种组合'}
cfg=load(ROOT)
if (OUT/'odds.json').exists():
 cfg['odds']=json.loads((OUT/'odds.json').read_text(encoding='utf8'))
db=DB(ROOT/cfg['database'])
engine=OUT/'pattern-search.exe'

def snapshot_rows():
 if (OUT/'draws.json').exists():
  raw=json.loads((OUT/'draws.json').read_text(encoding='utf8'))
  coverage=json.loads((OUT/'coverage.json').read_text(encoding='utf8'))
  for r in raw:r['_time']=datetime.fromisoformat(r['draw_utc'])
  return raw,coverage
 raw=db.query('SELECT * FROM draws ORDER BY id DESC LIMIT 11000')[::-1]
 conflicts={r['draw_id'] for r in db.query('SELECT draw_id FROM conflicts WHERE resolved=0')}
 rows,coverage=source_window(raw,conflicts,utcnow(),range_spec={'mode':'count','periods':10000})
 (OUT/'draws.json').write_text(json.dumps([{k:v for k,v in r.items() if k!='_time'} for r in rows],ensure_ascii=False),encoding='utf8')
 (OUT/'coverage.json').write_text(json.dumps(coverage,ensure_ascii=False,indent=2),encoding='utf8')
 (OUT/'odds.json').write_text(json.dumps(cfg['odds'],ensure_ascii=False,indent=2),encoding='utf8')
 return rows,coverage

def features(rows,axis):
 path=OUT/(axis+'-features.csv')
 if path.exists():return path
 settings=pattern_alert.defaults(cfg,axis);signatures={};elig=Counter()
 with path.open('w',newline='') as f:
  writer=csv.writer(f)
  for i,r in enumerate(rows):
   eligible=i>0
   if eligible:
    prev=rows[i-1]
    rest=maintenance.block_reason(prev,r['_time']-timedelta(microseconds=1),True,r['_time'])
    eligible=not rest and prev['id']+1==r['id'] and r.get('verification') in ('full_keno','crosschecked_abc')
   vals=[r['id'],int(r['_time'].timestamp())//86400,int(eligible)]
   for channel in range(6):
    kind='break' if channel<3 else KINDS[channel-2]
    s=copy.deepcopy(settings);s['pattern_confirmation']=channel+1 if channel<3 else 1
    for rule in s['pattern_rules']:
     rule['enabled']=rule['kind']==kind;rule['threshold']={'break':2,'long':2,'single':4,'double':6}[rule['kind']]
    m,_=pattern_alert.detect(rows[max(0,i-20):i],s) if eligible else (None,'')
    if m:
     signature=signatures.setdefault(m['signature'],len(signatures)+1)
     vals.extend([m['count'],DIRECTIONS.index(m['direction']),signature])
    else:vals.extend([0,0,0])
   for direction in DIRECTIONS:
    hit=direction_hits(direction,r['size'],r['parity'],r)
    paid=settlement(10000,direction,r['total'],hit,cfg['odds'])
    vals.extend([paid['pnl'],int(hit)])
   writer.writerow(vals)
   if i%2500==0:print(axis,'features',i,flush=True)
 return path

def generate():
 rng=random.Random(20261208);seen=set();out=[]
 def add(th,ac,order,confirm,maximum,stop,cool):
  key=(*th,*ac,*order,confirm,maximum,int(stop),cool)
  if key not in seen:seen.add(key);out.append(key)
 # Exhaustive isolated-rule sweep, all usable thresholds.
 for k in range(4):
  for threshold in range([2,2,6,4][k],21):
   for action,maximum,stop,cool,confirm in itertools.product([0,1],[1,2,3,5,8,13,20,1000],[0,1],[0,1,3,5,10],range(1,4) if k==0 else [1]):
    if k==0 and threshold+confirm>20:continue
    th=[4,4,8,6];th[k]=threshold;ac=[-1]*4;ac[k]=action
    add(th,ac,[0,1,2,3],confirm,maximum,stop,cool)
 single_count=len(out)
 # Seeded multi-rule search covers subsets, follow/reverse/warn, all priority permutations.
 for _ in range(20000):
  confirm=rng.randint(1,3);th=[rng.randint(2,20-confirm),rng.randint(2,20),rng.randint(6,20),rng.randint(4,20)]
  mask=rng.choice([x for x in range(1,16) if x.bit_count()>=2]);ac=[rng.choices([0,1,2],[5,5,1])[0] if mask&(1<<k) else -1 for k in range(4)]
  if all(a in (-1,2) for a in ac):continue
  order=rng.sample(range(4),4)
  add(th,ac,order,confirm,rng.choice([1,2,3,5,8,13,20,1000]),rng.randrange(2),rng.choice([0,1,3,5,10]))
 # Current defaults benchmark.
 add([4,4,8,6],[0,0,0,0],[0,1,2,3],1,5,0,0)
 print('search space',len(out),'isolated',single_count,flush=True)
 return out,single_count

def settings(axis,p):
 s=pattern_alert.defaults(cfg,axis)
 s.update(base_cents=10000,initial_balance=100000,daily_loss_limit=10000,max_drawdown=15000,max_stake=2000,
  pattern_confirmation=p[12],pattern_max_bets=p[13],pattern_win_stop=bool(p[14]),pattern_cooldown=p[15])
 rules=[]
 for k in p[8:12]:rules.append({'kind':KINDS[k],'threshold':p[k],'enabled':p[4+k]>=0,'action':{0:'follow',1:'reverse',2:'warn',-1:'follow'}[p[4+k]]})
 s['pattern_rules']=rules
 return pattern_alert.validate(cfg,s)

def run_search(axis,configs,tag='initial'):
 inp=OUT/(axis+'-'+tag+'-params.csv');output=OUT/(axis+'-'+tag+'-metrics.csv')
 with inp.open('w',newline='') as f:csv.writer(f).writerows((i,*p) for i,p in enumerate(configs))
 subprocess.run([str(engine),str(OUT/(axis+'-features.csv')),str(inp),str(output)],check=True)
 with output.open() as f:metrics=[{k:int(v) for k,v in r.items()} for r in csv.DictReader(f)]
 return metrics

def verify(rows,axis,p,expected=None,name='winner'):
 s=settings(axis,p);snap={'id':'research-'+axis,'name':name,'kind':'pattern_alert','settings':s,'odds':cfg['odds']}
 result,orders=replay(rows,snap)
 if expected:
  for key,actual in [('net_cents',round(result['net']*100)),('bets',result['bets']),('hits',result['wins']),('refunds',result['refunds']),('drawdown_cents',round(result['max_drawdown']*100))]:
   assert actual==expected[key],(axis,name,key,actual,expected[key])
 return snap,result,orders

def refine(seeds):
 seen=set()
 for p in seeds:
  seen.add(p)
  for k in range(4):
   if p[4+k]<0:continue
   for v in range([2,2,6,4][k],21-(p[12] if k==0 else 0)):
    q=list(p);q[k]=v;seen.add(tuple(q))
  for order in itertools.permutations(range(4)):
   q=list(p);q[8:12]=order;seen.add(tuple(q))
  for maximum,stop,cool,confirm in itertools.product([1,2,3,5,8,13,20,1000],[0,1],[0,1,3,5,10],[1,2,3]):
   if p[0]+confirm>20:continue
   q=list(p);q[12:]=[confirm,maximum,stop,cool];seen.add(tuple(q))
  for ac in itertools.product([-1,0,1,2],repeat=4):
   if not any(a in (0,1) for a in ac):continue
   q=list(p);q[4:8]=ac;seen.add(tuple(q))
 return sorted(seen)

def save_orders(path,orders):
 keys=['target_draw','beijing_time','direction','pattern','pattern_action','stake','pnl','hit','outcome','cycle','step','equity']
 with path.open('w',encoding='utf-8-sig',newline='') as f:
  w=csv.DictWriter(f,fieldnames=keys);w.writeheader()
  for o in orders:w.writerow({k:o[k]/100 if k in ('stake','pnl') else o[k] for k in keys})

def main():
 rows,coverage=snapshot_rows();print('coverage',json.dumps(coverage,ensure_ascii=True),flush=True)
 subprocess.run([r'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe','/nologo','/optimize+','/out:'+str(engine),str(ROOT/'scripts/pattern_search_engine.cs')],check=True)
 configs,single_count=generate();report={'created':utcnow(),'coverage':coverage,'odds':cfg['odds'],'axes':{},'single_search_count':single_count,'initial_search_count':len(configs),'assumptions':{'stake_u':100,'capital_u':100000,'daily_loss_u':10000,'max_drawdown_u':15000,'max_stake_u':2000,'maintenance_guard':True,'seed':20261208,'winner_criterion':'highest full-window net profit; ties lower drawdown then more bets','validation':'first 7000 search, last 3000 frozen validation; validation segment warms up independently'}}
 for axis in AXES:
  features(rows,axis);metrics=run_search(axis,configs)
  ranking=lambda m:(m['net_cents'],-m['drawdown_cents'],m['bets'])
  best=sorted(metrics,key=ranking,reverse=True)
  # Diverse seeds avoid a single family dominating refinement.
  seeds=[];fingerprints=set()
  for m in best:
   p=configs[m['id']];fp=(p[:8],p[8:12])
   if fp not in fingerprints:seeds.append(p);fingerprints.add(fp)
   if len(seeds)>=12:break
  trainbest=sorted(metrics,key=lambda m:m['train_net_cents'],reverse=True)
  seeds+= [configs[m['id']] for m in trainbest[:4]]
  refined=refine(seeds);extra=run_search(axis,refined,'refined')
  all_pairs=[(m,configs[m['id']]) for m in metrics]+[(m,refined[m['id']]) for m in extra]
  all_pairs.sort(key=lambda pair:ranking(pair[0]),reverse=True)
  top=[];unique=set()
  for m,p in all_pairs:
   if p in unique:continue
   unique.add(p);top.append((m,p))
   if len(top)>=20:break
  # Validate fast engine on top winners and fixed random candidates.
  for m,p in top[:3]:verify(rows,axis,p,m)
  for m in random.Random(1).sample(metrics,8):verify(rows,axis,configs[m['id']],m,'random-check')
  m,p=top[0];snap,result,orders=verify(rows,axis,p,m)
  save_orders(OUT/(axis+'-best-orders.csv'),orders)
  (OUT/(axis+'-best-settings.json')).write_text(json.dumps(snap,ensure_ascii=False,indent=2),encoding='utf8')
  (OUT/(axis+'-best-result.json')).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
  default_s=pattern_alert.defaults(cfg,axis);default_result,_=replay(rows,{'kind':'pattern_alert','settings':default_s,'odds':cfg['odds']})
  isolated={}
  for kind in range(4):
   selected=next((m,p) for m,p in all_pairs if p[4+kind] in (0,1) and sum(a>=0 for a in p[4:8])==1)
   sm,sp=selected;ss,sr,so=verify(rows,axis,sp,sm,KINDS[kind])
   isolated[KINDS[kind]]={'settings':ss['settings'],'result':sr}
  # Honest temporal selection: only INITIAL candidates participate. Refinement used full-window outcomes.
  tm=max(metrics,key=lambda x:(x['train_net_cents'],-x['id']))
  tp=configs[tm['id']];ts,tr,to=verify(rows[:7000],axis,tp,name='train-only-selection')
  assert round(tr['net']*100)==tm['train_net_cents']
  _,vr,vo=verify(rows[7000:],axis,tp,name='frozen-validation')
  save_orders(OUT/(axis+'-validation-orders.csv'),vo)
  full_train_selected,fo=replay(rows,ts)
  grouped={d: {'bets':len(g:=[o for o in orders if o['direction']==d]),'net':sum(o['pnl'] for o in g)/100,'hit_rate':sum(o['hit'] for o in g)/len(g) if g else None,'refunds':sum(o['outcome']=='refund' for o in g)} for d in DIRECTIONS if any(o['direction']==d for o in orders)}
  report['axes'][axis]={'name':AXES[axis],'searched':len(set(configs+refined)),'best':{'settings':snap['settings'],'result':result,'directions':grouped},'default':default_result,'isolated':isolated,'top20':[{'parameters':list(p),'metrics':m} for m,p in top],'temporal_validation':{'settings':ts['settings'],'train':tr,'test':vr,'full':full_train_selected},'verification':{'official_replay_matches':11,'trade_pnl_sum':sum(o['pnl'] for o in orders)/100,'bets':len(orders)}}
  (OUT/'analysis.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
  print('AXIS COMPLETE',axis,json.dumps({k:result[k] for k in ('net','bets','win_rate','max_drawdown')},ensure_ascii=True),flush=True)
 print('COMPLETE',OUT,flush=True)

if __name__=='__main__':main()
