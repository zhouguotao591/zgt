"""Fixed-stake, chronological six-strategy simulation and rotation research."""
from collections import defaultdict
from datetime import datetime, timezone
from itertools import product
import hashlib
import json
from pathlib import Path

import numpy as np

from .indicator_filters import values
from .maintenance import covered_gap
from .model import settlement

NAMES = ('大', '小', '大小跟随', '单', '双', '单双跟随')
AXES = ((0, 1, 2), (3, 4, 5))
STAKE = 10000


def read_rows(db, supplemental=None):
    sql = """SELECT id,draw_utc,a,b,c,total,size,parity,verification FROM draws
             WHERE verification IN ('full_keno','crosschecked_abc')
             AND draw_utc IS NOT NULL AND julianday(draw_utc)<=julianday('now')
             AND NOT EXISTS(SELECT 1 FROM conflicts WHERE draw_id=draws.id AND resolved=0)
             ORDER BY id"""
    local = db.query(sql)
    rows = {r['id']: r for r in supplemental or []}
    conflicts = {r['draw_id'] for r in db.query('SELECT draw_id FROM conflicts WHERE resolved=0')}
    for row in local:
        old = rows.get(row['id'])
        if old and any(old[k] != row[k] for k in ('a', 'b', 'c', 'total', 'size', 'parity')):
            conflicts.add(row['id'])
        rows[row['id']] = row
    return [rows[i] for i in sorted(rows) if i not in conflicts]


def shadow(rows, odds):
    """Return six fixed-100U returns/hits with follow signals reset at gaps."""
    times = [datetime.fromisoformat(r['draw_utc']) for r in rows]
    segments = np.zeros(len(rows), dtype=int)
    pnl = np.zeros((len(rows), 6), dtype=int)
    hits = np.zeros_like(pnl, dtype=bool)
    eligible = np.ones_like(hits)
    for i, row in enumerate(rows):
        previous = rows[i-1] if i else None
        contiguous = bool(previous and row['id'] == previous['id'] + 1
                          and times[i] > times[i-1]
                          and ((times[i]-times[i-1]).total_seconds() <= 480
                               or covered_gap(times[i-1], times[i])))
        if i:
            segments[i] = segments[i-1] + int(not contiguous)
        eligible[i, [2, 5]] = contiguous
        choices = ('大', '小', previous['size'] if contiguous else None,
                   '单', '双', previous['parity'] if contiguous else None)
        for j, direction in enumerate(choices):
            if direction is None:
                continue
            hit = direction == row['size' if j < 3 else 'parity']
            hits[i, j] = hit
            pnl[i, j] = settlement(STAKE, direction, row['total'], hit, odds)['pnl']
    return times, segments, pnl, hits, eligible


def closed_bars(rows, times, segments, pnl, eligible, interval):
    """Build bars and map each target to the preceding completed bar."""
    bars = []
    mapping = np.full(len(rows), -1, dtype=int)
    seconds = {'1h': 3600, '4h': 14400}.get(interval)
    period = None if seconds else int(interval.removesuffix('p'))
    keys = [int(t.timestamp())//seconds if seconds else (r['id']-1)//period
            for r, t in zip(rows, times)]
    start = 0
    equity = np.zeros(6, dtype=float)
    for i in range(1, len(rows)+1):
        if i < len(rows) and keys[i] == keys[start] and segments[i] == segments[start]:
            continue
        segment = segments[start]
        block = np.cumsum(pnl[start:i], axis=0)/100 + equity
        complete = (period is not None and i-start == period or
                    seconds and i < len(rows) and segments[i] == segment
                    and keys[i] > keys[start])
        # A segment beginning mid-candle cannot supply a full four-hour bar.
        if interval == '4h' and (not start or segments[start-1] != segment):
            complete = complete and times[start].timestamp() - keys[start]*seconds <= 210
        if complete:
            points = np.vstack((equity, block))
            bars.append({'segment':segment, 'open':equity.copy(), 'close':block[-1].copy(),
                         'high':points.max(axis=0), 'low':points.min(axis=0),
                         'active':eligible[start:i].sum(axis=0)})
        equity = block[-1] if i < len(rows) and segments[i] == segment else np.zeros(6)
        if i < len(rows):
            if complete and segments[i] == segment:
                # Bar boundary at target; only preceding draws have been included.
                end = i+1
                while end < len(rows) and keys[end] == keys[i] and segments[end] == segment:
                    end += 1
                mapping[i:end] = len(bars)-1
            start = i
    return bars, mapping


