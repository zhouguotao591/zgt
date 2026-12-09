"""Hourly minority windows and independently configurable majority followers."""
import copy,json,uuid
from collections import Counter
from . import win_pause,maintenance,amount_bands
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from .model import money,utcnow,previous_direction,settlement,rounded_ratio,stake_limit_reason,DIRECTION_AXES,direction_hits
from .trend_strategy import risk_reason,signal,progress
from .strategy_capital import sync_capital
from .algorithm_hall import BY_ID,VERIFIED,predict,ranked_algorithms,RollingRanking,ALGORITHMS_PER_AXIS
PREVIOUS_AMOUNT_KINDS=('previous','algorithm','algorithm_rank')
KINDS=('hourly','majority','previous','single','algorithm','algorithm_rank','combo_reverse','pattern_alert');BJ=ZoneInfo('Asia/Shanghai')
def defaults(cfg,kind,axis='size'):
 if kind=='pattern_alert':
  from .pattern_alert import defaults as pattern_defaults
  return pattern_defaults(cfg,axis)
 value={'strategy_type':kind,'axis':axis,'direction':None,'win_limit':5 if kind=='majority' else 0,'pause_draws':20,'win_loss_difference_limit':0,'observe_hours':2,'hour_difference':5,'follow_hours':2,'lookback':20,'base_cents':10000,'loss_increment_cents':0,'multiplier_hundredths':100,'stake_mode':'fixed','max_losses':3,'initial_balance':cfg['simulation']['initial_balance'],**{k:cfg['simulation'][k] for k in ('daily_loss_limit','max_drawdown','max_stake')}}
 if kind=='single':value.update(direction='单',axis='parity',stake_mode='fixed',win_limit=0,base_cents=cfg['simulation']['fixed']['base_cents'])
 if kind=='single':value.update(stake_mode='adjust',win_decrement_cents=0,stake_floor='market',max_increase_steps=0,max_decrease_steps=0)
 if kind in PREVIOUS_AMOUNT_KINDS:value.update(win_decrement_cents=0,stake_floor='market',max_stake=20000,win_limit=0,max_increase_steps=0,max_decrease_steps=0)
 if kind in (*PREVIOUS_AMOUNT_KINDS,'single'):value.update(amount_bands.ZERO)
 if kind=='algorithm_rank':value.update(rank_position=1,rank_window=20)
 if kind=='previous':value['previous_types']=None
 if kind=='algorithm':value.update(algorithm_follow_draws=20,algorithm_difference_limit=0,algorithm_cooldown_rounds=0)
 if kind=='combo_reverse':
  from .combo_reverse import FILTER_DEFAULTS
  value.update(axis='combo',run_length=3,follow_draws=5,stake_mode='additive',max_losses=0,loss_stages=None,**FILTER_DEFAULTS)
 return value

def adjusts_amount(settings):return settings.get('strategy_type') in PREVIOUS_AMOUNT_KINDS or (settings.get('strategy_type')=='single' and settings.get('stake_mode')=='adjust')

def algorithm_signal(history,settings,state,target,hidden):
 if target<=state.get('algorithm_resume_after',0):
  return None,[],'算法跟随轮间暂停'
 rows=[r for r in history[-200:] if r.get('verification') in VERIFIED]
 if not rows or rows[-1]['id']!=target-1:
  return None,[],'最新开奖尚未核验'
 keys=state.get('algorithm_ids',[])
 rerank=not keys or any(key in hidden or key not in BY_ID for key in keys) or target>state.get('algorithm_round_end',0)
 if rerank:
  keys=ranked_algorithms(rows,settings['axis'],hidden,5)
  if not keys:return None,[],'暂无可跟随的上架算法'
 predictions=[{'id':key,'prediction':predict(rows,BY_ID[key])[0]} for key in keys]
 counts=Counter(p['prediction'] for p in predictions if p['prediction'])
 if not counts:return None,[],'前五算法本期无有效预测，跳过'
 votes=counts.most_common()
 if len(votes)>1 and votes[0][1]==votes[1][1]:return None,[],'前五算法本期票数相同，跳过'
 direction=votes[0][0]
 if rerank:
  state.pop('algorithm_id',None)
  state.update(algorithm_ids=keys,algorithm_round_end=target+settings['algorithm_follow_draws']-1,
               algorithm_difference=0,attempt=0,cycle=state.get('cycle',0)+1)
 reason='近20期胜率前五投票：'+'，'.join(f'{side}{count}票' for side,count in votes)+'，跟随'+direction
 return direction,[{'algorithm_ids':keys,'predictions':predictions,'votes':dict(counts),'cutoff_draw':target-1,'reason':reason}],reason

