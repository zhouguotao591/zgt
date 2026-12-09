"""Twenty-draw tail patterns, shared by live execution and historical replay."""
import copy
from datetime import datetime
from itertools import combinations
from . import maintenance

NAMES={'break':'断龙确认','long':'单边长龙','double':'双跳龙','single':'单跳龙'}
OPPOSITE={'大':'小','小':'大','单':'双','双':'单','大单':'小双','小双':'大单','大双':'小单','小单':'大双'}
EXTRA={'pattern_rules','pattern_max_bets','pattern_win_stop','pattern_cooldown','pattern_confirmation'}

def defaults(cfg,axis='size'):
 from .follow_strategy import defaults as base
 s=base(cfg,'majority');s.update(strategy_type='pattern_alert',axis=axis,lookback=20,win_limit=0,max_losses=0,stake_mode='fixed',pattern_max_bets=5,pattern_win_stop=False,pattern_cooldown=0,pattern_confirmation=1)
 s['pattern_rules']=[{'kind':k,'enabled':True,'threshold':n,'action':'follow'} for k,n in [('break',4),('long',4),('double',8),('single',6)]]
 return s

def validate(cfg,value):
 from .follow_strategy import validate as base
 if set(value)!=set(defaults(cfg)):raise ValueError('形态预警策略参数不完整或包含未知字段')
 if value['axis'] not in ('size','parity','combo') or value['lookback']!=20 or value['direction'] is not None or value['stake_mode']!='fixed':raise ValueError('形态策略使用固定20期观察及固定金额，自动选择方向')
 common={k:v for k,v in value.items() if k not in EXTRA};common.update(strategy_type='majority',axis='size');base(cfg,common)
 rules=value['pattern_rules']
 if not isinstance(rules,list) or len(rules)!=4 or {r.get('kind') for r in rules if isinstance(r,dict)}!=set(NAMES):raise ValueError('四种形态规则必须各配置一次')
 for r in rules:
  if set(r)!={'kind','enabled','threshold','action'} or type(r['enabled'])!=bool or r['action'] not in ('follow','reverse','warn'):raise ValueError('形态规则字段无效')
  minimum={'long':2,'break':2,'single':4,'double':6}[r['kind']]
  if type(r['threshold'])!=int or not minimum<=r['threshold']<=20:raise ValueError(f"{NAMES[r['kind']]}阈值须为{minimum}—20")
 if not any(r['enabled'] for r in rules):raise ValueError('至少启用一种形态')
 for k,lo,hi in [('pattern_max_bets',1,1000),('pattern_cooldown',0,1000),('pattern_confirmation',1,3)]:
  if type(value[k])!=int or not lo<=value[k]<=hi:raise ValueError('轮次或确认参数无效')
 if type(value['pattern_win_stop'])!=bool:raise ValueError('中奖结束开关无效')
 if next(r['threshold'] for r in rules if r['kind']=='break')+value['pattern_confirmation']>20:raise ValueError('断龙长度加确认期数不能超过20期观察窗口')
 return copy.deepcopy(value)

def reset(state):state.update(pattern_active=None,attempt=0,losses=0)

def detect(history,s):
 h=history[-20:]
 if len(h)<20:return None,'形态观察不足20期'
 for r in h:
  if not r.get('draw_utc') or r.get('verification') not in ('full_keno','crosschecked_abc'):return None,'形态观察存在未核验开奖'
  try:
   if not datetime.fromisoformat(r['draw_utc']).tzinfo:return None,'形态观察时间未确认'
  except (ValueError,TypeError):return None,'形态观察时间无效'
  if r['size']!=('大' if r['total']>=14 else '小') or r['parity']!=('单' if r['total']%2 else '双'):return None,'形态观察标签无效'
 for a,b in zip(h,h[1:]):
  ta,tb=map(datetime.fromisoformat,(a['draw_utc'],b['draw_utc']))
  if not ta.tzinfo or not tb.tzinfo or b['id']!=a['id']+1 or not (0<(tb-ta).total_seconds()<=480 or tb>ta and maintenance.covered_gap(ta,tb)):return None,'形态观察窗口缺期或时间异常'
 v=[r['size']+r['parity'] if s['axis']=='combo' else r[s['axis']] for r in h];last=v[-1];run=1
 for x in reversed(v[:-1]):
  if x!=last:break
  run+=1
 for rule in s['pattern_rules']:
  if not rule['enabled']:continue
  kind=rule['kind'];expected=None;count=0;signature=''
  if kind=='long' and run>=rule['threshold']:expected=last;count=run;signature=kind+':'+last
  elif kind=='break' and run==s['pattern_confirmation']:
   before=v[:-run];old=0
   for x in reversed(before):
    if x!=before[-1]:break
    old+=1
   if old>=rule['threshold']:expected=last;count=old;signature=kind+':'+str(h[-1]['id'])
  elif kind in ('single','double'):
   for a,b in combinations(sorted(set(v)),2):
    pattern=[a,b] if kind=='single' else [a,a,b,b]
    for phase in range(len(pattern)):
     n=0
     for i,x in enumerate(reversed(v)):
      if x!=pattern[(phase-i)%len(pattern)]:break
      n+=1
     if n>=rule['threshold'] and n>count:expected=pattern[(phase+1)%len(pattern)];count=n;signature=kind+':'+a+':'+b
  if expected:
   direction=OPPOSITE[expected] if rule['action']=='reverse' else expected
   return {'kind':kind,'name':NAMES[kind],'signature':signature,'direction':direction,'count':count,'action':rule['action'],'cutoff_draw':h[-1]['id']},''
 return None,'无有效形态预警，暂停新单'

def signal(history,s,state):
 match,why=detect(history,s);target=history[-1]['id']+1
 if not match:reset(state);state.pop('pattern_blocked',None);return None,None,why
 if state.get('pattern_blocked')!=match['signature']:state.pop('pattern_blocked',None)
 if target<=state.get('pattern_cooldown_until',0):reset(state);return None,match,'形态策略冷却中'
 if state.get('pattern_blocked')==match['signature']:reset(state);return None,match,'本次预警已结束，等待形态退出或新预警'
 if match['action']=='warn':reset(state);return None,match,match['name']+'仅预警，不下单'
 if state.get('pattern_active')!=match['signature']:reset(state);state.update(pattern_active=match['signature'],cycle=state.get('cycle',0)+1)
 state['pattern_match']=match
 return match['direction'],match,match['name']+f"达标{match['count']}期，"+('反买' if match['action']=='reverse' else '按形态延续')+match['direction']

def settled(state,s,outcome,step,target):
 state['attempt']=step
 if step>=s['pattern_max_bets'] or s['pattern_win_stop'] and outcome=='win':
  state['pattern_blocked']=state.get('pattern_active');state['pattern_cooldown_until']=target+s['pattern_cooldown'];reset(state)

def description(s):return '近20期形态预警；无预警暂停新单；优先级：'+' → '.join(NAMES[r['kind']] for r in s['pattern_rules'] if r['enabled'])+f"；每次预警最多{s['pattern_max_bets']}笔，固定{s['base_cents']/100:g}U"