def features(bars, lookback, fast, slow, rsi_period, middle=10, first=0):
    """Use only completed bars; support/resistance exclude the evaluated bar."""
    result = np.full((len(bars), 6, 10), np.nan)
    by_segment = defaultdict(list)
    for i, bar in enumerate(bars):
        by_segment[bar['segment']].append(i)
    for indices in by_segment.values():
        if indices[-1] < first:
            continue
        group = [bars[i] for i in indices]
        for j in range(6):
            closes = [b['close'][j] for b in group]
            efast, _ = values(closes, fast, rsi_period)
            emid, _ = values(closes, middle, rsi_period)
            eslow, rsi = values(closes, slow, rsi_period)
            for k in range(max(lookback, slow, rsi_period+1, 14, first-indices[0]), len(group)):
                b, old = group[k], group[k-1]
                prior = group[k-lookback:k]
                if sum(q['active'][j] for q in prior) < lookback:
                    continue
                close = closes[k]
                support = min(q['low'][j] for q in prior)
                resistance = max(q['high'][j] for q in prior)
                atr = np.mean([max(q['high'][j]-q['low'][j],
                                   abs(q['high'][j]-closes[z-1]),
                                   abs(q['low'][j]-closes[z-1]))
                               for z, q in enumerate(group[k-13:k+1], k-13)])
                atr = max(atr, 100)
                trend = float(efast[k] > emid[k] > eslow[k] and eslow[k] >= eslow[k-1])
                weak = float(efast[k] < emid[k] and close < eslow[k])
                breakout = float(close > resistance)
                pullback = float(close > eslow[k] and b['low'][j] <= eslow[k]+.25*atr and close > closes[k-1])
                bottom = float(old['low'][j] <= support+.25*atr and rsi[k-1] < 40 and rsi[k] > rsi[k-1] and close > closes[k-1])
                peak = max(q['high'][j] for q in group[max(0,k-lookback+1):k+1])
                result[indices[k],j] = (trend, weak, breakout, pullback, bottom,
                                        float(close < support), rsi[k], rsi[k-1],
                                        (close-closes[k-lookback])/atr, (peak-close)/atr)
    return result


def assessments(rows, times, segments, pnl, eligible, settings):
    bars, index = closed_bars(rows,times,segments,pnl,eligible,f"{settings.get('period',20)}p")
    hours, hour_index = closed_bars(rows,times,segments,pnl,eligible,'1h')
    params = settings['lookback'],settings['fast'],settings['slow'],settings['rsi_period'],settings.get('middle',10)
    def expand(source, mapping):
        f = features(source,*params)
        expanded = np.full((len(rows),6,10),np.nan)
        valid = mapping>=0
        expanded[valid] = f[mapping[valid]]
        return expanded
    p = expand(bars,index)
    h = expand(hours,hour_index)
    return p,h,index


def gates(p, h, params):
    trend,weak,breakout,pullback,bottom,broken,rsi,previous_rsi,momentum,drawdown = np.moveaxis(p,2,0)
    hourly = h[:,:,0] == 1
    ready = np.isfinite(rsi) & np.isfinite(h[:,:,6])
    entry = ((breakout==1) | (pullback==1) | ((bottom==1) & params['bottom']))
    score = (25*(trend==1) + 25*entry + 15*((rsi>=params['rsi_min']) & (rsi<=75)) +
             20*(momentum>0) + 15*(drawdown<=params['stop_atr']))
    allowed = ready & hourly & entry & (rsi>=params['rsi_min']) & (rsi<=75) & (score>=params['entry_score'])
    exit_ = ~ready | (broken==1) | ((weak==1)&(rsi<params['exit_rsi'])) | ((previous_rsi>70)&(rsi<70)) | (drawdown>params['stop_atr']) | (score<params['exit_score'])
    return score,allowed,exit_


