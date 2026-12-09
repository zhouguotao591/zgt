"""Local, time-ordered sequence probability research. No order or robot writes."""
import copy,hashlib,json,math,threading,uuid
from collections import Counter,defaultdict,deque
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from .model import utcnow,money,settlement,direction_hits
from . import maintenance

BJ=ZoneInfo('Asia/Shanghai');VERSION='sequence-v1'
LABELS={'size':('大','小'),'parity':('单','双'),'combo':('大单','大双','小单','小双')}
DEFAULT={'lengths':[3,5,8,10],'min_samples':30,'edge':0,'stake':100,'warmup':20000}

def settings(value):
 if not isinstance(value,dict) or set(value)-set(DEFAULT):raise ValueError('序列研究参数无效')
 s={**DEFAULT,**value}
 if not isinstance(s['lengths'],list) or not s['lengths'] or any(type(n)!=int or not 2<=n<=20 for n in s['lengths']):raise ValueError('请选择2—20期的匹配长度')
 s['lengths']=sorted(set(s['lengths']))
 for key,lo,hi in [('min_samples',1,10000),('warmup',100,100000)]:
  if type(s[key])!=int or not lo<=s[key]<=hi:raise ValueError(key+'超出允许范围')
 for key,lo,hi in [('edge',0,.5),('stake',.01,20000)]:
  if type(s[key]) not in (int,float) or not math.isfinite(s[key]) or not lo<=s[key]<=hi:raise ValueError(key+'超出允许范围')
 s['stake_cents']=money(s['stake']);return s

def local(value):
 t=datetime.fromisoformat(value);return t.replace(tzinfo=BJ) if not t.tzinfo else t.astimezone(BJ)

def clean(raw,conflicts=(),as_of=None):
 blocked=set(conflicts);as_of=as_of or datetime.now(timezone.utc);rows=[];previous=None;segment=0;excluded=Counter();gaps=0
 for source in raw:
  r=dict(source)
  try:
   t=datetime.fromisoformat(r['draw_utc'])
   if r['id'] in blocked:raise ValueError('开奖冲突')
   if not t.tzinfo or t>as_of:raise ValueError('时间无效或尚未开奖')
   if any(type(r[k])!=int or not 0<=r[k]<=9 for k in ('a','b','c')) or r['a']+r['b']+r['c']!=r['total']:raise ValueError('三球数据无效')
   if r['size']!=('大' if r['total']>=14 else '小') or r['parity']!=('单' if r['total']%2 else '双'):raise ValueError('大小单双标签不一致')
  except (ValueError,TypeError,KeyError) as e:excluded[str(e)]+=1;previous=None;segment+=1;continue
  if previous:
   gaps+=max(0,r['id']-previous['id']-1)
   if r['id']!=previous['id']+1 or t<=previous['_time'] or ((t-previous['_time']).total_seconds()>480 and not maintenance.covered_gap(previous['_time'],t)):segment+=1
  r.update(_time=t,_segment=segment);rows.append(r);previous=r
 return rows,{'valid_draws':len(rows),'excluded':dict(excluded),'missing_periods':gaps,'segments':segment+1}

def wilson(k,n):
 if not n:return None
 z=1.96;p=k/n;d=1+z*z/n;m=(p+z*z/(2*n))/d;e=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/d
 return [max(0,m-e),min(1,m+e)]

