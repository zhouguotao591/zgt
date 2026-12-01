"""Versioned sizing policies. Progress belongs to a robot subscription, not a signal."""
import json
from .model import utcnow, rounded_ratio
from . import amount_bands

SCHEMA='''
CREATE TABLE IF NOT EXISTS money_plans(id INTEGER PRIMARY KEY,name TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 1,version INTEGER NOT NULL DEFAULT 1,settings TEXT NOT NULL,archived INTEGER NOT NULL DEFAULT 0,created TEXT NOT NULL,updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS money_plan_versions(plan_id INTEGER,version INTEGER,settings TEXT NOT NULL,created TEXT NOT NULL,PRIMARY KEY(plan_id,version));
CREATE TABLE IF NOT EXISTS money_plan_states(subscription_id INTEGER PRIMARY KEY,plan_id INTEGER NOT NULL,version INTEGER NOT NULL,last_order INTEGER NOT NULL DEFAULT 0,state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS money_plan_type_states(subscription_id INTEGER NOT NULL,previous_type TEXT NOT NULL,plan_id INTEGER NOT NULL,version INTEGER NOT NULL,last_order INTEGER NOT NULL DEFAULT 0,state TEXT NOT NULL,PRIMARY KEY(subscription_id,previous_type));
'''

def initialize(c):
 for sql in SCHEMA.split(';'):
  if sql.strip():c.execute(sql)
 for table,cols in [('robot_subscriptions',[('money_plan_id','INTEGER')]),('robot_outbox',[('subscription_id','INTEGER'),('money_plan_snapshot','TEXT')])]:
  fields={r[1] for r in c.execute('PRAGMA table_info('+table+')')}
  for name,kind in cols:
   if name not in fields:c.execute('ALTER TABLE '+table+' ADD COLUMN '+name+' '+kind)
 c.execute('CREATE INDEX IF NOT EXISTS robot_outbox_subscription ON robot_outbox(subscription_id,id)')

DEFAULTS=dict(mode='fixed',base_cents=10000,loss_increment_cents=10000,win_decrement_cents=10000,multiplier_hundredths=200,max_increase_steps=0,max_decrease_steps=0,min_cents=100,max_cents=2000000,stake_floor='market')
DEFAULTS.update(amount_bands.ZERO)

def validate(value):
 if not isinstance(value,dict) or set(value)-set(DEFAULTS)-{'reset_basis'}:raise ValueError('金额方案参数无效')
 s={**DEFAULTS,'reset_basis':'cumulative',**value}
 if s['reset_basis'] not in ('cumulative','amount'):raise ValueError('回归计算方式无效')
 if s['reset_basis']=='amount' and s['mode']!='adjust':raise ValueError('净金额回归仅适用于赢减亏加模式')
 if s['mode'] not in ('fixed','additive','multiply','adjust'):raise ValueError('金额模式无效')
 for k in ('base_cents','min_cents','max_cents','loss_increment_cents','win_decrement_cents'):
  if type(s[k])!=int or not (100 if k in ('base_cents','min_cents','max_cents') else 0)<=s[k]<=2000000 or s[k]%100:raise ValueError('金额须为整数U，单笔范围1—20000U')
 if not s['min_cents']<=s['base_cents']<=s['max_cents']:raise ValueError('须满足最低金额 ≤ 基础金额 ≤ 最高金额')
 if type(s['multiplier_hundredths'])!=int or not 100<=s['multiplier_hundredths']<=10000:raise ValueError('亏后倍数须为1—100')
 for k in ('max_increase_steps','max_decrease_steps'):
  if type(s[k])!=int or not 0<=s[k]<=100000:raise ValueError('累计次数须为0—100000，0不限')
 amount_bands.validate(s)
 if any(s[k] for k in amount_bands.FIELDS) and s['mode']!='adjust':raise ValueError('特殊金额区间仅适用于赢减亏加模式')
 if any(s[k]%100 or s[k]>2000000 for k in amount_bands.FIELDS):raise ValueError('区间金额须为整数U，最高20000U')
 if s['stake_floor'] not in ('market','base'):raise ValueError('最低金额口径无效')
 return s

def listing(service):
 rows=service.db.query('SELECT * FROM money_plans WHERE archived=0 ORDER BY id DESC')
 for r in rows:
  r['settings']=json.loads(r['settings']);r['subscriptions']=service.db.query('SELECT COUNT(*) n FROM robot_subscriptions WHERE money_plan_id=? AND enabled=1',(r['id'],))[0]['n']
 return {'rows':rows,'note':'每个机器人订阅独立推进；仅确认执行并结算的订单推进金额。修改方案后下笔从基础金额开始，已有任务使用原金额。'}

