"""Multi-window fixed-100U parameter search for recent history."""
import argparse
import hashlib
from itertools import product
import json
from pathlib import Path
import random

import numpy as np

from .rotation_search import gates, rolling_edge, settings_choices, simulate
from .strategy_rotation import AXES, NAMES, closed_bars, features, metrics, read_rows, shadow

WINDOWS=(1000,5000,10000)
MIN_ORDERS=(50,200,400)


def window_results(pnl,hits,mask):
    return [metrics(pnl,hits,mask,len(pnl)-n,len(pnl)) for n in WINDOWS]


def objective(results):
    if any(r['orders']<minimum for r,minimum in zip(results,MIN_ORDERS)):
        return None
    rates=[r['win_rate'] for r in results]
    profits=[r['net'] for r in results]
    return (sum(p>0 and win>.5 for p,win in zip(profits,rates)),
            min(rates),sum(rates)/len(rates),min(r['roi'] for r in results),
            sum(profits),-max(r['max_drawdown'] for r in results))


def feature_bank(rows,times,segments,pnl,eligible,start):
    bars={}
    def get(interval):
        if interval not in bars:
            bars[interval]=closed_bars(rows,times,segments,pnl,eligible,interval)
        return bars[interval]
    def describe(setting):
        args=(setting['lookback'],setting['fast'],setting['slow'],setting['rsi_period'],setting['middle'])
        def expand(interval):
            source,mapping=get(interval)
            mapping=mapping[start:]
            result=np.full((len(mapping),6,10),np.nan)
            valid=mapping>=0
            if valid.any():
                f=features(source,*args,first=int(mapping[valid].min()))
                result[valid]=f[mapping[valid]]
            return result,mapping
        p,index=expand(f"{setting['period']}p")
        h,_=expand('1h')
        return p,h,index
    return describe


def options(rng,count):
    for value in settings_choices(rng,count):
        value.update(edge_window=rng.choice((20,50,100,200,400)),
                     edge_weight=rng.choice((0,20,50,100,150)),
                     edge_entry=rng.choice((-.5,-.15,-.05,0,.02,.05)),
                     edge_exit=rng.choice((None,-.15,-.05,0)),
                     exit_hourly_weak=rng.choice((True,False)))
        yield value


