"""Research a third layer that rotates between already simulated selection policies."""
from collections import OrderedDict
import random
import numpy as np

from .dynamic_policy import RankCache, best_cross_pair, compare, replay_policy
from .strategy_rotation import AXES


def leaves(reference,alternatives,axis,count=48):
    """Use previously studied rules plus bounded, deterministic variations."""
    name=('大小','单双')[axis]
    rng=random.Random(20261225+axis)
    result=[];seen=set()
    def add(rule):
        key=tuple(sorted(rule.items()))
        if key not in seen:
            seen.add(key);result.append(dict(rule))
    add(reference[name])
    for alternative in alternatives:
        if name in alternative:
            add(alternative[name])
    original=result.copy()
    variants={'step':(25,50,75,100,150,200,250),
              'ranking':('recent','balanced','stable','medium','long','fast','persistent','adaptive','consistency'),
              'quality':('strict','balanced','relaxed','persistent','short','long_confirmed','high_hit'),
              'trial_blocks':(1,2,3,4),'trial_min':(5,8,12,16,20,30),
              'trial_win':(.5,.52,.53,.55,.58),'rank_margin':(0,.01,.025,.05),
              'pause_window':(0,50,100,250,500,1000),'pause_roi':(-.10,-.05,0),
              'cooldown':(0,1,2,3),'promotion':('roi','net','both'),
              'max_active_blocks':(0,2,4,8,16),'loss_limit':(0,300,500,800),
              'take_profit':(0,300,500,800,1200)}
    while len(result)<count:
        rule=rng.choice(original).copy()
        for key in rng.sample(list(variants),rng.choice((1,2,3,4))):
            rule[key]=rng.choice(variants[key])
        if rng.random()<.3:
            rule.pop('pool_limit',None)
        add(rule)
    return result


def build_leaves(prefix,masks,rows,axis,policies,pnl,hits,cache,warmup,live=None):
    states=[]
    for policy in policies:
        trace={} if live is not None else None
        states.append(replay_policy(prefix,masks,rows,pnl,hits,axis,policy,warmup,cache,trace))
        if live is not None:
            live.append(trace)
    trajectories=np.asarray([state[0] for state in states])
    pay=(trajectories*pnl).sum(axis=2)
    count=trajectories.sum(axis=2)
    win=(trajectories&hits).sum(axis=2)
    totals=np.stack([count,win,pay],axis=2)
    sums=np.zeros((len(policies),len(rows)+1,3),dtype=np.int32)
    sums[:,1:]=np.cumsum(totals,axis=1)
    return states,trajectories,sums


class MetaRank:
    def __init__(self,sums):
        self.sums=sums
        self.cache=OrderedDict()
        self.risks=OrderedDict()

    def get(self,cutoff,window):
        key=cutoff,window
        if key not in self.cache:
            self.cache[key]=self.sums[:,cutoff]-self.sums[:,max(0,cutoff-window)]
            if len(self.cache)>12000:
                self.cache.popitem(last=False)
        else:
            self.cache.move_to_end(key)
        return self.cache[key]

    def drawdown(self,cutoff,window):
        key=cutoff,window
        if key not in self.risks:
            equity=self.sums[:,max(0,cutoff-window):cutoff+1,2]
            self.risks[key]=(np.maximum.accumulate(equity,axis=1)-equity).max(axis=1)
            if len(self.risks)>12000:
                self.risks.popitem(last=False)
        else:
            self.risks.move_to_end(key)
        return self.risks[key]


