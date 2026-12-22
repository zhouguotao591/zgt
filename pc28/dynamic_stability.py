"""Research stability-aware rotations against the currently locked dynamic version."""
import argparse
import hashlib
import json
from pathlib import Path
import random
from types import SimpleNamespace

import numpy as np

from .dynamic_policy import RankCache,policy_options
from .dynamic_regime import MetaRank,build_leaves,meta_options,meta_replay
from .dynamic_rotation import DEFAULT,DynamicResearch,bound_policy,choose_fixed,library,prefix_scores,run
from .model import utcnow
from .rotation_recent import feature_bank
from .rotation_search import gates,rolling_edge,simulate
from .strategy_rotation import AXES,metrics,shadow
from .portfolio_guard import apply as apply_guard,prepare as prepare_guard

WINDOWS=(1000,5000,10000)


def make_leaves(current,alternatives,axis):
    label=('大小','单双')[axis]
    result=[current[label]]
    seen={json.dumps(result[0],sort_keys=True)}
    def add(policy):
        key=json.dumps(policy,sort_keys=True)
        if key not in seen:
            seen.add(key);result.append(policy)
    for item in alternatives:
        if label in item:
            add(item[label])
    for option in policy_options(112,expanded=True,advanced=True):
        add(option)
    return result


def options(count):
    rng=random.Random(20261229)
    for base in meta_options(count,fallback=True):
        yield {**base,'risk_weight':rng.choice((0,.1,.25,.5,.75,1)),
               'portfolio_stop':rng.choice((0,300,500,800,1200,1800,2500)),
               'risk_cooldown':rng.choice((1,2,3,4,6)),
               'fallback':rng.choice(('reference','positive',None)),
               'fill_idle':rng.choice((True,False))}


def summaries(pnl,hits,mask,start):
    return [metrics(pnl,hits,mask,max(start,len(pnl)-n),len(pnl)) for n in WINDOWS]+[
        metrics(pnl,hits,mask,start,len(pnl))]


def rank_exact(candidate,reference):
    dnet=[a['net']-b['net'] for a,b in zip(candidate,reference)]
    dhit=[(a['win_rate'] or 0)-(b['win_rate'] or 0) for a,b in zip(candidate,reference)]
    dd=reference[-1]['max_drawdown']-candidate[-1]['max_drawdown']
    recent=sum(x>0 for x in dnet[:3])+sum(x>0 for x in dhit[:3])
    long=int(dnet[-1]>0)+int(dhit[-1]>0)+int(dd>0)
    return (int(recent==6 and dnet[-1]>0 and dhit[-1]>0 and dd>0),recent+long,recent,
            min(dhit[:3]),min(dnet[:3]),dnet[-1],dd)


def shortlist_pairs(left,right,reference,limit=400):
    """Preselect by exact additive profit/hit totals and a drawdown upper bound."""
    def matrix(items):
        return np.asarray([[(r['orders'],r['wins'],r['net'],r['max_drawdown']) for r in item[1]]
                           for item in items],dtype=float)
    a,b=matrix(left),matrix(right)
    refnet=np.array([v['net'] for v in reference])
    refrate=np.array([v['win_rate'] for v in reference])
    hits=[];risk_hits=[]
    for start in range(0,len(a),32):
        total=a[start:start+32,None]+b[None]
        n,w,net,dd=np.moveaxis(total,3,0)
        rate=np.divide(w,n,out=np.zeros_like(n),where=n>0)
        recent=((net[:,:,:3]>refnet[:3]).sum(axis=2)+(rate[:,:,:3]>refrate[:3]).sum(axis=2))
        long=(net[:,:,3]>refnet[3]).astype(int)+(rate[:,:,3]>refrate[3]).astype(int)
        drawdown_score=reference[-1]['max_drawdown']-dd[:,:,3]
        keys=(recent+long,recent,(rate[:,:,:3]-refrate[:3]).min(axis=2),
              (net[:,:,:3]-refnet[:3]).min(axis=2),net[:,:,3],drawdown_score)
        flat=[k.ravel() for k in keys]
        for index in np.lexsort(tuple(reversed(flat)))[-min(limit,len(flat[0])):]:
            i,j=np.unravel_index(index,n.shape[:2])
            hits.append((tuple(key[index] for key in flat),start+i,j))
        if len(hits)>limit*3:
            hits=sorted(hits,reverse=True)[:limit]
        risk_keys=(recent+long,recent,drawdown_score,net[:,:,3],
                   (rate[:,:,:3]-refrate[:3]).min(axis=2))
        risk_flat=[key.ravel() for key in risk_keys]
        for index in np.lexsort(tuple(reversed(risk_flat)))[-min(limit,len(risk_flat[0])):]:
            i,j=np.unravel_index(index,n.shape[:2])
            risk_hits.append((tuple(key[index] for key in risk_flat),start+i,j))
        if len(risk_hits)>limit*3:risk_hits=sorted(risk_hits,reverse=True)[:limit]
    both=sorted(hits,reverse=True)[:limit]+sorted(risk_hits,reverse=True)[:limit]
    seen=set();result=[]
    for item in both:
        key=item[1],item[2]
        if key not in seen:
            seen.add(key);result.append(item)
    return result