def rank_signal(history,settings,state,target,hidden,ranker=None):
 rows=[r for r in history if r['id']<target and r.get('verification') in VERIFIED]
 if not rows or rows[-1]['id']!=target-1:return None,[],'排名观察窗口缺期或尚未核验'
 if (ranker.observed if ranker else len(rows))<settings['rank_window']:return None,[],'排名观察窗口预热'
 ranking=(ranker or RollingRanking(settings['axis'],settings['rank_window'],hidden)).update(rows)
 position=settings['rank_position']
 if len(ranking)<position:return None,[],'有效算法数量不足所选排名'
 key,rate,count=ranking[position-1]
 direction,why=predict(rows,BY_ID[key])
 if not direction:return None,[],'所选排名算法：'+why
 if not state.get('cycle'):state['cycle']=1
 reason=f"近{settings['rank_window']}期胜率排名第{position}名：{BY_ID[key]['name']}，胜率{rate:.2%}（有效{count}期）"
 return direction,[{'algorithm_ids':[key],'predictions':[{'id':key,'prediction':direction}],'votes':{direction:1},'rank':position,'rank_window':settings['rank_window'],'rate':rate,'cutoff_draw':target-1,'reason':reason}],reason

def settle_algorithm_round(state,settings,outcome,target):
 difference=state.get('algorithm_difference',0)+int(outcome=='win')-int(outcome=='loss')
 state['algorithm_difference']=difference
 limit=settings['algorithm_difference_limit']
 if limit and abs(difference)>=limit:
  state.pop('algorithm_id',None)
  state.pop('algorithm_ids',None)
  state['algorithm_resume_after']=target+settings['algorithm_follow_draws']*settings['algorithm_cooldown_rounds']
  return True
 return target>=state.get('algorithm_round_end',target)

def previous_amount(stake,outcome,settings,state=None):
 state=state if state is not None else {}
 base=settings['base_cents'];floor=base if settings['stake_floor']=='base' else 100
 # Adjustment counts belong to one amount cycle, not a consecutive win/loss
 # streak. Start the revised counting rule cleanly for old persisted states.
 if state.get('adjustment_count_version')!=2:
  state.update(increase_steps=0,decrease_steps=0,adjustment_count_version=2)
 if outcome not in ('win','loss'):
  return stake
 increasing=outcome=='loss';key='increase_steps' if increasing else 'decrease_steps'
 loss_increment,win_decrement=amount_bands.adjustments(stake,settings,state)
 amount=stake+loss_increment if increasing else max(floor,stake-win_decrement)
 adjustment=loss_increment if increasing else win_decrement
 if adjustment==0:return amount
 limit=settings.get('max_increase_steps' if increasing else 'max_decrease_steps',0)
 state[key]=state.get(key,0)+1
 if limit and state[key]>=limit:
  state.update(increase_steps=0,decrease_steps=0);state.pop('amount_band',None);return base
 return amount