def meta_replay(trajectories,sums,rows,axis,rule,warmup,cache,pnl=None,live=None):
    result=np.zeros_like(trajectories[0])
    active=0 if rule.get('fallback')=='reference' else None
    pending=None
    started=warmup
    confirmed=0
    last_switch=warmup
    changes=[]
    chosen=active
    equity=peak=0
    paused_until=warmup
    for cutoff in range(warmup,len(rows)+1,rule['step']):
        stop=min(len(rows),cutoff+rule['step'])
        short=cache.get(cutoff,rule['short'])
        long=cache.get(cutoff,rule['long'])
        n,w,net=short.T
        ln,lw,lnet=long.T
        r1=np.divide(net,n*10000,out=np.full(len(n),-1.),where=n>0)
        r2=np.divide(lnet,ln*10000,out=np.full(len(n),-1.),where=ln>0)
        hit=np.divide(w,n,out=np.zeros(len(n)),where=n>0)
        score=rule['weight']*r1+(1-rule['weight'])*r2-.2/np.sqrt(np.maximum(n,1))
        if rule.get('risk_weight'):
            score-=rule['risk_weight']*cache.drawdown(cutoff,rule['long'])/(np.maximum(ln,1)*10000)
        if rule['metric']=='win':
            score+=.5*(hit-.5)
        elif rule['metric']=='net':
            score+=np.clip(net/(rule['short']*10000),-.5,.5)
        valid=(n>=rule['min_orders'])&(ln>=rule['min_orders'])&(r1>=rule['min_roi'])
        if rule['require_long']:
            valid &= r2>0
        rankings=np.argsort(-score,kind='stable')
        best=next((int(i) for i in rankings if valid[i]),None)
        old=active
        if rule.get('portfolio_stop') and peak-equity>=rule['portfolio_stop']*100:
            active=None;pending=None;confirmed=0
            paused_until=cutoff+rule.get('risk_cooldown',1)*rule['step']
            peak=equity
        if cutoff<paused_until:
            chosen=None
            if live is not None:
                live.clear()
            continue
        if active is not None and n[active]>=rule['min_orders'] and r1[active]<rule['pause_roi']:
            active=0 if rule.get('fallback')=='reference' else None
        if pending is not None and cutoff-started>=rule['trial_blocks']*rule['step']:
            recent=sums[pending,cutoff]-sums[pending,started]
            if recent[0]>=rule['trial_min'] and recent[2]>0 and recent[1]/recent[0]>.5 and valid[pending]:
                if active is None or score[pending]>score[active]+rule['margin']:
                    active=pending;last_switch=cutoff
            pending=None;confirmed=0
        if best is not None and best!=active and (active is None or
                (cutoff-last_switch>=rule['hold']*rule['step'] and score[best]>score[active]+rule['margin'])):
            if pending!=best:
                pending=best;started=cutoff;confirmed=1
            else:
                confirmed+=1
            if rule['trial_blocks']==0 and confirmed>=rule['confirm']:
                active=best;pending=None;confirmed=0;last_switch=cutoff
        elif pending is not None and rule['trial_blocks']==0:
            pending=None;confirmed=0
        if old!=active:
            changes.append({'cutoff':rows[cutoff-1]['id'],'axis':('大小','单双')[axis],
                            'active_leaf':active,'previous_leaf':old,'reason':'根据前期已结算影子规则重新选择'})
        chosen=active
        fallback=rule.get('fallback')
        fallback_ok=fallback=='reference' or (fallback=='positive' and valid[0])
        if chosen is None and fallback_ok:
            chosen=0
        if live is not None:
            live.clear()
            if chosen is not None:
                live.append(chosen)
                if chosen!=0 and rule.get('fill_idle') and fallback_ok:
                    live.append(0)
        if chosen is not None:
            result[cutoff:stop]=trajectories[chosen,cutoff:stop]
            if chosen!=0 and rule.get('fill_idle') and fallback_ok:
                idle=~result[cutoff:stop].any(axis=1)
                result[cutoff:stop][idle]=trajectories[0,cutoff:stop][idle]
        if pnl is not None and rule.get('portfolio_stop'):
            realized=(result[cutoff:stop]*pnl[cutoff:stop]).sum(axis=1)
            if len(realized):
                curve=equity+np.cumsum(realized)
                peak=max(peak,int(curve.max()))
                equity=int(curve[-1])
    return result,chosen,pending,changes


def meta_options(count=2048, fallback=False):
    rng=random.Random(20261227 if fallback else 20261226)
    seen=set()
    while len(seen)<count:
        short=rng.choice((100,150,200,300,500,750,1000))
        long=rng.choice((1000,2000,3000,5000,10000))
        rule=dict(step=rng.choice((25,50,75,100,150,200)),short=short,long=long,
                  weight=rng.choice((.25,.5,.65,.8,1)),metric=rng.choice(('roi','net','win')),
                  min_orders=rng.choice((5,8,12,16,20,30)),min_roi=rng.choice((-.05,0,.025,.05)),
                  require_long=rng.choice((True,False)),pause_roi=rng.choice((-.15,-.10,-.05,0)),
                  margin=rng.choice((0,.01,.025,.05,.1)),hold=rng.choice((0,1,2,4)),
                  confirm=rng.choice((1,2,3)),trial_blocks=rng.choice((0,1,2)),trial_min=rng.choice((3,5,8,12)))
        if fallback:
            rule.update(fallback=rng.choice(('reference','positive')),fill_idle=rng.choice((True,False)),
                        weight=rng.choice((.1,.25,.5,.65,.8,1)),margin=rng.choice((0,.005,.01,.025,.05,.1)),
                        metric=rng.choice(('roi','net','win')))
        key=tuple(rule.values())
        if key not in seen:
            seen.add(key)
            yield rule


