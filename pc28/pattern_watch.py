"""Read-only, fixed-stake monitoring of the AI shape model on the next draw."""
from datetime import datetime, timedelta, timezone
import json

import numpy as np

from .history_backtest import BJ, income_candles, period_candles
from .maintenance import block_reason, covered_gap
from .pattern_filter import Rule, estimates, patterns, release_estimates, replay
from .watch_release import get as release_signals
from .portfolio_guard import apply
from .strategy_rotation import AXES, NAMES, STAKE, closed_bars, metrics, shadow


def next_slot(db, latest, now):
    last = datetime.fromisoformat(latest['draw_utc'])
    timer = db.query("SELECT value FROM runtime_state WHERE key='draw_timer'")
    planned = last+timedelta(seconds=210)
    if timer:
        data = json.loads(timer[0]['value'])
        if data.get('next_draw_id') == latest['id']+1 and data.get('next_draw_at'):
            planned = datetime.fromisoformat(data['next_draw_at'])
    reason = block_reason(latest, now, planned=planned)
    if not reason and (planned <= last or planned <= now or
                       (planned-last > timedelta(seconds=480) and not covered_gap(last,planned))):
        reason = '等待下一期时间或最新核验结果'
    return planned, reason


def chart(rows, times, pnl, orders, first, interval):
    records = [{'target_draw':rows[i]['id'], 'beijing_time':times[i].astimezone(BJ).isoformat(),
                'pnl':int(pnl[i])} for i in range(first,len(rows)) if orders[i]]
    if interval.endswith('p'):
        return period_candles(records,interval,rows[first]['id'],rows[-1]['id'])
    if not records:
        hours = {'1h':1,'4h':4,'1d':24}[interval]
        start = times[first].astimezone(BJ)
        cursor = start.replace(hour=start.hour//hours*hours,minute=0,second=0,microsecond=0)
        bars = []
        while cursor <= times[-1]:
            bars.append(dict(time=cursor.isoformat(),open=0,high=0,low=0,close=0,orders=0))
            cursor += timedelta(hours=hours)
        return bars
    return income_candles(records,interval,times[first].isoformat(),times[-1].isoformat())


def levels(bars, mapping, segment, strategy, interval, offset):
    current = mapping[-1]
    if current < 0:
        return None
    recent = bars[max(0,current-13):current+1]
    if len(recent) < 14 or recent[0]['segment'] != segment:
        return None
    latest = recent[-1]['close'][strategy]
    resistance = max(b['high'][strategy] for b in recent[-12:])
    support = min(b['low'][strategy] for b in recent[-12:])
    # Rebase the indicator levels onto the same zero as the display, including
    # any unfinished bar and the segment reset after a missing draw.
    return {'interval':interval, 'closed':float(latest+offset),
            'support':float(support+offset), 'resistance':float(resistance+offset),
            'breakout':float(resistance+offset+STAKE/100), 'offset':float(offset)}


# Locked to the retrospective winner recorded at draw 3524114. Re-running
# research must not silently change the configuration being observed.
BEST = (Rule('1h', 2000, 0, 6, -10, 5, source='release', persistence=2),
        Rule('5p', 5000, 15, 6, -10, -10, 5, 2, persistence=2))
BEST_CUTOFF = 3524114


def filter_signals(inputs, base, mode):
    rows, times, segments, pnl, hits, eligible = inputs
    raw = base.copy() if mode == 'release' else np.zeros_like(base)
    diagnostics = []
    for axis, rule in enumerate(BEST):
        details = {}
        classes, danger, mapping = patterns(inputs, rule.interval, details)
        trace = {}
        scores = np.full(6, np.nan)
        if mode == 'best':
            values = (release_estimates(classes,base,pnl,hits,rule.history,rule.minimum)
                      if rule.source=='release' else estimates(classes,mapping,pnl,hits,segments,
                                                              rule.horizon,rule.history,rule.minimum))
            raw |= replay(base,eligible,values,danger,mapping,rule,pnl,(AXES[axis],),trace)
            scores = values[-1]
        diagnostics.append((details, scores, trace))
    return raw, diagnostics


def describe(j, mode, raw, base, chosen, current, equity, first, info, details, scores, trace, pause):
    rule = BEST[int(j>=3)]
    score = round(float(scores[j]),2) if np.isfinite(scores[j]) else None
    selected = chosen[-1,j]
    active = chosen[-2,j]
    changes = np.diff(chosen[:,j].astype(np.int8),prepend=0)
    starts = np.flatnonzero(changes[first:]==1)+first
    exits = np.flatnonzero(changes[first:]==-1)+first
    entry = float(equity[starts[-1],j]) if len(starts) else None
    exit_amount = float(equity[exits[-1],j]) if len(exits) and not selected else None
    if pause:
        status, reason = '暂停', pause
    elif raw[-1,j] and not selected:
        status, reason = '暂停', '组合风控限制'
    elif selected:
        status = '模拟持有' if active else '推荐进场'
        reason = ('发布版信号生效' if mode=='release' else
                  '连续确认后切换' if not base[-1,j] else
                  '同类样本不足，沿用发布版信号' if score is None else '发布版信号通过形态筛选')
    elif active:
        status = '退出'
        reason = trace.get('reason') or ('同维度切换' if chosen[-1,AXES[int(j>=3)]].any() else '发布版信号结束')
    elif not info:
        status, reason = '待观察', '等待完整收盘数据'
    elif mode=='best' and trace.get('waiting')==j:
        status, reason = '待观察', '切换确认 '+str(trace['count'])+'/'+str(rule.confirm)+' 根'
    elif base[-1,j]:
        status, reason = '暂停', trace.get('reason') or '同维度已选其他策略'
    elif mode=='best' and score is not None and score<rule.entry:
        status, reason = '待观察', '评分低于进场门槛'
    elif details.get(j,{}).get('weakening'):
        status, reason = '待观察', '动能转弱，等待发布版信号'
    else:
        status, reason = '待观察', '等待发布版信号'
    risk = details.get(j, {})
    pattern = risk.get('pattern','等待形态确认')
    if info and risk and mode=='best':
        info['risk_level'] = round(risk['risk_level']+info['offset'],2)
    return {'name':NAMES[j], 'status':status, 'reason':reason, 'pattern':pattern,
            'current':float(current), 'score':score,'entry':entry, 'exit_amount':exit_amount,
            'levels':info, 'interval':rule.interval,'release_signal':bool(base[-1,j]),
            'entry_score':rule.entry if mode=='best' else None,
            'exit_score':rule.exit if mode=='best' else None,
            'weak':trace.get('weak',0) if selected and mode=='best' else None}


def monitor(rows, odds, profile, start, planned, pause, interval, focus, mode='best', engine=None, base=None):
    if not rows:
        raise ValueError('暂无已核验开奖')
    times, segments, pnl, hits, eligible = shadow(rows,odds)
    first = next((i for i,t in enumerate(times) if t>=start),len(rows))
    if first==len(rows):
        raise ValueError('起点之后暂无已核验开奖，请选择更早的时间')
    if start<times[0]:
        raise ValueError('起点早于可用记录，请选择 '+times[0].astimezone(BJ).strftime('%Y-%m-%d %H:%M')+' 之后的时间')
    target = rows[-1]['id']+1
    future = rows+[{'id':target}]
    times_next = times+[planned]
    segments = np.r_[segments,segments[-1]]
    pnl = np.vstack((pnl,np.zeros(6,dtype=int)))
    hits = np.vstack((hits,np.zeros(6,dtype=bool)))
    eligible = np.vstack((eligible,np.ones(6,dtype=bool)))
    inputs = (future,times_next,segments,pnl,hits,eligible)
    if base is None:
        base = release_signals(engine,inputs,odds)
    raw, diagnostics = filter_signals(inputs,base,mode)
    warmup = profile.get('settings',{}).get('warmup',0)
    chosen, _ = apply(raw,pnl,profile.get('portfolio_rule'),warmup)
    if pause:
        chosen[-1] = False
    equity = np.vstack((np.zeros(6),pnl[:-1].cumsum(axis=0)/100))
    equity -= equity[first]
    current = equity[-1]
    charts = {k:closed_bars(future,times_next,segments,pnl,eligible,k) for k in ('1h','5p')}
    offsets = current - pnl[segments==segments[-1]].sum(axis=0)/100
    cards = []
    for j in range(6):
        axis = int(j>=3)
        key = BEST[axis].interval
        info = levels(*charts[key],segments[-1],j,key,offsets[j])
        card = describe(j,mode,raw,base,chosen,current[j],equity,first,info,*diagnostics[axis],pause)
        cards.append(card)
    history = chosen[:-1]
    shown = history if focus=='portfolio' else history[:,NAMES.index(focus):NAMES.index(focus)+1]
    if focus=='portfolio':
        amounts, orders = (pnl[:-1]*history).sum(axis=1), history.any(axis=1)
    else:
        index = NAMES.index(focus)
        amounts, orders = pnl[:-1,index], eligible[:-1,index]
    markers = []
    changes = np.diff(shown.astype(np.int8),axis=0,prepend=0)
    changes[:first] = 0
    for i in np.flatnonzero(np.any(changes,axis=1)):
        for j in np.flatnonzero(changes[i]):
            name = NAMES[j] if focus=='portfolio' else focus
            markers.append({'draw':rows[i]['id'],'time':times[i].isoformat(),
                            'action':'resume' if shown[i,j] else 'pause','reason':name})
    return {'mode':mode,'rule_cutoff':BEST_CUTOFF if mode=='best' else profile.get('fit_cutoff'),
            'start':start.astimezone(BJ).isoformat(), 'first':rows[first]['id'],
            'last':rows[-1]['id'], 'latest':times[-1].isoformat(), 'next':target,
            'planned':planned.isoformat(), 'pause':pause, 'stake':STAKE/100,
            'cards':cards, 'axes':[[NAMES[j] for j in axis if chosen[-1,j]] for axis in AXES],
            'overall':metrics(pnl,hits,chosen,first,len(rows)), 'focus':focus, 'interval':interval,
            'candles':chart(rows,times,amounts,orders,first,interval), 'markers':markers}


def page(engine, query):
    if not engine.profile:
        raise ValueError('缺少研究规则')
    now = datetime.now(timezone.utc)
    start = datetime.fromisoformat(query['start']) if query.get('start') else now.astimezone(BJ).replace(
        hour=0,minute=0,second=0,microsecond=0)
    start = start.replace(tzinfo=BJ) if not start.tzinfo else start.astimezone(BJ)
    if start>now:
        raise ValueError('开始时间不能晚于当前时间')
    interval = query.get('interval','1h')
    focus = query.get('focus','portfolio')
    if interval not in ('1h','4h','1d','1p','5p','10p','20p','50p','100p','500p') or focus not in ('portfolio',*NAMES):
        raise ValueError('收益图参数无效')
    db = engine.service.db
    latest = db.query('SELECT id,draw_utc FROM draws ORDER BY id DESC LIMIT 1')
    if not latest:
        raise ValueError('暂无开奖数据')
    planned, pause = next_slot(db,latest[0],now)
    mode = query.get('mode','best')
    if mode not in ('best','release'):
        raise ValueError('模拟方案无效')
    key = (latest[0]['id'],planned,pause,start,interval,focus,mode)
    with engine.lock:
        cached = getattr(engine,'watch_cache',None)
        if cached and cached[0]==key and (now-cached[1]).total_seconds()<30:
            return cached[2]
    rows = engine.inputs()
    if not rows:
        raise ValueError('暂无已核验开奖')
    if rows[-1]['id']!=latest[0]['id']:
        planned, pause = next_slot(db,rows[-1],now)
        pause = '最新开奖尚未核验'
    result = monitor(rows,engine.service.cfg['odds'],engine.profile,start,planned,pause,interval,focus,mode,engine)
    with engine.lock:
        engine.watch_cache = (key,now,result)
    return result