def validate(cfg,value):
 if isinstance(value,dict) and value.get('strategy_type')=='pattern_alert':
  from .pattern_alert import validate as pattern_validate
  return pattern_validate(cfg,value)
 if not isinstance(value,dict):raise ValueError('策略参数必须是对象')
 if value.get('strategy_type')=='previous':
  from .previous_types import validate_types
  value={'previous_types':None,**value}
  if value['previous_types'] is not None:
   validate_types(value['previous_types'])
   value={**value,'direction':None}
 if value.get('strategy_type')=='combo_reverse':
  from .combo_reverse import FILTER_DEFAULTS
  value={'loss_stages':None,**FILTER_DEFAULTS,**value}
 value={**{'direction':None,'win_limit':5 if value.get('strategy_type')=='majority' else 0,'pause_draws':20,'win_loss_difference_limit':0},**value}
 win_pause.validate(value['win_limit'],value['pause_draws'],value.get('win_loss_difference_limit',0))
 if value.get('strategy_type')=='single':value={**{'win_decrement_cents':0,'stake_floor':'market','max_increase_steps':0,'max_decrease_steps':0},**value}
 if value.get('strategy_type') in PREVIOUS_AMOUNT_KINDS:value={**{'max_increase_steps':0,'max_decrease_steps':0},**value}
 if value.get('strategy_type') in (*PREVIOUS_AMOUNT_KINDS,'single'):
  value={**amount_bands.ZERO,**value};amount_bands.validate(value)
  if value['strategy_type'] in PREVIOUS_AMOUNT_KINDS and any(value[k] for k in amount_bands.FIELDS):raise ValueError('高低金额区间请在金额配置管理中设置，再由机器人订阅选择金额方案')
 expected=set(defaults(cfg,value.get('strategy_type','hourly')))
 if set(value)!=expected:raise ValueError('跟随策略参数不完整或包含未知字段')
 direction=value['direction'];axis=value['axis'];single=value['strategy_type']=='single'
 if value['strategy_type'] not in KINDS or axis not in (('combo',) if value['strategy_type']=='combo_reverse' else ('size','parity','combo','a','b','c') if value['strategy_type']=='previous' else ('size','parity','combo') if single else ('size','parity')):raise ValueError('策略类型或维度无效')
 if value['strategy_type']=='combo_reverse':
  if type(value['prior_opposite_draws']) is not int or not 0<=value['prior_opposite_draws']<=1000:raise ValueError('连续组合前排除相反组合的期数须为0—1000，0表示关闭')
  if type(value['round_stop_cents']) is not int or not 0<=value['round_stop_cents']<=1000000000000:raise ValueError('单笔达额结束本轮金额须为非负整数分，0表示关闭')
  from .combo_reverse import OPPOSITE
  combos=value['entry_combos']
  if not isinstance(combos,list) or not 1<=len(combos)<=4 or any(not isinstance(x,str) or x not in OPPOSITE for x in combos) or len(set(combos))!=len(combos):raise ValueError('请至少选择一种入场组合，不能重复或包含未知组合')
  from .combo_reverse import validate_stages
  validate_stages(value['loss_stages'])
  for field in ('confirmation_filter','trend_filter'):
   if type(value[field]) is not bool:raise ValueError('过滤开关须为布尔值')
  if type(value['trend_lookback']) is not int or not 2<=value['trend_lookback']<=1000:raise ValueError('趋势观察期数须为2—1000')
  if type(value['trend_threshold_percent']) is not int or not 51<=value['trend_threshold_percent']<=100:raise ValueError('强趋势占比阈值须为51—100%的整数')
  for field in ('run_length','follow_draws'):
   if type(value[field]) is not int or not 1<=value[field]<=1000:raise ValueError('连续次数及最多下注期数须为1—1000')
  if direction is not None or value['stake_mode'] not in ('additive','multiply'):raise ValueError('组合连开反买须自动选择方向，并使用固定加额或比例加额')
 if single or direction is not None:
  if not isinstance(direction,str) or DIRECTION_AXES.get(direction)!=axis:raise ValueError('请选择与策略维度匹配的开单方向')
 if value['strategy_type']=='algorithm_rank':
  if value['direction'] is not None:raise ValueError('算法排名跟随只选择大小或单双类型')
  for field,maximum in [('rank_position',ALGORITHMS_PER_AXIS),('rank_window',10000)]:
   if type(value[field]) is not int or not 1<=value[field]<=maximum:raise ValueError(f'排名须为1—{ALGORITHMS_PER_AXIS}，排名统计期数须为1—10000')
 if value['strategy_type']=='algorithm':
  if value['direction'] is not None:raise ValueError('算法跟随只选择大小或单双类型')
  for field,minimum,maximum in [('algorithm_follow_draws',1,1000),('algorithm_difference_limit',0,1000),('algorithm_cooldown_rounds',0,1000)]:
   if type(value[field]) is not int or not minimum<=value[field]<=maximum:raise ValueError('算法跟随轮次或胜负差值参数无效')
 for k in ('observe_hours','hour_difference','follow_hours','lookback','base_cents','loss_increment_cents','multiplier_hundredths','max_losses'):
  if type(value[k]) is not int:raise ValueError('期数、小时和金额分必须为整数')
 if not 1<=value['observe_hours']<=24 or not 1<=value['hour_difference']<=30 or not 1<=value['follow_hours']<=24:raise ValueError('观察/跟随小时数须为1—24，小时差值须为1—30')
 if not 2<=value['lookback']<=1000 or not 0<=value['max_losses']<=10:raise ValueError('观察期数或连亏重置次数无效')
 if value['stake_mode'] not in (('fixed','additive','multiply','adjust') if value['strategy_type']=='single' else ('fixed','additive','multiply')) or value['loss_increment_cents']<0 or not 100<=value['multiplier_hundredths']<=500:raise ValueError('金额递增设置无效')
 from decimal import Decimal
 for k in ('initial_balance','daily_loss_limit','max_drawdown','max_stake'):
  try:
   x=Decimal(str(value[k]))
   if not x.is_finite() or x<0 or (k in ('initial_balance','max_stake') and x==0):raise ValueError('资金参数须为有限正数')
  except (ArithmeticError,TypeError):raise ValueError('资金参数无效')
 if stake_limit_reason(value['base_cents'],cfg['odds']) or value['base_cents']>money(value['max_stake']):raise ValueError('基础金额超过玩法或账户上限')
 if value['strategy_type'] in (*PREVIOUS_AMOUNT_KINDS,'single'):
  for field in ('max_increase_steps','max_decrease_steps'):
   if type(value[field]) is not int or not 0<=value[field]<=1000:raise ValueError('累计加减额期数须为0—1000，0表示不限')
  if type(value['win_decrement_cents'])!=int or value['win_decrement_cents']<0 or value['stake_floor'] not in ('base','market'):raise ValueError('赢后减额或最低金额设置无效')
 return copy.deepcopy(value)