def research(prefix,masks,rows,pnl,hits,fixed,warmup,reference,alternatives,progress=None,count=2048,fallback=False):
    cache=RankCache(prefix)
    old=[]; pools=[]; material=[]
    for n,label in enumerate(('大小','单双')):
        policies=leaves(reference,alternatives,n)
        states,trajectories,sums=build_leaves(prefix,masks,rows,n,policies,pnl,hits,cache,warmup)
        old.append(states[0][0])
        meta_cache=MetaRank(sums)
        pool=[]
        for i,rule in enumerate(meta_options(count,fallback),1):
            mask,*_=meta_replay(trajectories,sums,rows,n,rule,warmup,meta_cache)
            result=compare(pnl,hits,mask,fixed&np.isin(np.arange(6),AXES[n]),len(rows),warmup)
            if result:
                pool.append((rule,[a for a,_ in result]))
            if progress and i%64==0:
                progress(n*count+i,2*count,'policies')
        if not pool:
            raise ValueError('多规则切换未找到足够模拟笔数的候选')
        pools.append(pool);material.append((policies,states,trajectories,sums,meta_cache))
    previous=old[0]|old[1]
    fixed_values=[b for _,b in compare(pnl,hits,fixed,fixed,len(rows),warmup)]
    previous_values=[b for _,b in compare(pnl,hits,previous,previous,len(rows),warmup)]
    best=best_cross_pair(*pools,fixed_values,previous_values)
    rules=list(best[1:])
    results=[];specs=[]
    for n,rule in enumerate(rules):
        policies,states,trajectories,sums,meta_cache=material[n]
        mask,active,pending,log=meta_replay(trajectories,sums,rows,n,rule,warmup,meta_cache)
        results.append((mask,active,pending,log))
        specs.append({'type':'regime','rule':rule,'leaves':policies})
    return specs,results,previous,{'tested':2*count,'cross_pairs':len(pools[0])*len(pools[1]),
                                  'leaf_policies':len(material[0][0])+len(material[1][0])}