def save(service,body,user,ip):
 from .robot_accounts import integer,label,conflict
 key=body.get('id');action=body.get('action','save');now=utcnow()
 with service.lock,service.db.tx() as c:
  old=c.execute('SELECT * FROM money_plans WHERE id=? AND archived=0',(key,)).fetchone() if key else None
  if key:
   integer(key,'金额方案ID')
   if not old:raise ValueError('金额方案不存在')
   if body.get('version')!=old['version']:conflict()
  if action=='archive':
   if not old:raise ValueError('金额方案不存在')
   if c.execute('SELECT 1 FROM robot_subscriptions WHERE money_plan_id=? AND enabled=1',(key,)).fetchone():raise ValueError('请先解除有效订阅再删除金额方案')
   c.execute('UPDATE money_plans SET archived=1,enabled=0,version=version+1,updated=? WHERE id=?',(now,key))
  elif action=='save':
   name=label(body.get('name'));settings=validate(body.get('settings'));enabled=body.get('enabled',True)
   if type(enabled)!=bool:raise ValueError('启用状态无效')
   encoded=json.dumps(settings,ensure_ascii=False)
   if old:
    version=old['version']+1;c.execute('UPDATE money_plans SET name=?,enabled=?,version=?,settings=?,updated=? WHERE id=?',(name,int(enabled),version,encoded,now,key))
   else:
    if c.execute('SELECT COUNT(*) FROM money_plans WHERE archived=0').fetchone()[0]>=200:raise ValueError('最多200个金额方案')
    version=1;key=c.execute('INSERT INTO money_plans(name,enabled,settings,created,updated) VALUES(?,?,?,?,?)',(name,int(enabled),encoded,now,now)).lastrowid
   c.execute('INSERT INTO money_plan_versions VALUES(?,?,?,?)',(key,version,encoded,now))
  else:raise ValueError('金额方案操作无效')
  if user:service.auth.audit(c,user['id'],'money_plan_'+action,key,ip,{'version':body.get('version')})
 return {'ok':True,'id':key}

def available(c,key):
 row=c.execute('SELECT * FROM money_plans WHERE id=? AND enabled=1 AND archived=0',(key,)).fetchone()
 if not row:raise ValueError('请选择已启用的金额方案')
 return row