def save(service,body):
 if 'previous_types' in body:
  body=copy.deepcopy(body)
  if not isinstance(body.get('settings'),dict) or body['settings'].get('strategy_type')!='previous':raise ValueError('多选下单类型仅适用于上期跟随策略')
  from .previous_types import validate_types
  validate_types(body['previous_types'])
  body['settings']['previous_types']=body.pop('previous_types')
 from .strategy_delete import require_available
 require_available(service.db,body.get("id"))
 name=body.get('name','')
 if not isinstance(name,str) or not 1<=len(name.strip())<=60:raise ValueError('策略名称需要1—60个字符')
 value=validate(service.cfg,body.get('settings'));key=body.get('id')
 with service.lock,service.db.tx() as c:
  require_available(service.db,body.get("id"))
  return save_in_transaction(service,c,body,value)

def save_in_transaction(service,c,body,value):
 name=body['name'];key=body.get('id')
 if key:
  old=c.execute('SELECT * FROM custom_strategies WHERE id=?',(key,)).fetchone()
  if not old or json.loads(old['settings']).get('strategy_type')!=value['strategy_type']:raise ValueError('策略不存在或类型不匹配')
  if old['enabled']:raise ValueError('请先停用策略再编辑参数')
  if c.execute("SELECT 1 FROM custom_orders WHERE strategy=? AND status='pending'",(key,)).fetchone():raise ValueError('请等待已有订单结算后再编辑')
  state={'cycle':json.loads(old['state']).get('cycle',0)+1}
  c.execute('UPDATE custom_strategies SET name=?,settings=?,state=? WHERE id=?',(name.strip(),json.dumps(value,ensure_ascii=False),json.dumps(state),key))
  sync_capital(c,key,value['initial_balance'])
 else:
  if c.execute('SELECT COUNT(*) FROM custom_strategies WHERE id NOT IN (SELECT id FROM deleted_strategies)').fetchone()[0]>=100:raise ValueError('最多添加100条策略')
  key='custom_'+uuid.uuid4().hex;initial=money(value['initial_balance'])
  c.execute('INSERT INTO custom_strategies(id,name,settings,balance,initial_balance,peak,created) VALUES(?,?,?,?,?,?,?)',(key,name.strip(),json.dumps(value,ensure_ascii=False),initial,initial,initial,utcnow()))
 c.execute('INSERT INTO strategy_edits(strategy,created,settings) VALUES(?,?,?)',(key,utcnow(),json.dumps({'name':name.strip(),'settings':value},ensure_ascii=False)))
 return {'ok':True,'id':key}
def next_stake(settings,losses):
 base=settings['base_cents']
 if settings['stake_mode']=='fixed':return base
 if settings['stake_mode']=='additive':return base+settings['loss_increment_cents']*losses
 for _ in range(losses):base=rounded_ratio(base,settings['multiplier_hundredths'])
 return base
def settle_one(c,o,r,a):
 plan=json.loads(o['strategy_json']);settings=plan['settings'];root=json.loads(a['state']);selection=plan.get('previous_type');state=root.setdefault('type_states',{}).get(selection,{}) if selection else root;hit=direction_hits(o['direction'],r['size'],r['parity'],r);paid=settlement(o['stake'],o['direction'],r['total'],hit,json.loads(o['odds_json']));balance=a['balance']+paid['credit'];losses,reset=progress(state.get('losses',0),hit,settings['max_losses'])
 if adjusts_amount(settings):
  losses=0 if paid['outcome']=='win' else state.get('losses',0)+int(paid['outcome']=='loss')
  state['next_stake']=previous_amount(o['stake'],paid['outcome'],settings,state)
 state.update(losses=losses,last_settled_draw=o['target_draw'],last_direction=o['direction'],attempt=o['step'])
 if settings['strategy_type']=='combo_reverse':
  from .combo_reverse import settled
  settled(state,settings,paid['outcome'],o['stake'],o['step'],o['target_draw'])
 if settings['strategy_type']=='algorithm':settle_algorithm_round(state,settings,paid['outcome'],o['target_draw'])
 if settings['strategy_type']=='pattern_alert':
  from .pattern_alert import settled as pattern_settled
  pattern_settled(state,settings,paid['outcome'],o['step'],o['target_draw'])
 if settings['strategy_type'] in ('majority','single') and not adjusts_amount(settings):
  if reset:state['cycle']=state.get('cycle',1)+1
 win_pause.settled(state,paid['outcome'],o['target_draw'],settings.get('win_limit',5 if settings['strategy_type']=='majority' else 0),settings.get('pause_draws',20), settings.get('win_loss_difference_limit',0))
 if (state.get('difference_paused',False) or state.get('pause_until',0)>o['target_draw']) and settings['strategy_type']=='hourly':state.update(active=False,follow_end=None)
 c.execute("UPDATE custom_orders SET status='settled',pnl=?,hit=?,outcome=?,total=?,settled=? WHERE id=?",(paid['pnl'],int(hit),paid['outcome'],r['total'],utcnow(),o['id']))
 c.execute('INSERT INTO custom_ledger(strategy,order_id,created,kind,amount,balance) VALUES(?,?,?,?,?,?)',(o['strategy'],o['id'],utcnow(),'settle',paid['credit'],balance))
 if selection:root['type_states'][selection]=state
 c.execute('UPDATE custom_strategies SET balance=?,peak=MAX(peak,?),state=? WHERE id=?',(balance,balance,json.dumps(root,ensure_ascii=False),o['strategy']))
