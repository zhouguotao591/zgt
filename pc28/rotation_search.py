"""Expanded fixed-stake rotation search with an earlier, unused holdout."""
import argparse
import hashlib
from itertools import product
import json
from pathlib import Path
import random

import numpy as np

from .strategy_rotation import AXES, NAMES, assessments, metrics, read_rows, shadow


def gates(period, hour, settings, recent_edge=None, time_filter=None):
    trend, weak, breakout, pullback, bottom, broken, rsi, previous_rsi, momentum, drawdown = np.moveaxis(period, 2, 0)
    mode = settings['entry_mode']
    patterns = {'breakout': breakout == 1, 'pullback': pullback == 1,
                'reversal': bottom == 1, 'mixed': (breakout == 1) | (pullback == 1) | (bottom == 1),
                'trend': trend == 1}
    entry = patterns[mode]
    rsi_ok = (rsi >= settings['rsi_min']) & (rsi <= settings['rsi_max'])
    ready = np.isfinite(rsi)
    hourly = np.ones_like(ready)
    if settings['hour_filter'] != 'off':
        ready &= np.isfinite(hour[:, :, 6])
        hourly = hour[:, :, 0] == 1 if settings['hour_filter'] == 'up' else hour[:, :, 1] != 1
    score = (25*(trend == 1) + 25*entry + 15*rsi_ok + 20*(momentum > 0)
             + 15*(drawdown <= settings['stop_atr']))
    if time_filter is not None:
        score = score + time_filter.bonus
    priority = score + settings['momentum_weight'] * np.clip(np.nan_to_num(momentum), -4, 4)
    allowed = ready & hourly & entry & rsi_ok & (score >= settings['entry_score'])
    exits = (~ready | (broken == 1) | ((weak == 1) & (rsi < settings['exit_rsi']))
             | (drawdown > settings['stop_atr']) | (score < settings['exit_score']))
    if settings['exit_overbought']:
        exits |= (previous_rsi > 70) & (rsi < 70)
    if recent_edge is not None:
        known=np.isfinite(recent_edge)
        priority += settings['edge_weight'] * np.clip(np.nan_to_num(recent_edge), -0.5, 0.5)
        allowed &= known & (recent_edge>=settings['edge_entry'])
        if settings['edge_exit'] is not None:
            exits |= ~known | (recent_edge<settings['edge_exit'])
    if settings.get('exit_hourly_weak'):
        exits |= (hour[:,:,1]==1)
    if time_filter is not None:
        allowed &= time_filter.entry
        exits |= time_filter.exit | (time_filter.drawdown > settings['stop_atr'])
    return priority, allowed, exits


def rolling_edge(pnl,eligible,segments,lookback):
    """Realized return rate of each fixed-stake shadow over prior draws only."""
    result=np.full(pnl.shape,np.nan)
    starts=np.r_[0,1+np.flatnonzero(segments[1:]!=segments[:-1]),len(segments)]
    for start,end in zip(starts[:-1],starts[1:]):
        if end-start<=lookback:
            continue
        amounts=np.vstack((np.zeros(6,dtype=np.int64),np.cumsum(pnl[start:end],axis=0)))
        counts=np.vstack((np.zeros(6,dtype=np.int64),np.cumsum(eligible[start:end],axis=0)))
        index=np.arange(lookback,end-start)
        n=counts[index]-counts[index-lookback]
        net=amounts[index]-amounts[index-lookback]
        np.divide(net,n*10000,out=result[start+lookback:end],where=n>=lookback*.8)
    return result