def guard_options(count=96):
    rng=random.Random(20261231)
    seen=set()
    while len(seen)<count:
        rule=dict(step=rng.choice((25,50,100,200)),threshold=rng.choice((400,600,800,1000,1500,2000,2500,3000)),
                  cooldown=rng.choice((1,2,3,4,6)),window=rng.choice((100,250,500,1000)),
                  mode=rng.choice(('pause','reduce')),recover_positive=rng.choice((True,False)),
                  require_negative=rng.choice((True,False)))
        key=tuple(rule.values())
        if key not in seen:
            seen.add(key);yield rule


def search(prefix,masks,rows,pnl,hits,warmup,current,alternatives,count=2048,current_guard=None):
    cache=RankCache(prefix);material=[];pools=[];reference_axes=[]
    for axis in range(2):
        policies=make_leaves(current,alternatives,axis)
        states,tracks,sums=build_leaves(prefix,masks,rows,axis,policies,pnl,hits,cache,warmup)
        reference_axes.append(states[0][0])
        rank=MetaRank(sums)
        pool=[(None,summaries(pnl,hits,states[0][0],warmup))]
        for i,rule in enumerate(options(count),1):
            result,*_=meta_replay(tracks,sums,rows,axis,rule,warmup,rank,pnl)
            result_metrics=summaries(pnl,hits,result,warmup)
            if all(r['orders']>=minimum for r,minimum in zip(result_metrics,(20,70,100,150))):
                pool.append((rule,result_metrics))
            if i%256==0:
                print('stability rules',axis*count+i,2*count,flush=True)
        pools.append(pool);material.append((policies,states,tracks,sums,rank))
    previous,_=apply_guard(reference_axes[0]|reference_axes[1],pnl,current_guard,warmup)
    reference=summaries(pnl,hits,previous,warmup)
    pairs=shortlist_pairs(*pools,reference)
    exact_cache={}
    def replay(axis,index):
        key=axis,index
        if key not in exact_cache:
            rule=pools[axis][index][0]
            policies,states,tracks,sums,rank=material[axis]
            exact_cache[key]=states[0][0] if rule is None else meta_replay(tracks,sums,rows,axis,rule,warmup,rank,pnl)[0]
        return exact_cache[key]
    best=None
    top=[]
    for _,i,j in pairs:
        combined=replay(0,i)|replay(1,j)
        score=rank_exact(summaries(pnl,hits,combined,warmup),reference)
        if best is None or score>best[0]:
            best=(score,i,j,combined,None)
        if len(top)<32 or score>top[-1][0]:
            top.append((score,i,j,combined))
            top.sort(key=lambda r:r[0],reverse=True)
            del top[32:]
    top.append((rank_exact(reference,reference),0,0,reference_axes[0]|reference_axes[1]))
    guards=list(guard_options())
    guard_tested=0
    for _,i,j,combined in top:
        prepared={}
        for guard in guards:
            step=guard['step']
            if step not in prepared:
                prepared[step]=prepare_guard(combined,pnl,step,warmup)
            guarded,_=apply_guard(combined,pnl,guard,warmup,prepared[step])
            score=rank_exact(summaries(pnl,hits,guarded,warmup),reference)
            if score>best[0]:
                best=(score,i,j,guarded,guard)
            guard_tested+=1
    _,left,right,dynamic,guard=best
    specs=[]
    for n,index in enumerate((left,right)):
        rule=pools[n][index][0]
        specs.append(current[('大小','单双')[n]] if rule is None else
                     {'type':'regime','rule':rule,'leaves':material[n][0]})
    return specs,dynamic,previous,guard,{'tested':2*count,'cross_pairs':len(pools[0])*len(pools[1]),
                                'exact_drawdown_pairs':len(pairs),'leaf_policies':sum(len(m[0]) for m in material),
                                'portfolio_guard_tested':guard_tested}