class Engine:
 def __init__(self,axis,s):
  self.axis=axis;self.labels=LABELS[axis];self.s=s;self.recent=deque(maxlen=200);self.base=Counter();self.counts=defaultdict(Counter);self.examples=defaultdict(lambda:deque(maxlen=3));self.segment=None
 def label(self,r):return r['size']+r['parity'] if self.axis=='combo' else r[self.axis]
 def align(self,r):
  if self.segment!=r['_segment']:self.recent.clear();self.segment=r['_segment']
 def keys(self):
  values=[self.label(r) for r in self.recent];keys=[]
  for n in self.s['lengths']:
   if len(values)>=n:keys.append(('sequence',n,tuple(values[-n:])))
  if len(values)>=20:
   run=1
   for v in reversed(values[:-1]):
    if v!=values[-1]:break
    run+=1
   window=values[-20:];counts=Counter(window);switches=sum(a!=b for a,b in zip(window,window[1:]))
   keys.append(('regime',values[-1],min(run,20),tuple(counts[v]//3 for v in self.labels),switches//4))
  return keys
 def predict(self):
  labels=self.labels;total=sum(self.base.values());baseline={v:(self.base[v]+1)/(total+len(labels)) for v in labels};mix=dict(baseline);weight=1;components=[]
  for key in self.keys():
   counts=self.counts.get(key,Counter());n=sum(counts.values());probs={v:(counts[v]+20*baseline[v])/(n+20) for v in labels}
   w=n/(n+100) if n else 0;weight+=w
   for v in labels:mix[v]+=w*probs[v]
   components.append({'kind':key[0],'length':key[1] if key[0]=='sequence' else None,'pattern':list(key[2]) if key[0]=='sequence' else list(key[1:]),'samples':n,'counts':{v:counts[v] for v in labels},'probabilities':probs,'intervals':{v:wilson(counts[v],n) for v in labels},'examples':list(self.examples.get(key,()))})
  probs={v:mix[v]/weight for v in labels};top=max(labels,key=lambda v:probs[v]);support=max((c['samples'] for c in components),default=0)
  tied=sum(abs(p-probs[top])<1e-12 for p in probs.values())>1
  eligible=bool(len(self.recent)>=max(20,max(self.s['lengths'])) and support>=self.s['min_samples'] and probs[top]-baseline[top]>=self.s['edge'] and not tied)
  reason='观察窗口不足' if len(self.recent)<max(20,max(self.s['lengths'])) else '相似样本不足' if support<self.s['min_samples'] else '概率持平' if tied else '未达到相对基准优势阈值' if not eligible else '研究估计，未证明优势'
  values=[self.label(r) for r in self.recent];run=0
  for v in reversed(values):
   if v!=values[-1]:break
   run+=1
  counts=Counter(values[-20:]);switches=sum(a!=b for a,b in zip(values[-20:],values[-19:])) if len(values)>=20 else 0
  regime='观察不足' if len(values)<20 else '长龙延续' if run>=4 else '高频交替' if switches>=16 else '单边偏向' if max(counts.values())>=15 else '混合震荡'
  return {'axis':self.axis,'probabilities':probs,'baseline':baseline,'direction':top if eligible else None,'candidate':top,'eligible':eligible,'reason':reason,'support':support,'components':components,'recent':values[-20:],'run':run,'context':{'regime':regime,'switches20':switches,'counts20':{v:counts[v] for v in labels}},'cutoff_draw':self.recent[-1]['id'] if self.recent else None,'training_draws':total}
 def observe(self,r):
  actual=self.label(r)
  for key in self.keys():self.counts[key][actual]+=1;self.examples[key].append({'cutoff_draw':self.recent[-1]['id'],'target_draw':r['id'],'actual':actual,'time':r['draw_utc']})
  self.base[actual]+=1;self.recent.append(r)

def run(rows,s,odds,start,end,on_progress=None):
 engines={a:Engine(a,s) for a in LABELS};records=[];metrics={a:{'evaluated':0,'bets':0,'hits':0,'wins':0,'refunds':0,'net':0,'investment':0,'max_drawdown':0,'brier_sum':0,'base_brier_sum':0,'base_hits':0,'follow_hits':0,'reverse_hits':0,'benchmark_net':Counter(),'skips':Counter(),'bins':defaultdict(lambda:[0,0,0])} for a in LABELS};peaks=Counter()
 begin=next((i for i,r in enumerate(rows) if r['_time']>=start),len(rows));source=rows[max(0,begin-s['warmup']):]
 for i,r in enumerate(source):
  if r['_time']>end:break
  for axis,engine in engines.items():
   engine.align(r);actual=engine.label(r)
   if r['_time']>=start:
    p=engine.predict()
    m=metrics[axis];m['evaluated']+=1;m['brier_sum']+=sum((v-int(k==actual))**2 for k,v in p['probabilities'].items())/len(engine.labels);m['base_brier_sum']+=sum((v-int(k==actual))**2 for k,v in p['baseline'].items())/len(engine.labels)
    item={'target_draw':r['id'],'time':r['draw_utc'],'axis':axis,'cutoff_draw':p['cutoff_draw'],'direction':p['direction'],'candidate':p['candidate'],'probabilities':p['probabilities'],'baseline':p['baseline'],'support':p['support'],'training_draws':p['training_draws'],'actual':actual,'reason':p['reason'],'stake':0,'pnl':0,'outcome':'skip','hit':None}
    if p['eligible']:
     hit=direction_hits(p['direction'],r['size'],r['parity']);paid=settlement(s['stake_cents'],p['direction'],r['total'],hit,odds);m['bets']+=1;m['hits']+=int(hit);m['wins']+=int(paid['outcome']=='win');m['refunds']+=int(paid['outcome']=='refund');m['net']+=paid['pnl'];m['investment']+=s['stake_cents'];peaks[axis]=max(peaks[axis],m['net']);m['max_drawdown']=max(m['max_drawdown'],peaks[axis]-m['net'])
     base=max(engine.labels,key=lambda v:p['baseline'][v]);last=engine.label(engine.recent[-1]);opposite={'大':'小','小':'大','单':'双','双':'单','大单':'小双','小双':'大单','大双':'小单','小单':'大双'}[last]
     for name,direction in (('base_hits',base),('follow_hits',last),('reverse_hits',opposite)):m['benchmark_net'][name]+=settlement(s['stake_cents'],direction,r['total'],direction_hits(direction,r['size'],r['parity']),odds)['pnl']
     m['base_hits']+=int(base==actual);m['follow_hits']+=int(last==actual);m['reverse_hits']+=int(opposite==actual);prob=p['probabilities'][p['direction']];bucket=min(9,int(prob*10));b=m['bins'][bucket];b[0]+=1;b[1]+=int(hit);b[2]+=prob
     item.update(stake=s['stake_cents'],pnl=paid['pnl'],outcome=paid['outcome'],hit=hit)
    else:m['skips'][p['reason']]+=1
    records.append(item)
   engine.observe(r)
  if on_progress and i%250==0:on_progress(i,len(source))
 summaries={}
 for a,m in metrics.items():
  summaries[a]={**{k:v for k,v in m.items() if k not in ('bins','brier_sum','base_brier_sum')},'skips':dict(m['skips']),'hit_rate':m['hits']/m['bets'] if m['bets'] else None,'roi':m['net']/m['investment'] if m['investment'] else None,'brier':m['brier_sum']/m['evaluated'] if m['evaluated'] else None,'baseline_brier':m['base_brier_sum']/m['evaluated'] if m['evaluated'] else None,'benchmarks':{k:m[k]/m['bets'] if m['bets'] else None for k in ('base_hits','follow_hits','reverse_hits')},'bins':[{'lower':k/10,'count':v[0],'mean_probability':v[2]/v[0],'hit_rate':v[1]/v[0]} for k,v in sorted(m['bins'].items())]}
 return summaries,records,{a:e.predict() for a,e in engines.items()}

class Research:
 def __init__(self,service):
  self.service=service;self.db=service.db;self.lock=threading.Lock();self.state={'status':'idle'}
  with self.db.tx() as c:
   c.execute('CREATE TABLE IF NOT EXISTS sequence_runs(id TEXT PRIMARY KEY,created TEXT NOT NULL,report TEXT NOT NULL)')
   c.execute('CREATE TABLE IF NOT EXISTS sequence_records(run_id TEXT NOT NULL,seq INTEGER NOT NULL,axis TEXT NOT NULL,record TEXT NOT NULL,PRIMARY KEY(run_id,seq))')
   c.execute('CREATE INDEX IF NOT EXISTS sequence_records_axis ON sequence_records(run_id,axis,seq)')
   c.execute('CREATE TABLE IF NOT EXISTS sequence_live(target_draw INTEGER NOT NULL,axis TEXT NOT NULL,created TEXT NOT NULL,prediction TEXT NOT NULL,actual TEXT,hit INTEGER,PRIMARY KEY(target_draw,axis))')
 def snapshot(self,start=None,end=None,warmup=20000):
  from contextlib import closing
  with closing(self.db.connect()) as c:
   c.execute('BEGIN')
   columns='SELECT id,draw_utc,a,b,c,total,size,parity FROM draws'
   if start is None:raw=list(reversed([dict(r) for r in c.execute(columns+' ORDER BY id DESC LIMIT ?',(warmup+200,))]))
   else:
    floor=c.execute('SELECT id FROM draws WHERE julianday(draw_utc)<julianday(?) ORDER BY id DESC LIMIT 1 OFFSET ?',(start.isoformat(),warmup-1)).fetchone()
    raw=[dict(r) for r in c.execute(columns+' WHERE id>=? AND julianday(draw_utc)<=julianday(?) ORDER BY id LIMIT 200001',(floor[0] if floor else 0,end.isoformat()))]
    if len(raw)>warmup+100000:raise ValueError('所选时间范围过大，请缩小范围')
   conflicts={r[0] for r in c.execute('SELECT draw_id FROM conflicts WHERE resolved=0')}
  return raw,conflicts
 def prepare(self,body):
  if not isinstance(body,dict) or set(body)-{'settings','start','end'}:raise ValueError('回测参数无效')
  s=settings(body.get('settings',{}))
  try:start=local(body['start']);end=local(body['end'])
  except (KeyError,TypeError,ValueError):raise ValueError('请选择有效的北京时间范围')
  if start>=end or end>datetime.now(timezone.utc) or start.year<2024:raise ValueError('时间范围无效，结束时间不能晚于当前时间')
  return s,start,end,copy.deepcopy(self.service.cfg['odds'])
 def execute(self,prepared):
  s,start,end,odds=prepared;raw,conflicts=self.snapshot(start,end,s['warmup']);rows,quality=clean(raw,conflicts);selected=[r for r in rows if start<=r['_time']<=end]
  if not 20<=len(selected)<=100000:raise ValueError(f'所选范围有{len(selected)}期有效开奖，须为20—100000期')
  def progress(n,total):self.state.update(percent=min(95,5+int(90*n/max(total,1))))
  summary,records,_=run(rows,s,odds,start,end,progress);key=uuid.uuid4().hex
  sha=hashlib.sha256(json.dumps([[r[k] for k in ('id','draw_utc','total')] for r in rows if r['_time']<=end]).encode()).hexdigest()
  selected_ids=[r['id'] for r in selected];missing=sum(max(0,b-a-1) for a,b in zip(selected_ids,selected_ids[1:]))
  report={'id':key,'created':utcnow(),'version':VERSION,'settings':s,'odds':odds,'start':start.isoformat(),'end':end.isoformat(),'coverage':{**quality,'selected_draws':len(selected),'first':selected_ids[0],'last':selected_ids[-1],'missing_periods':missing,'data_sha256':sha},'summary':summary,'note':'历史假设回放：每期先预测再加入该期开奖结果学习；缺期断开序列。相似样本存在重叠、并非独立证据；概率为统计估计，未证明预测优势。基准命中率在同一组实际模拟下注期上比较；Brier在全部评价期计算。金额固定，使用当前赔率，不改变真实订单。'}
  for offset in range(0,len(records),500):
   with self.db.tx() as c:c.executemany('INSERT INTO sequence_records VALUES(?,?,?,?)',[(key,i,records[i]['axis'],json.dumps(records[i],ensure_ascii=False,allow_nan=False)) for i in range(offset,min(offset+500,len(records)))])
  with self.db.tx() as c:c.execute('INSERT INTO sequence_runs VALUES(?,?,?)',(key,report['created'],json.dumps(report,ensure_ascii=False,allow_nan=False)))
  return report
 def request(self,body):
  prepared=self.prepare(body)
  if not self.lock.acquire(False):raise ValueError('已有序列回测正在运行，请等待完成')
  self.state={'status':'running','percent':1,'created':utcnow()}
  def worker():
   try:
    report=self.execute(prepared);self.state={'status':'done','percent':100,'run_id':report['id']}
   except Exception as e:self.state={'status':'error','error':str(e)}
   finally:self.lock.release()
  threading.Thread(target=worker,name='sequence-research',daemon=True).start();return dict(self.state)
 def page(self,q):
  action=q.get('action','meta')
  if action=='state':return dict(self.state)
  if action=='meta':
   bounds=self.db.query('SELECT MIN(draw_utc) start,MAX(draw_utc) end FROM draws')[0]
   runs=[{'id':r['id'],'created':r['created']} for r in self.db.query('SELECT id,created FROM sequence_runs ORDER BY created DESC LIMIT 30')]
   return {'defaults':DEFAULT,'bounds':bounds,'runs':runs,'state':self.state}
  if action=='preview':
   raw,conflicts=self.snapshot();rows,quality=clean(raw,conflicts);s=settings({});rows=rows[-s['warmup']:];engines={a:Engine(a,s) for a in LABELS}
   for r in rows:
    for e in engines.values():e.align(r);e.observe(r)
   reason='暂无有效开奖' if not rows else '最新开奖无效或存在冲突' if rows[-1]['id']!=max(r['id'] for r in raw) else '开奖数据过旧，暂停预测' if (datetime.now(timezone.utc)-rows[-1]['_time']).total_seconds()>210 else maintenance.block_reason(rows[-1],datetime.now(timezone.utc))
   cards={a:e.predict() for a,e in engines.items()}
   for p in cards.values():
    p['target_draw']=rows[-1]['id']+1 if rows else None
    if reason:p.update(direction=None,eligible=False,reason=reason)
   valid={r['id']:r for r in rows};created=utcnow()
   with self.db.tx() as c:
    for saved in c.execute('SELECT * FROM sequence_live WHERE actual IS NULL').fetchall():
     r=valid.get(saved['target_draw']);p=json.loads(saved['prediction'])
     if r and datetime.fromisoformat(saved['created'])<r['_time']:
      actual=r['size']+r['parity'] if saved['axis']=='combo' else r[saved['axis']]
      c.execute('UPDATE sequence_live SET actual=?,hit=? WHERE target_draw=? AND axis=?',(actual,int(p['direction']==actual) if p['direction'] else None,saved['target_draw'],saved['axis']))
    if not reason:
     for a,p in cards.items():c.execute('INSERT OR IGNORE INTO sequence_live(target_draw,axis,created,prediction) VALUES(?,?,?,?)',(p['target_draw'],a,created,json.dumps(p,ensure_ascii=False,allow_nan=False)))
    for a,p in cards.items():
     saved=c.execute('SELECT created,prediction FROM sequence_live WHERE target_draw=? AND axis=?',(p['target_draw'],a)).fetchone()
     if saved and not reason:cards[a]={**json.loads(saved['prediction']),'archived_at':saved['created']}
    online=[dict(r) for r in c.execute('SELECT axis,COUNT(hit) count,AVG(hit) hit_rate FROM sequence_live WHERE actual IS NOT NULL GROUP BY axis')]
   return {'cards':cards,'online':online,'quality':quality,'created':created,'note':'按默认3/5/8/10期序列及相似行情统计；页面请求时对有效目标期首次留档，后续不覆盖。线上核对仅计开奖前留档的判断。研究估计，不连接真实下单。'}
  if action!='result':raise ValueError('不支持的研究查询')
  axis=q.get('axis','size')
  if axis not in LABELS:raise ValueError('维度无效')
  key=q.get('id','');rows=self.db.query('SELECT report FROM sequence_runs WHERE id=?',(key,))
  if not rows:raise ValueError('回测结果不存在')
  total=self.db.query('SELECT COUNT(*) n FROM sequence_records WHERE run_id=? AND axis=?',(key,axis))[0]['n'];pages=max(1,(total+49)//50);page=max(1,min(pages,int(q.get('page',1))))
  records=[json.loads(r['record']) for r in self.db.query('SELECT record FROM sequence_records WHERE run_id=? AND axis=? ORDER BY seq DESC LIMIT 50 OFFSET ?',(key,axis,(page-1)*50))]
  return {'report':json.loads(rows[0]['report']),'rows':records,'page':page,'pages':pages,'total':total}