def advance(state,s,order):
 """Apply the plan's cumulative-count or net-amount reset rule after settlement."""
 if order['outcome'] not in ('win','loss'):return state
 win=order['outcome']=='win';stake=order.get('original_stake') or order['stake'];mode=s['mode'];state=dict(state)
 if mode=='fixed':next_stake=s['base_cents']
 elif mode in ('additive','multiply'):
  next_stake=s['base_cents'] if win else stake+s['loss_increment_cents'] if mode=='additive' else rounded_ratio(stake,s['multiplier_hundredths'])
 else:
  loss_increment,win_decrement=amount_bands.adjustments(stake,s,state)
  next_stake=stake-win_decrement if win else stake+loss_increment
 if mode=='adjust' and s.get('reset_basis')=='amount':
  upper=s['base_cents']+s['max_increase_steps']*s['loss_increment_cents']
  lower=s['base_cents']-s['max_decrease_steps']*s['win_decrement_cents']
  reached_upper=s['max_increase_steps']>0 and s['loss_increment_cents']>0 and stake>=upper
  reached_lower=s['max_decrease_steps']>0 and s['win_decrement_cents']>0 and stake<=lower
  if reached_upper or reached_lower:
   next_stake=s['base_cents'];state.pop('amount_band',None)
  difference=next_stake-s['base_cents']
  state.update(increases=max(0,difference)//s['loss_increment_cents'] if s['loss_increment_cents'] else 0,
               decreases=max(0,-difference)//s['win_decrement_cents'] if s['win_decrement_cents'] else 0)
 elif mode!='fixed':
  field='decreases' if win and mode=='adjust' else 'increases' if not win else None
  if field and ((win_decrement if mode=='adjust' else s['win_decrement_cents'])>0 if field=='decreases' else s['multiplier_hundredths']>100 if mode=='multiply' else (loss_increment if mode=='adjust' else s['loss_increment_cents'])>0):
   state[field]=state.get(field,0)+1;cap=s['max_decrease_steps' if field=='decreases' else 'max_increase_steps']
   if cap and state[field]>=cap:
    next_stake=s['base_cents'];state.update(increases=0,decreases=0);state.pop('amount_band',None)
 floor=max(s['min_cents'],s['base_cents'] if s['stake_floor']=='base' else 100)
 state['next_cents']=max(floor,min(s['max_cents'],((next_stake+99)//100)*100))
 return state

class AwaitingSettlement(ValueError):
 pass


def _progression_order(c,order):
 """Return the original strategy result while leaving member accounting untouched."""
 order=dict(order)
 original=order.get('original_stake')
 if original is None:
  batch=c.execute('SELECT b.request FROM robot_batches b JOIN robot_batch_items i ON i.batch_id=b.id WHERE i.outbox_id=?',(order['outbox_id'],)).fetchone()
  if batch:
   netting=json.loads(batch['request']).get('netting')
   item=next((item for item in netting.get('orders',[]) if item.get('outbox_id')==order['outbox_id']),None) if netting else None
   if item:original=item.get('original_cents')
 if original is not None:
  order['original_stake']=original;order['stake']=original
 if order.get('outcome')!='offset':return order
 draw=c.execute("""SELECT d.* FROM draws d WHERE d.id=? AND d.verification IN ('full_keno','crosschecked_abc')
  AND julianday(d.draw_utc)<=julianday(?)
  AND NOT EXISTS(SELECT 1 FROM conflicts x WHERE x.draw_id=d.id AND x.resolved=0)""",
  (order['target_draw'],utcnow())).fetchone()
 if not draw:return None
 from .model import direction_hits,settlement
 original=order.get('original_stake') or order['stake']
 if original<=0:return None
 odds=json.loads(order['odds_json']) if order.get('odds_json') else {}
 hit=direction_hits(order['direction'],draw['size'],draw['parity'],draw)
 paid=settlement(original,order['direction'],draw['total'],hit,odds)
 order.update(stake=original,outcome=paid['outcome'])
 return order


def quote(c,subscription,target_draw=None,previous_type=None):
 plan=available(c,subscription['money_plan_id']);sid=subscription['id']
 if previous_type is not None:
  from .previous_types import TYPES
  if previous_type not in TYPES:raise ValueError('无效的上期跟随类型')
  raw=c.execute('SELECT * FROM money_plan_type_states WHERE subscription_id=? AND previous_type=?',(sid,previous_type)).fetchone()
 else:raw=c.execute('SELECT * FROM money_plan_states WHERE subscription_id=?',(sid,)).fetchone()
 # Untyped historical open orders conservatively block newly split types.
 scope=" AND (json_extract(b.money_plan_snapshot,'$.previous_type')=? OR json_extract(b.money_plan_snapshot,'$.previous_type') IS NULL)" if previous_type is not None else ''
 query_args=(sid,target_draw,previous_type) if previous_type is not None else (sid,target_draw)
 # Known orders from earlier draws retain their exposure without blocking sizing.
 unresolved=c.execute("""SELECT 1 FROM robot_outbox b LEFT JOIN member_orders o ON o.outbox_id=b.id
 LEFT JOIN robot_execution e ON e.outbox_id=b.id WHERE b.subscription_id=? AND b.is_test=0
 AND NOT (b.target_draw < COALESCE(?,b.target_draw) AND (o.id IS NOT NULL OR COALESCE(e.status,'') IN ('submitted','executed')))
 AND (o.status='pending' OR o.id IS NULL AND (
  e.status IN ('unconfirmed','submitted','awaiting','executed')
  OR b.status IN ('pending','retry','sending','sent') AND COALESCE(e.status,'') NOT IN ('rejected','failed','timeout','expired','cancelled','calibrated','draw_settled')
 ))"""+scope+' LIMIT 1',query_args).fetchone()
 if unresolved:raise AwaitingSettlement('上一笔执行或结算尚未确认，金额进度等待核对')
 scope=" AND json_extract(b.money_plan_snapshot,'$.previous_type')=?" if previous_type is not None else ''
 args=(sid,previous_type) if previous_type is not None else (sid,)
 s=json.loads(plan['settings'])
 if not raw or raw['plan_id']!=plan['id'] or raw['version']!=plan['version']:
  last=c.execute('SELECT COALESCE(MAX(o.id),0) FROM member_orders o JOIN robot_outbox b ON b.id=o.outbox_id WHERE b.subscription_id=?'+scope,args).fetchone()[0];state={'next_cents':s['base_cents'],'increases':0,'decreases':0}
 else:
  last=raw['last_order'];state=json.loads(raw['state'])
  query_args=(sid,last,previous_type) if previous_type is not None else (sid,last)
  for order in c.execute("SELECT o.* FROM member_orders o JOIN robot_outbox b ON b.id=o.outbox_id WHERE b.subscription_id=? AND o.id>? AND o.status IN ('settled','void')"+scope+' ORDER BY o.id',query_args).fetchall():
   progressed=_progression_order(c,order)
   if progressed is None:break
   state=advance(state,s,progressed);last=order['id']
 if previous_type is not None:
  c.execute('INSERT INTO money_plan_type_states VALUES(?,?,?,?,?,?) ON CONFLICT(subscription_id,previous_type) DO UPDATE SET plan_id=excluded.plan_id,version=excluded.version,last_order=excluded.last_order,state=excluded.state',(sid,previous_type,plan['id'],plan['version'],last,json.dumps(state)))
 else:
  c.execute('INSERT INTO money_plan_states VALUES(?,?,?,?,?) ON CONFLICT(subscription_id) DO UPDATE SET plan_id=excluded.plan_id,version=excluded.version,last_order=excluded.last_order,state=excluded.state',(sid,plan['id'],plan['version'],last,json.dumps(state)))
 snapshot={'id':plan['id'],'name':plan['name'],'version':plan['version'],'settings':s,'state':state}
 if previous_type is not None:snapshot['previous_type']=previous_type
 return state['next_cents'],json.dumps(snapshot,ensure_ascii=False)