def simulate(priority, allowed, exits, index, eligible, settings, start, end, state=None):
    """Process only changes to closed bars, then apply each selection to its draw interval."""
    selected = np.zeros((end-start, 6), dtype=bool)
    if start >= end:
        return selected, 0
    changed = (index[start+1:end] != index[start:end-1])
    changed |= (allowed[start+1:end] != allowed[start:end-1]).any(axis=1)
    changed |= (exits[start+1:end] != exits[start:end-1]).any(axis=1)
    points = np.r_[start, start+1+np.flatnonzero(changed), end]
    active = [-1,-1]
    waiting = [-1,-1]
    counts = [0,0]
    since = [0,0]
    cooldown = [0,0]
    switches = 0
    previous_index = None
    bar = -1
    if state:
        active, waiting, counts, since, cooldown, previous_index, bar, prior_allowed, prior_exits = state
        if (index[start] == previous_index and np.array_equal(allowed[start],prior_allowed)
                and np.array_equal(exits[start],prior_exits)):
            for j in active:
                if j>=0:
                    selected[:points[1]-start,j] = eligible[start:points[1],j]
            points = points[1:]
    for i, stop in zip(points[:-1].tolist(), points[1:].tolist()):
        new_bar = index[i] != previous_index
        if new_bar:
            bar += 1
            previous_index = index[i]
        for axis_no, axis in enumerate(AXES):
            current = active[axis_no]
            expired = settings['max_hold'] and bar-since[axis_no]>=settings['max_hold']
            if current>=0 and (exits[i,current] or expired):
                active[axis_no] = current = -1
                waiting[axis_no],counts[axis_no] = -1,0
                cooldown[axis_no] = bar+settings['cooldown']
            if new_bar:
                best = -1
                for j in axis:
                    if allowed[i,j] and not exits[i,j] and (best<0 or priority[i,j]>priority[i,best]):
                        best=j
                can_switch = current<0 or (bar-since[axis_no]>=settings['min_hold'] and
                                            best>=0 and priority[i,best]>=priority[i,current]+settings['margin'])
                if best<0 or best==current or not can_switch or bar<cooldown[axis_no]:
                    waiting[axis_no],counts[axis_no] = -1,0
                else:
                    counts[axis_no] = counts[axis_no]+1 if waiting[axis_no]==best else 1
                    waiting[axis_no]=best
                    if counts[axis_no]>=settings['confirm']:
                        switches += int(current>=0)
                        active[axis_no],since[axis_no]=best,bar
                        waiting[axis_no],counts[axis_no]=-1,0
            chosen=active[axis_no]
            if chosen>=0:
                selected[i-start:stop-start,chosen]=eligible[i:stop,chosen]
    if state is not None:
        state[:] = [active,waiting,counts,since,cooldown,int(previous_index),bar,
                    allowed[end-1].tolist(),exits[end-1].tolist()]
    return selected,switches


def structural_choices(rng, count):
    structures = list(product((5,10,20,30,50), (6,10,20,30),
                              ((3,7,15),(5,10,20),(5,10,30),(8,15,35),(10,20,50)),
                              (7,14,21)))
    for period,lookback,(fast,middle,slow),rsi in rng.sample(structures,count):
        yield dict(period=period,lookback=lookback,fast=fast,middle=middle,slow=slow,rsi_period=rsi)


def settings_choices(rng, count):
    seen=set()
    while len(seen)<count:
        low=rng.choice((35,40,45,50,55,60))
        setting=dict(entry_mode=rng.choice(('breakout','pullback','reversal','mixed','trend')),
                     hour_filter=rng.choice(('up','not_down','off')),
                     rsi_min=low,rsi_max=rng.choice((65,70,75,80,90)),
                     exit_rsi=rng.choice((30,35,40,45,50)),
                     stop_atr=rng.choice((1.5,2,2.5,3,4,6)),
                     entry_score=rng.choice((45,60,75,85)),exit_score=rng.choice((0,30,45,60)),
                     margin=rng.choice((0,5,10,15)),confirm=rng.choice((1,2,3)),
                     min_hold=rng.choice((0,1,2,4)),max_hold=rng.choice((0,2,4,8,16)),
                     cooldown=rng.choice((0,1,2,3)),exit_overbought=rng.choice((True,False)),
                     momentum_weight=rng.choice((0,2,5)))
        if (setting['exit_score']>setting['entry_score'] or
            (setting['max_hold'] and setting['max_hold']<setting['min_hold'])):
            continue
        key=tuple(setting.values())
        if key not in seen:
            seen.add(key)
            yield setting


def fold_score(pnl,hits,mask,folds):
    results=[metrics(pnl,hits,mask,a,b) for a,b in folds]
    if any(r['orders']<max(30,int((b-a)*.03)) for r,(a,b) in zip(results,folds)):
        return None
    profits=[r['net'] for r in results]
    total=sum(profits)
    return (total+min(profits)*.75, sum(v>0 for v in profits), total,
            -max(r['max_drawdown'] for r in results))