def hourly_signal(history,hour,settings,known_at=None):
 """Use only fully closed Beijing hours, with contiguous raw IDs and boundary coverage."""
 hour=hour.astimezone(BJ).replace(minute=0,second=0,microsecond=0);start=hour-timedelta(hours=settings['observe_hours']);known_at=known_at or hour
 timed=[]
 for r in history:
  if not r.get('draw_utc'):continue
  t=datetime.fromisoformat(r['draw_utc'])
  if t.tzinfo is None:continue
  if r.get('first_seen') and datetime.fromisoformat(r['first_seen'])>known_at:continue
  timed.append((r,t.astimezone(BJ)))
 before=[x for x in timed if x[1]<start];window=[x for x in timed if start<=x[1]<hour]
 if not before or not window:return None,[],'观察小时数据不足'
 chain=[before[-1],*window]
 if any(b[0]['id']!=a[0]['id']+1 or not (0<(b[1]-a[1]).total_seconds()<=240 or maintenance.covered_gap(a[1],b[1])) for a,b in zip(chain,chain[1:])):return None,[],'观察小时存在缺期或时间间隔异常'
 labels=('大','小') if settings['axis']=='size' else ('单','双');evidence=[];directions=[]
 for i in range(settings['observe_hours']):
  begin=start+timedelta(hours=i);end=begin+timedelta(hours=1);bucket=[x for x in window if begin<=x[1]<end]
  if not bucket or not maintenance.hour_start_covered(begin,bucket[0][1]) or (end-bucket[-1][1]).total_seconds()>240:return None,evidence,'观察小时覆盖不完整'
  counts={v:sum(r[settings['axis']]==v for r,_ in bucket) for v in labels};difference=abs(counts[labels[0]]-counts[labels[1]]);minority=min(labels,key=counts.get)
  evidence.append({'hour':begin.isoformat(),'counts':counts,'difference':difference,'minority':minority,'first':bucket[0][0]['id'],'last':bucket[-1][0]['id']})
  if difference<settings['hour_difference']:return None,evidence,'每小时差值未达到阈值'
  directions.append(minority)
 if len(set(directions))!=1:return None,evidence,'连续小时少数方向不一致'
 return directions[0],evidence,''
def target_time(c,target):
 r=c.execute("SELECT value FROM runtime_state WHERE key='draw_timer'").fetchone()
 if not r:return None
 try:
  plan=json.loads(r[0]);t=datetime.fromisoformat(plan['next_draw_at'])
  return t if int(plan['next_draw_id'])==target and t.tzinfo else None
 except (KeyError,ValueError,TypeError):return None