def main():
    from .config import load
    from .db import DB
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count',type=int,default=2048)
    parser.add_argument('--cutoff',type=int)
    args=parser.parse_args()
    root=Path.cwd();cfg=load(root)
    engine=DynamicResearch(SimpleNamespace(root=root,db=DB(root/cfg['database']),cfg=cfg))
    parent=engine.path.parent
    current_report=engine.saved['report']
    current={label:bound_policy(rule,current_report['candidates']) for label,rule in current_report['policies'].items()}
    alternatives=[]
    for filename in ('dynamic-rotation-v2-reference.json','dynamic-rotation-v3-reference.json',
                     'dynamic-rotation-v4-initial.json','dynamic-rotation-v4-final-research.json'):
        loc=parent/filename
        if loc.is_file():
            r=json.loads(loc.read_text(encoding='utf8'))['report']
            alternatives.append({label:bound_policy(rule,r['candidates']) for label,rule in r['policies'].items()})
    rows=engine.inputs()
    if args.cutoff:rows=[r for r in rows if r['id']<=args.cutoff]
    times,segments,pnl,hits,eligible=shadow(rows,cfg['odds'])
    specs=list(library(DEFAULT))
    digest=hashlib.sha256(json.dumps([rows,specs,cfg['odds']],sort_keys=True).encode()).hexdigest()
    cachefile=parent/'dynamic-stability-shadow-cache.npz'
    masks=None
    if cachefile.exists():
        with np.load(cachefile,allow_pickle=False) as saved:
            if str(saved['digest'])==digest:masks=saved['masks']
            else:
                old=saved['masks']
                olddigest=hashlib.sha256(json.dumps([rows,specs[:len(old)],cfg['odds']],sort_keys=True).encode()).hexdigest()
                if str(saved['digest'])==olddigest:masks=list(old)
    if masks is None or len(masks)<len(specs):
        # Reuse the earlier 1,152 tracks if the exact data snapshot matches.
        oldcache=parent/'dynamic-rotation-shadow-cache.npz'
        if masks is None and oldcache.exists():
            with np.load(oldcache,allow_pickle=False) as saved:
                olddigest=hashlib.sha256(json.dumps([rows,specs[:1152],cfg['odds']],sort_keys=True).encode()).hexdigest()
                if str(saved['digest'])==olddigest:masks=list(saved['masks'])
        if masks is None:masks=[]
        describe=feature_bank(rows,times,segments,pnl,eligible,0)
        edges={};shape=None
        for i,spec in enumerate(specs[len(masks):],len(masks)+1):
            key=tuple(spec[k] for k in ('period','lookback','fast','middle','slow','rsi_period'))
            if key!=shape:p,h,index=describe(spec);shape=key
            w=spec['edge_window']
            if w not in edges:edges[w]=rolling_edge(pnl,eligible,segments,w)
            mask,_=simulate(*gates(p,h,spec,edges[w]),index,eligible,spec,0,len(rows))
            masks.append(mask)
            if i%128==0:print('shadow',i,len(specs),flush=True)
        masks=np.asarray(masks);np.savez_compressed(cachefile,digest=digest,masks=masks)
    prefix=prefix_scores(pnl,hits,masks)
    policies,dynamic,previous,guard,info=search(prefix,masks,rows,pnl,hits,DEFAULT['warmup'],current,alternatives,args.count,
                                              current_report.get('portfolio_rule'))
    recent=summaries(pnl,hits,dynamic,DEFAULT['warmup'])
    reference=summaries(pnl,hits,previous,DEFAULT['warmup'])
    score=rank_exact(recent,reference)
    out={'version':'stability-research-v1','created':utcnow(),'cutoff':rows[-1]['id'],'source_draws':len(rows),
         'candidates':len(specs),'policy_search':info,'policies':dict(zip(('大小','单双'),policies)),
         'reference_policies':current,'improved_previous':bool(score[0]),'rank':list(score),
         'portfolio_rule':guard,'reference_portfolio_rule':current_report.get('portfolio_rule'),
         'windows':{str(n):{'dynamic':a,'previous_dynamic':b} for n,a,b in zip((*WINDOWS,'overall'),recent,reference)}}
    file=parent/'dynamic-rotation-stability-research.json'
    file.write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({key:out[key] for key in ('cutoff','candidates','policy_search','improved_previous','rank','windows')},ensure_ascii=False))


if __name__=='__main__':main()