def search(rows,odds,development_end,structures=48,per_structure=128):
    if not 4000<=development_end<len(rows):
        raise ValueError('需要独立的较早开发及留出数据')
    train_end=int(development_end*.75)
    fold_edges=np.linspace(0,train_end,4,dtype=int).tolist()
    folds=list(zip(fold_edges,fold_edges[1:]))
    times,segments,pnl,hits,eligible=shadow(rows,odds)
    rng=random.Random(20261218)
    leaders=[None,None,None]
    tested=0
    membership=[np.isin(np.arange(6),axis) for axis in AXES]
    for i,base in enumerate(structural_choices(rng,structures),1):
        descriptors=assessments(rows[:train_end],times[:train_end],segments[:train_end],
                                pnl[:train_end],eligible[:train_end],base)
        p,h,index=descriptors
        for options in settings_choices(rng,per_structure):
            setting={**base,**options}
            mask,_=simulate(*gates(p,h,setting),index,eligible,setting,0,train_end)
            for candidate,selection in enumerate((mask,mask & membership[0],mask & membership[1])):
                rank=fold_score(pnl,hits,selection,folds)
                if rank is not None and (leaders[candidate] is None or rank>leaders[candidate][0]):
                    leaders[candidate]=(rank,setting)
            tested+=1
        if i%8==0:
            print(f'已搜索 {tested} 组参数',flush=True)
    if any(item is None for item in leaders):
        raise RuntimeError('没有满足各训练折最小订单量的候选')
    shared, size, parity=(r[1] for r in leaders)
    selected=[]
    for setting in (shared,size,parity):
        p,h,index=assessments(rows,times,segments,pnl,eligible,setting)
        selected.append((setting,index,gates(p,h,setting)))
    best_fixed=[]
    for axis in AXES:
        best_fixed.append(max(axis,key=lambda j:int(pnl[:train_end,j].sum())))
    def evaluate(start,end):
        masks=[]; switches=[]
        for setting,index,gate in selected:
            mask,sw=simulate(*gate,index,eligible,setting,start,end)
            masks.append(mask);switches.append(sw)
        combined=(masks[1]&membership[0])|(masks[2]&membership[1])
        y=pnl[start:end]; hit=hits[start:end]
        def measure(mask):
            return metrics(y,hit,mask,0,len(y))
        return {'first':rows[start]['id'],'last':rows[end-1]['id'],'draws':end-start,
                'shared':measure(masks[0]),'separate':measure(combined),
                'axes':{name:measure(combined & member) for name,member in zip(('大小','单双'),membership)},
                'fixed_reference':{'strategies':[NAMES[j] for j in best_fixed],
                                   **measure(eligible[start:end]&np.isin(np.arange(6),best_fixed))},
                'strategy_baseline':{name:measure(eligible[start:end]&(np.arange(6)==j)) for j,name in enumerate(NAMES)},
                'selected_strategies':{name:measure(combined & (np.arange(6)==j)) for j,name in enumerate(NAMES)},
                'shared_switches':switches[0]}
    training=evaluate(0,train_end)
    independent=evaluate(train_end,development_end)
    previously_seen=evaluate(development_end,len(rows))
    report={'tested':tested,'source_draws':len(rows),'segments':int(segments[-1])+1,
            'data_sha256':hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest(),
            'train_folds':[evaluate(a,b) for a,b in folds],
            'parameters':{'shared':shared,'大小':size,'单双':parity},
            'training':training,'independent_holdout':independent,'previously_seen':previously_seen,
            'recent_1000':evaluate(len(rows)-1000,len(rows)),
            'recent_5000':evaluate(len(rows)-5000,len(rows)),
            'recent_10000':evaluate(len(rows)-10000,len(rows))}
    report['validation_status']='candidate' if (
        training['separate']['net']>0 and independent['separate']['net']>0
        and independent['separate']['roi']>independent['fixed_reference']['roi']
        and independent['separate']['win_rate']>independent['fixed_reference']['win_rate']
        and previously_seen['separate']['net']>0
    ) else 'research_only'
    return report


def main():
    from .config import load
    from .db import DB
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--older',type=Path,required=True)
    parser.add_argument('--seen',type=Path,required=True)
    parser.add_argument('--output',type=Path,default=Path('data/exports/strategy-rotation-expanded.json'))
    parser.add_argument('--structures',type=int,default=48)
    parser.add_argument('--per-structure',type=int,default=128)
    args=parser.parse_args()
    cfg=load(Path.cwd())
    older=json.loads(args.older.read_text(encoding='utf8'))
    seen=json.loads(args.seen.read_text(encoding='utf8'))
    rows=read_rows(DB(cfg['database']),older+seen)
    boundary=min(r['id'] for r in seen)
    development_end=sum(r['id']<boundary for r in rows)
    report=search(rows,cfg['odds'],development_end,args.structures,args.per_structure)
    report['sources']={'older':str(args.older),'previously_seen':str(args.seen),'local':cfg['database']}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({key:report[key] for key in ('tested','source_draws','validation_status')},ensure_ascii=False))


if __name__=='__main__':
    main()