def tick_one(c,a,history,cfg,now,selection_type=None):
 settings=json.loads(a['settings']);state=json.loads(a['state']);latest=history[-1];target=latest['id']+1;key=a['id']
 if settings.get('strategy_type')=='previous' and settings.get('previous_types') is not None and selection_type is None:
  from .previous_types import tick_selected
  return tick_selected(c,a,history,cfg,now)
 decision_key=key+'::'+selection_type if selection_type else key
 if c.execute('SELECT 1 FROM custom_decisions WHERE strategy=? AND target_draw=?',(decision_key,target)).fetchone():return
 pause_reason=win_pause.paused(state,target)
 c.execute('UPDATE custom_strategies SET state=? WHERE id=?',(json.dumps(state,ensure_ascii=False),key))
 if pause_reason:c.execute('INSERT INTO custom_decisions VALUES(?,?,?,?,?)',(decision_key,target,utcnow(),'skip',pause_reason));return
 rest_reason=maintenance.live_guard(c,latest,now,cfg)
 if rest_reason:c.execute('INSERT INTO custom_decisions VALUES(?,?,?,?,?)',(decision_key,target,utcnow(),'skip',rest_reason));return
 reason='';transient=False;direction=None;ratio=None;evidence=[];algorithm_state=None
 if not latest['draw_utc']:reason='开奖时区未确认'
 else:
  age=(now-datetime.fromisoformat(latest['draw_utc'])).total_seconds();delay=(now-datetime.fromisoformat(latest['first_seen'])).total_seconds()
  if age< -30 or age>cfg['simulation'].get('max_decision_age_seconds',120) or delay>cfg['simulation']['max_received_delay_seconds']:reason='数据超过下单时窗'
 if c.execute('SELECT 1 FROM conflicts WHERE resolved=0 LIMIT 1').fetchone():reason='存在待核验的数据冲突'
 pending=c.execute("SELECT 1 FROM custom_orders WHERE strategy=? AND status='pending' AND json_extract(strategy_json,'$.previous_type')=?",(key,selection_type)).fetchone() if selection_type else c.execute("SELECT 1 FROM custom_orders WHERE strategy=? AND status='pending'",(key,)).fetchone()
 if pending:reason='等待上一单结算'
 if settings['strategy_type']=='single':direction=settings['direction'];evidence=[{'cutoff_draw':latest['id'],'fixed_direction':direction}]
 elif settings['strategy_type']=='pattern_alert':
  if not reason:
   from .pattern_alert import signal as pattern_signal
   direction,match,why=pattern_signal(history,settings,state);evidence=[{'cutoff_draw':latest['id'],'reason':why,'pattern':match}]
   if not direction:reason=why
 elif settings['strategy_type']=='combo_reverse':
  if not reason:
   from .combo_reverse import signal as combo_signal
   direction,why=combo_signal(history,settings,state)
   evidence=[{'cutoff_draw':latest['id'],'reason':why}]
   if not direction:reason=why
 elif settings['strategy_type']=='previous':direction=previous_direction(latest,settings['axis']);evidence=[{'cutoff_draw':latest['id'],'direction':direction}]
 elif settings['strategy_type'] in ('algorithm','algorithm_rank'):
  if not reason:
   hidden={r[0] for r in c.execute("SELECT item_id FROM public_visibility WHERE kind='algorithm' AND published=0")}
   algorithm_state=state.copy()
   verified_time=[r for r in history if r['draw_utc'] and datetime.fromisoformat(r['draw_utc'])<=now]
   direction,evidence,why=(rank_signal if settings['strategy_type']=='algorithm_rank' else algorithm_signal)(verified_time,settings,algorithm_state,target,hidden)
   if not direction:reason=why
 elif settings['strategy_type']=='majority':
  previous=c.execute('SELECT direction FROM custom_orders WHERE strategy=? ORDER BY target_draw DESC LIMIT 1',(key,)).fetchone();choice=signal(history,settings['axis'],previous[0] if previous else None,settings['lookback'])
  if choice:direction,ratio=choice
  else:reason=reason or '观察窗口不足/缺期，或持平且没有历史方向'
 else:
  hour=now.astimezone(BJ).replace(minute=0,second=0,microsecond=0);planned=target_time(c,target)
  if not planned:reason=reason or '等待下期开奖时间，避免跨小时下单';transient=True
  elif planned.astimezone(BJ).replace(minute=0,second=0,microsecond=0)>hour:reason=reason or '等待整点后完成小时观察';transient=True
  elif planned<now-timedelta(seconds=30):reason=reason or '目标开奖时间已过期'
  elif not reason:
   if state.get('follow_end') and planned<datetime.fromisoformat(state['follow_end']):direction=state['direction'];evidence=state.get('evidence',[])
   else:
    state['active']=False
    direction,evidence,why=hourly_signal(history,hour,settings,now)
    if direction:state.update(active=True,direction=direction,follow_start=hour.isoformat(),follow_end=(hour+timedelta(hours=settings['follow_hours'])).isoformat(),cycle=state.get('cycle',0)+1,losses=0,attempt=0,evidence=evidence)
    else:reason=why
 if direction and settings.get('direction') and direction!=settings['direction']:reason=reason or '入场方向不符合指定的'+settings['direction']+'，本期不下单'
 stake=state.get('next_stake',settings['base_cents']) if adjusts_amount(settings) else next_stake(settings,state.get('losses',0))
 if settings['strategy_type']=='combo_reverse':stake=state.get('next_stake',settings['base_cents'])
 if adjusts_amount(settings) and settings.get('loss_increment_cents',0)==0 and settings.get('win_decrement_cents',0)==0 and not any(settings.get(k,0) for k in amount_bands.FIELDS):
  stake=settings['base_cents']
 day=now.astimezone(timezone.utc).date().isoformat();daily=c.execute("SELECT COALESCE(SUM(pnl),0) FROM custom_orders WHERE strategy=? AND status='settled' AND substr(settled,1,10)=?",(key,day)).fetchone()[0]
 if selection_type:daily-=c.execute("SELECT COALESCE(SUM(stake),0) FROM custom_orders WHERE strategy=? AND status='pending'",(key,)).fetchone()[0]
 if not reason and settings['strategy_type']=='combo_reverse':
  from .combo_reverse import end_on_amount
  if end_on_amount(state,settings,stake,latest['id']):
   c.execute('UPDATE custom_strategies SET state=? WHERE id=?',(json.dumps(state,ensure_ascii=False),key))
   c.execute('INSERT INTO custom_decisions VALUES(?,?,?,?,?)',(decision_key,target,utcnow(),'skip',f"下一笔{stake/100:g}U达到{settings['round_stop_cents']/100:g}U结束阈值；本轮结束，重新观察"))
   return
 reason=reason or risk_reason(a['balance'],a['peak'],stake,daily,settings,cfg['odds'])
 if reason:
  c.execute('UPDATE custom_strategies SET state=? WHERE id=?',(json.dumps(state,ensure_ascii=False),key))
  if not transient:c.execute('INSERT INTO custom_decisions VALUES(?,?,?,?,?)',(decision_key,target,utcnow(),'skip',reason))
  return
 if algorithm_state is not None:state=algorithm_state
 cycle=state.setdefault('cycle',1);step=state.get('attempt',0)+1 if settings['strategy_type'] in ('pattern_alert','combo_reverse','hourly',*PREVIOUS_AMOUNT_KINDS) else state.get('losses',0)+1
 plan={'strategy_type':settings['strategy_type'],'settings':settings,'evidence':evidence,'follow_start':state.get('follow_start'),'follow_end':state.get('follow_end')}
 if selection_type:plan['previous_type']=selection_type
 cur=c.execute("INSERT INTO custom_orders(strategy,target_draw,cutoff_draw,created,direction,ratio,stake,status,cycle,step,strategy_json,odds_json,restart_policy) VALUES(?,?,?,?,?,?,?,'pending',?,?,?,?,?)",(key,target,latest['id'],utcnow(),direction,ratio,stake,cycle,step,json.dumps(plan,ensure_ascii=False),json.dumps(cfg['odds']),'follow'))
 balance=a['balance']-stake;c.execute('INSERT INTO custom_ledger(strategy,order_id,created,kind,amount,balance) VALUES(?,?,?,?,?,?)',(key,cur.lastrowid,utcnow(),'stake',-stake,balance));c.execute('UPDATE custom_strategies SET balance=?,state=? WHERE id=?',(balance,json.dumps(state,ensure_ascii=False),key));c.execute('INSERT INTO custom_decisions VALUES(?,?,?,?,?)',(decision_key,target,utcnow(),'order',evidence[0]['reason'] if settings['strategy_type'] in ('algorithm','algorithm_rank','pattern_alert') else '单边固定买'+direction if settings['strategy_type']=='single' else '跟随上一期'+direction if settings['strategy_type']=='previous' else '连续小时少数方向一致，进入跟随期' if settings['strategy_type']=='hourly' else '占优跟随；持平沿用上一笔方向'))