def replay_locked(prefix,masks,rows,pnl,hits,axis,policy,warmup,cache,live=None):
    leaves,chosen=[],[]
    states,trajectories,sums=build_leaves(prefix,masks,rows,axis,policy['leaves'],pnl,hits,cache,warmup,
                                        leaves if live is not None else None)
    mask,active,pending,changes=meta_replay(trajectories,sums,rows,axis,policy['rule'],warmup,MetaRank(sums),pnl,chosen)
    if live is not None:
        step=policy['rule']['step']
        boundary=warmup+((len(rows)-warmup)//step+1)*step
        live['models']=[model for i in chosen for model in leaves[i]['models']]
        live['until']=min([boundary]+[leaves[i]['until'] for i in chosen])
    active_model=states[active][1] if active is not None else None
    pending_model=states[pending][1] if pending is not None else (
        states[active][2] if active is not None else None)
    events=[{'cutoff':x['cutoff'],'next_draw':x['cutoff']+1,'axis':x['axis'],
             'active':None,'candidate':None,'reason':(
             '暂停多层规则' if x['active_leaf'] is None else f"切换至影子规则组 {x['active_leaf']+1}")}
            for x in changes]
    return mask,active_model,pending_model,events


def main():
    import argparse
    from pathlib import Path
    from types import SimpleNamespace
    import hashlib,json
    from .config import load
    from .db import DB
    from .dynamic_rotation import DEFAULT,DynamicResearch,choose_fixed,library,prefix_scores
    from .rotation_recent import feature_bank
    from .rotation_search import gates,rolling_edge,simulate
    from .strategy_rotation import metrics,shadow
    from .model import utcnow
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cutoff',type=int)
    parser.add_argument('--fallback',action='store_true')
    parser.add_argument('--count',type=int,default=2048)
    args=parser.parse_args()
    root=Path.cwd();cfg=load(root)
    engine=DynamicResearch(SimpleNamespace(root=root,db=DB(root/cfg['database']),cfg=cfg))
    parent=engine.path.parent
    def load_policy(file):
        r=json.loads(file.read_text(encoding='utf8'))['report']
        return {axis:{**rule,'pool_limit':min(rule.get('pool_limit',r['candidates']),r['candidates'])}
                for axis,rule in r['policies'].items()}
    reference=load_policy(parent/'dynamic-rotation-v3-reference.json')
    alternatives=[load_policy(parent/name) for name in ('dynamic-rotation-v2-reference.json','dynamic-rotation-v3-initial.json',
                 'dynamic-rotation-v4-initial.json','dynamic-rotation.json') if (parent/name).exists()]
    rows=engine.inputs()
    if args.cutoff:rows=[r for r in rows if r['id']<=args.cutoff]
    times,segments,pnl,hits,eligible=shadow(rows,cfg['odds'])
    specs=list(library(DEFAULT));warmup=DEFAULT['warmup']
    digest=hashlib.sha256(json.dumps([rows,specs,cfg['odds']],sort_keys=True).encode()).hexdigest()
    cachefile=parent/'dynamic-rotation-shadow-cache.npz'
    masks=None
    if cachefile.exists():
        with np.load(cachefile,allow_pickle=False) as saved:
            if str(saved['digest'])==digest:
                masks=saved['masks']
    if masks is None:
        describe=feature_bank(rows,times,segments,pnl,eligible,0)
        masks=[];edges={};shape=None
        for i,setting in enumerate(specs,1):
            current=tuple(setting[key] for key in ('period','lookback','fast','middle','slow','rsi_period'))
            if current!=shape:
                p,h,index=describe(setting);shape=current
            window=setting['edge_window']
            if window not in edges:edges[window]=rolling_edge(pnl,eligible,segments,window)
            mask,_=simulate(*gates(p,h,setting,edges[window]),index,eligible,setting,0,len(rows))
            masks.append(mask)
            if i%128==0:print('shadow',i,len(specs),flush=True)
        masks=np.asarray(masks)
        np.savez_compressed(cachefile,digest=digest,masks=masks)
    prefix=prefix_scores(pnl,hits,masks)
    fixed=np.zeros_like(masks[0])
    fixed_keys=[choose_fixed(prefix[:128],warmup,n) for n in range(2)]
    for key,axis in zip(fixed_keys,AXES):
        if key is not None:fixed[warmup:,axis]=masks[key][warmup:,axis]
    def progress(done,total,phase):
        if done%256==0:print(phase,done,total,flush=True)
    policies,result,previous,search=research(prefix,masks,rows,pnl,hits,fixed,warmup,reference,alternatives,progress,args.count,args.fallback)
    dynamic=result[0][0]|result[1][0]
    def evaluate(start,end):
        return {'first':rows[start]['id'],'last':rows[end-1]['id'],'draws':end-start,
                **{name:metrics(pnl,hits,mask,start,end) for name,mask in
                   (('dynamic',dynamic),('previous_dynamic',previous),('fixed',fixed))}}
    windows={str(n):evaluate(max(warmup,len(rows)-n),len(rows)) for n in (1000,5000,10000)}
    passed=all(w['dynamic']['net']>w['previous_dynamic']['net'] and
               w['dynamic']['win_rate']>w['previous_dynamic']['win_rate'] for w in windows.values())
    report={'version':'dynamic-regime-research-v1','created':utcnow(),'source_draws':len(rows),'cutoff':rows[-1]['id'],
            'candidates':len(specs),'policy_search':search,'policies':dict(zip(('大小','单双'),policies)),
            'reference_policies':reference,'overall':evaluate(warmup,len(rows)),'windows':windows,
            'improved_previous':passed,'validation_status':'research_only',
            'note':'多层规则切换仍以过去已结算的影子结果作为输入；选择规则本身经过近期样本搜索。'}
    out=parent/('dynamic-rotation-regime-fallback.json' if args.fallback else 'dynamic-rotation-regime-research.json')
    out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({k:report[k] for k in ('source_draws','cutoff','policy_search','improved_previous','windows')},ensure_ascii=False))


if __name__=='__main__':
    main()