def search(rows,odds,structures=96,per_structure=128):
    if len(rows)<10000:
        raise ValueError('需要至少10000期数据')
    times,segments,all_pnl,all_hits,all_eligible=shadow(rows,odds)
    start=len(rows)-10000
    pnl,hits,eligible=all_pnl[start:],all_hits[start:],all_eligible[start:]
    edges={n:rolling_edge(all_pnl,all_eligible,segments,n)[start:] for n in (20,50,100,200,400)}
    descriptor=feature_bank(rows,times,segments,all_pnl,all_eligible,start)
    rng=random.Random(20261219)
    structures_available=list(product((3,5,10,15,20,30,50,100),(5,8,10,15,20,30,45),
                                       ((3,7,15),(4,8,16),(5,10,20),(5,10,30),
                                        (8,15,35),(10,20,50),(12,26,55)),(5,7,10,14,21,28)))
    winners=[[],[],[]]
    tested=0
    membership=[np.isin(np.arange(6),axis) for axis in AXES]

    def keep(group,setting,mask):
        results=window_results(pnl,hits,mask)
        rank=objective(results)
        if rank is None:
            return
        top=winners[group]
        maximum=1 if group==0 else 32
        if len(top)>=maximum and rank<=top[-1][0]:
            return
        top.append((rank,setting.copy(),mask.copy(),results))
        top.sort(key=lambda item:item[0],reverse=True)
        del top[maximum:]

    def evaluate(base,p,h,index,extra):
        nonlocal tested
        setting={**base,**extra}
        edge=edges[setting['edge_window']]
        mask,_=simulate(*gates(p,h,setting,edge),index,eligible,setting,0,len(rows)-start)
        keep(0,setting,mask)
        keep(1,setting,mask&membership[0])
        keep(2,setting,mask&membership[1])
        tested+=1

    for i,(period,lookback,(fast,middle,slow),rsi) in enumerate(rng.sample(structures_available,structures),1):
        base=dict(period=period,lookback=lookback,fast=fast,middle=middle,slow=slow,rsi_period=rsi)
        descriptors=descriptor(base)
        for extra in options(rng,per_structure):
            evaluate(base,*descriptors,extra)
        if i%8==0:
            print(f'已测试 {tested} 组近期多窗口参数',flush=True)
    # Refine the strongest candidates, varying one or several entry/rotation controls.
    refinements={'entry_score':(40,50,60,70,80),'exit_score':(0,25,35,45,55,65),
                 'rsi_min':(35,40,45,50,55,60),'rsi_max':(65,70,75,80,90),
                 'exit_rsi':(25,30,35,40,45,50),'stop_atr':(1,1.5,2,2.5,3,4,5,6,8),
                 'margin':(0,3,5,8,10,15,20),'confirm':(1,2,3,4),
                 'min_hold':(0,1,2,3,4),'max_hold':(0,1,2,3,4,6,8,12,16),
                 'cooldown':(0,1,2,3,4),'edge_window':(20,50,100,200,400),
                 'edge_weight':(0,20,50,100,150,200),'edge_entry':(-.5,-.15,-.05,0,.02,.05),
                 'edge_exit':(None,-.2,-.1,-.05,0),'exit_hourly_weak':(False,True)}
    bases=('period','lookback','fast','middle','slow','rsi_period')
    seen=set()
    seeds=[item[1] for group in winners for item in group[:5]]
    for seed in seeds:
        base={key:seed[key] for key in bases}
        descriptors=descriptor(base)
        for _ in range(100):
            setting=seed.copy()
            for key in rng.sample(list(refinements),rng.choice((1,2,3,4))):
                setting[key]=rng.choice(refinements[key])
            if (setting['exit_score']>setting['entry_score'] or setting['rsi_min']>=setting['rsi_max']
                or (setting['max_hold'] and setting['max_hold']<setting['min_hold'])):
                continue
            key=tuple(sorted(setting.items()))
            if key not in seen:
                seen.add(key)
                evaluate(base,*descriptors,{k:v for k,v in setting.items() if k not in bases})
    if any(not group for group in winners):
        raise ValueError('未找到满足最低订单量的候选')
    shared=winners[0][0]
    best=None
    for left,right in product(winners[1],winners[2]):
        mask=left[2]|right[2]
        result=window_results(pnl,hits,mask)
        rank=objective(result)
        if rank is not None and (best is None or rank>best[0]):
            best=(rank,left,right,mask,result)
    rank,left,right,mask,results=best
    # The same state is replayed continuously across all three overlapping windows.
    def summarize(pnl,hits,mask,start,end):
        return {'draws':end-start,'rotation':metrics(pnl,hits,mask,start,end),
                'axes':{name:metrics(pnl,hits,mask&member,start,end)
                        for name,member in zip(('大小','单双'),membership)},
                'selected_strategies':{name:metrics(pnl,hits,mask&(np.arange(6)==i),start,end)
                                       for i,name in enumerate(NAMES)}}
    def summaries(mask):
        return {str(n):{'first':rows[-n]['id'],'last':rows[-1]['id'],
                        **summarize(pnl,hits,mask,len(pnl)-n,len(pnl))} for n in WINDOWS}
    # Earlier history is a retrospective comparison, since it has been examined in the previous run.
    older_descriptor=feature_bank(rows,times,segments,all_pnl,all_eligible,0)
    older_masks=[]
    for item,member in zip((left,right),membership):
        setting=item[1]
        p,h,index=older_descriptor(setting)
        edge=rolling_edge(all_pnl,all_eligible,segments,setting['edge_window'])
        earlier,_=simulate(*gates(p,h,setting,edge),index,all_eligible,setting,0,start)
        older_masks.append(earlier&member)
    older_mask=older_masks[0]|older_masks[1]
    return {'tested':tested,'source_draws':len(rows),'data_sha256':hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest(),
            'scope':'近期1000/5000/10000期为重叠的选参样本；更早历史为已查看过的回顾对照。',
            'min_orders':dict(zip(map(str,WINDOWS),MIN_ORDERS)),
            'parameters':{'shared':shared[1],'大小':left[1],'单双':right[1]},
            'shared':summaries(shared[2]),'separate':summaries(mask),
            'earlier_retro':{'first':rows[0]['id'],'last':rows[start-1]['id'],
                             **summarize(all_pnl[:start],all_hits[:start],older_mask,0,start)} if start else None,
            'all_windows_positive':all(r['net']>0 and r['win_rate']>.5 for r in results),
            'validation_status':'in_sample_only'}


def main():
    from .config import load
    from .db import DB
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--older',type=Path,required=True)
    parser.add_argument('--seen',type=Path,required=True)
    parser.add_argument('--output',type=Path,default=Path('data/exports/strategy-rotation-recent.json'))
    parser.add_argument('--structures',type=int,default=96)
    parser.add_argument('--per-structure',type=int,default=128)
    args=parser.parse_args()
    cfg=load(Path.cwd())
    supplemental=json.loads(args.older.read_text(encoding='utf8'))+json.loads(args.seen.read_text(encoding='utf8'))
    report=search(read_rows(DB(cfg['database']),supplemental),cfg['odds'],args.structures,args.per_structure)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({k:report[k] for k in ('tested','source_draws','all_windows_positive')},ensure_ascii=False))


if __name__=='__main__':
    main()