def rule_text(s):
 text=_rule_text(s)+(amount_bands.description(s) if adjusts_amount(s) else '')
 if s.get('strategy_type')=='combo_reverse':
  text+='；连开前相反组合过滤：'+(f"连续组合开始前{s['prior_opposite_draws']}期不得出现相反组合" if s.get('prior_opposite_draws') else '关闭')
  text+='；单笔达额结束本轮：'+(f"≥{s['round_stop_cents']/100:g}U，不下该笔并重新观察" if s.get('round_stop_cents') else '关闭')
  text+='；入场组合：'+'、'.join(s.get('entry_combos',['大双','大单','小双','小单']))
  if s.get('loss_stages') is not None:
   text+='；阶段加额：'+('，'.join(f"亏损第{x['start']}—{x['end']}次加{x['value']/100:g}U" if x['mode']=='additive' else f"亏损第{x['start']}—{x['end']}次加{x['value']}%" for x in s['loss_stages']) or '不加额')+'；未覆盖阶段保持金额'
  filters=[]
  if s.get('confirmation_filter'):filters.append('单项反转确认')
  if s.get('trend_filter'):filters.append(f"近{s.get('trend_lookback',20)}期反向大小及单双均≥{s.get('trend_threshold_percent',70)}%跳过")
  text+='；入场过滤：'+('且'.join(filters) if filters else '关闭')
 return text