def select_orders(score, allowed, exit_, index, eligible, params, start, end):
    selected = np.zeros_like(eligible)
    active = [-1,-1]
    candidates = [-1,-1]
    confirmed = [0,0]
    switches = 0
    last_index = None
    for i in range(start,end):
        for n,j in enumerate(active):
            if j>=0 and exit_[i,j]:
                active[n] = -1
                candidates[n],confirmed[n] = -1,0
        if index[i] != last_index:
            for n, axis in enumerate(AXES):
                old = active[n]
                options = [j for j in axis if allowed[i,j] and not exit_[i,j]]
                best = max(options,key=lambda j:(score[i,j],-j)) if options else -1
                current = active[n]
                if best<0 or best==current or (current>=0 and score[i,best]<score[i,current]+params['margin']):
                    candidates[n],confirmed[n]=-1,0
                else:
                    confirmed[n] = confirmed[n]+1 if candidates[n]==best else 1
                    candidates[n] = best
                    if confirmed[n]>=params['confirm']:
                        active[n] = best
                        candidates[n],confirmed[n] = -1,0
                if old>=0 and active[n]>=0 and active[n]!=old:
                    switches += 1
            last_index = index[i]
        for j in active:
            if j>=0 and eligible[i,j]:
                selected[i,j] = True
    return selected,switches


def metrics(pnl,hits,mask,start,end):
    returns = pnl[start:end]*mask[start:end]
    count = int(mask[start:end].sum())
    net = int(returns.sum())
    wins = int((hits[start:end]&mask[start:end]).sum())
    curve = np.r_[0, np.cumsum(returns.sum(axis=1))]
    return {'orders':count,'wins':wins,'win_rate': wins/count if count else None,
            'net':net/100,'roi':net/(count*STAKE) if count else None,
            'max_drawdown':float((np.maximum.accumulate(curve)-curve).max()/100)}


def research(rows,odds):
    times,segments,pnl,hits,eligible = shadow(rows,odds)
    length = len(rows)
    if length < 1000:
        raise ValueError('需要至少1000条已核验开奖进行时间顺序回测')
    split = int(length*.65)
    train_start = max(0,split-6000)
    best = None
    axis_best = [None,None]
    tested = 0
    for lookback,fast,slow in product((10,20),(5,),(20,30)):
        base = dict(lookback=lookback,fast=fast,slow=slow,rsi_period=14)
        p,h,index = assessments(rows,times,segments,pnl,eligible,base)
        for rsi_min,exit_rsi,stop_atr,entry_score,exit_score,margin,confirm,bottom in product(
            (45,55),(40,45),(2,3),(60,75),(0,45,60),(5,10),(1,2),(False,True)):
            params = {**base,'rsi_min':rsi_min,'exit_rsi':exit_rsi,'stop_atr':stop_atr,
                      'entry_score':entry_score,'exit_score':exit_score,'margin':margin,'confirm':confirm,'bottom':bottom}
            score,allowed,exits = gates(p,h,params)
            mask,switches = select_orders(score,allowed,exits,index,eligible,params,train_start,split)
            m = metrics(pnl,hits,mask,train_start,split)
            tested += 1
            if m['orders'] < max(30,int((split-train_start)*.05)):
                continue
            rank=(m['net'],-m['max_drawdown'],m['orders'])
            if best is None or rank>best[0]:
                best=(rank,params,m,switches)
            for n,axis in enumerate(AXES):
                item=metrics(pnl,hits,mask & np.isin(np.arange(6),axis),train_start,split)
                rank=(item['net'],-item['max_drawdown'],item['orders'])
                if item['orders']>=max(30,int((split-train_start)*.025)) and (axis_best[n] is None or rank>axis_best[n][0]):
                    axis_best[n]=(rank,params)
    if best is None:
        raise ValueError('所有参数组合有效模拟笔数不足')
    _,params,_,_ = best
    p,h,index = assessments(rows,times,segments,pnl,eligible,params)
    score,allowed,exits=gates(p,h,params)
    reference = []
    for axis in AXES:
        reference.append(max(axis,key=lambda j:int(pnl[train_start:split,j].sum())))
    reference_mask = eligible & np.isin(np.arange(6),reference)
    ready = np.isfinite(p[:,:,6]) & np.isfinite(h[:,:,6])
    filters = {
        'ema':ready & (p[:,:,0]==1) & (h[:,:,0]==1),
        'rsi':ready & (p[:,:,6]>=params['rsi_min']) & (p[:,:,6]<=75),
        'support_resistance':ready & ((p[:,:,2]==1) | (p[:,:,3]==1)) & (p[:,:,5]==0),
        'combined_entry':allowed & ~exits,
    }
    axis_settings=[item[1] if item else params for item in axis_best]
    axis_gates=[]
    for setting in axis_settings:
        p_axis,h_axis,i_axis=assessments(rows,times,segments,pnl,eligible,setting)
        axis_gates.append((*gates(p_axis,h_axis,setting),i_axis))
    def axis_optimized(start,end):
        output=np.zeros_like(eligible)
        for axis,setting,(s,a,e,i) in zip(AXES,axis_settings,axis_gates):
            chosen,_=select_orders(s,a,e,i,eligible,setting,start,end)
            output[:,axis]=chosen[:,axis]
        return {'rotation':metrics(pnl,hits,output,start,end),
                'axes':{name:metrics(pnl,hits,output & np.isin(np.arange(6),axis),start,end)
                        for name,axis in zip(('大小','单双'),AXES)}}
    def evaluate(start,end):
        mask,switches=select_orders(score,allowed,exits,index,eligible,params,start,end)
        base={}
        for j,name in enumerate(NAMES):
            one=np.zeros_like(eligible);one[:,j]=eligible[:,j]
            base[name]=metrics(pnl,hits,one,start,end)
        return {'first':rows[start]['id'],'last':rows[end-1]['id'],'draws':end-start,
                'rotation':metrics(pnl,hits,mask,start,end),'switches':switches,'baseline':base,
                'separate_axis_optimization':axis_optimized(start,end),
                'fixed_reference':{'strategies':[NAMES[j] for j in reference],
                                   **metrics(pnl,hits,reference_mask,start,end)},
                'filter_comparison':{name:{strategy:metrics(pnl,hits,eligible & condition & (np.arange(6)==j),start,end)
                                           for j,strategy in enumerate(NAMES)}
                                     for name,condition in filters.items()},
                'axes':{axis:metrics(pnl,hits,mask & np.isin(np.arange(6),indices),start,end)
                        for axis,indices in zip(('大小','单双'),AXES)},
                'selected':{name:metrics(pnl,hits,mask & (np.arange(6)==j),start,end)
                            for j,name in enumerate(NAMES)}}
    validation=evaluate(split,length)
    training=evaluate(train_start,split)
    validated = (training['rotation']['net']>0 and validation['rotation']['net']>0
                 and validation['rotation']['roi']>validation['fixed_reference']['roi']
                 and validation['rotation']['win_rate']>validation['fixed_reference']['win_rate'])
    return {'tested':tested,'params':params,'axis_params':dict(zip(('大小','单双'),axis_settings)),'training':training,
            'validation':validation,'recent_1000':evaluate(max(split,length-1000),length),
            'recent_5000':evaluate(max(0,length-5000),length),
            'recent_10000':evaluate(max(0,length-10000),length),
            'validation_status':'candidate' if validated else 'research_only',
            'source_draws':length,'segments':int(segments[-1])+1,
            'data_sha256':hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest()}


def main():
    from .config import load
    from .db import DB
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--supplement',type=Path)
    parser.add_argument('--output',type=Path,default=Path('data/exports/strategy-rotation-research.json'))
    args=parser.parse_args()
    cfg=load(Path.cwd())
    supplemental=json.loads(args.supplement.read_text(encoding='utf8')) if args.supplement else None
    report=research(read_rows(DB(cfg['database']),supplemental),cfg['odds'])
    report['source']={'local_database':cfg['database'],'supplement_file':str(args.supplement) if args.supplement else None}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