def _rule_text(s):
 if s.get('strategy_type')=='pattern_alert':
  from .pattern_alert import description
  return description(s)
 if s.get('strategy_type')=='previous' and s.get('previous_types') is not None:
  from .previous_types import TYPES
  return '上期跟随：'+'、'.join(TYPES[k] for k in s['previous_types'])+f"；同一策略，各类型独立金额与加减额；基础{s['base_cents']/100:g}U，赢减{s['win_decrement_cents']/100:g}U，亏加{s['loss_increment_cents']/100:g}U；组合仅匹配时跟随，退本金额不变；共用策略资金风控"
 if s.get('strategy_type')=='combo_reverse' and s.get('loss_stages') is not None:return f"组合连续{s['run_length']}期后反买，锁定方向最多{s['follow_draws']}期；基础{s['base_cents']/100:g}U；中奖结束，退本保持金额且计入下注期数、不计亏损次数"
 if s['strategy_type']=='combo_reverse':return f"组合连续{s['run_length']}期后反买，锁定方向最多{s['follow_draws']}期；基础{s['base_cents']/100:g}U；亏后"+(f"增加{s['loss_increment_cents']/100:g}U" if s['stake_mode']=='additive' else f"增加{s['multiplier_hundredths']-100}%并向上取整U")+'；中奖结束，退本保持金额且计入期数'
 axis={'size':'大小','parity':'单双','combo':'组合','a':'A球大小','b':'B球大小','c':'C球大小'}[s['axis']]
 if s['strategy_type']=='algorithm_rank':return f"每期按近{s['rank_window']}期胜率重排已上架{axis}算法，跟随第{s['rank_position']}名；同率按算法编号排序；基础{s['base_cents']/100:g}U，赢减{s['win_decrement_cents']/100:g}U，亏加{s['loss_increment_cents']/100:g}U"
 if s['strategy_type']=='algorithm':
  return (f"已上架{axis}算法按近20期胜率选前五，跟随预测票数较多的方向，平票跳过，每{s['algorithm_follow_draws']}期重新排名；"
          f"本轮净胜或净负达到{s['algorithm_difference_limit']}单时停{s['algorithm_cooldown_rounds']}轮（阈值0关闭）；"
          f"基础{s['base_cents']/100:g}U，赢后减{s['win_decrement_cents']/100:g}U，亏后加{s['loss_increment_cents']/100:g}U")
 if s['strategy_type']=='single' and s.get('stake_mode')=='adjust':return f"每期固定买{s['direction']}；基础{s['base_cents']/100:g}U，赢后减{s['win_decrement_cents']/100:g}U，亏后加{s['loss_increment_cents']/100:g}U；累计加额{s.get('max_increase_steps',0)}次/减额{s.get('max_decrease_steps',0)}次（0不限），任一达到后下一单恢复基础、清零两项计数；退本金不调整"
 if s['strategy_type']=='previous':return f"跟随上一期{axis}{('，仅买'+s['direction']) if s.get('direction') else ''}；基础{s['base_cents']/100:g}U，赢后减{s['win_decrement_cents']/100:g}U，亏后加{s['loss_increment_cents']/100:g}U，累计加额{s.get('max_increase_steps',0)}次/累计减额{s.get('max_decrease_steps',0)}次（0不限），达到上限下一单恢复基础并清零两项计数；退本金金额不变"
 trigger=f"连续{s['observe_hours']}个完整北京时间小时，每小时{axis}差≥{s['hour_difference']}且少数同向；下小时起固定跟随少数{s['follow_hours']}小时，结束重评" if s['strategy_type']=='hourly' else f"每期固定买{s['direction']}，不切换方向" if s['strategy_type']=='single' else f"前{s['lookback']}期{axis}占优跟随，持平沿用上一笔"
 amount='固定金额' if s['stake_mode']=='fixed' else f"亏后加{s['loss_increment_cents']/100:g}U" if s['stake_mode']=='additive' else f"亏后{s['multiplier_hundredths']/100:g}倍"
 pause=f"；连续盈利{s.get('win_limit',5)}单暂停{s.get('pause_draws',20)}期" if s.get('win_limit',5 if s['strategy_type']=='majority' else 0) else ''
 if s.get('direction'):trigger+='；仅买'+s['direction']
 return trigger+pause+f"；基础{s['base_cents']/100:g}U，{amount}，{s['max_losses']}连亏恢复基础金额（0不限）"
