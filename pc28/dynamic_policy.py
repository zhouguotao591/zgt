"""Causal meta-policy search for dynamic shadow parameter selection."""
from collections import OrderedDict
from itertools import product
import random
import numpy as np

from .strategy_rotation import AXES, metrics

WINDOWS=(100,500,1000,5000,10000)
WEIGHTS={
    'recent':(.35,.30,.20,.10,.05),
    'balanced':(.10,.20,.35,.25,.10),
    'stable':(.05,.10,.20,.35,.30),
    'medium':(.05,.35,.40,.15,.05),
    'long':(.05,.10,.15,.30,.40),
    'fast':(.55,.25,.10,.07,.03),
    'recent_500':(.15,.55,.20,.07,.03),
    'persistent':(.05,.15,.40,.30,.10),
    'adaptive':(.25,.25,.25,.15,.10),
    'consistency':(.10,.20,.30,.25,.15),
    'hit_weighted':(.15,.20,.35,.20,.10),
    'acceleration':(.35,.30,.20,.10,.05),
    'conservative':(.05,.15,.30,.30,.20),
}


class RankCache:
    def __init__(self,prefix):
        self.prefix=prefix
        self.cache=OrderedDict()
        self.stats={}

    def rank(self,cutoff,axis,mode,quality):
        key=cutoff,axis,mode,quality
        if key not in self.cache:
            key_stats=cutoff,axis
            if key_stats not in self.stats:
                counts=[];rates=[];edges=[]
                for window in WINDOWS:
                    n,w,net=(self.prefix[:,cutoff,axis]-self.prefix[:,max(0,cutoff-window),axis]).T
                    counts.append(n)
                    rates.append(np.divide(w,n,out=np.zeros(len(n)),where=n>0))
                    edges.append(np.divide(net,n*10000,out=np.full(len(n),-1.),where=n>0))
                self.stats[key_stats]=(np.asarray(counts),np.asarray(rates),np.asarray(edges))
            n,w,roi=self.stats[key_stats]
            weights=np.asarray(WEIGHTS[mode])[:,None]
            score=np.sum(weights*(roi-.35/np.sqrt(np.maximum(n,1))),axis=0)
            if mode=='adaptive':
                score+=.15*np.clip(roi[1]-roi[3],-.4,.4)
            elif mode=='consistency':
                score+=.35*np.min(roi[1:4],axis=0)
            elif mode=='hit_weighted':
                score+=.5*np.sum(weights*(w-.5),axis=0)
            elif mode=='acceleration':
                score+=.35*np.clip(roi[0]-roi[2],-.4,.4)
            elif mode=='conservative':
                score-=np.sum(weights*.65/np.sqrt(np.maximum(n,1)),axis=0)
            valid=(n[1]>=8)&(n[2]>=20)&(n[3]>=40)
            if quality=='strict':
                valid &= (roi[1]>0)&(roi[2]>0)&(w[2]>.5)
            elif quality=='balanced':
                valid &= (roi[2]>0)&(w[2]>.5)
            elif quality=='persistent':
                valid &= (roi[1]>0)&(roi[2]>0)&(roi[3]>0)
            elif quality=='short':
                valid &= (roi[0]>0)&(roi[1]>0)&(w[1]>.5)
            elif quality=='long_confirmed':
                valid &= (roi[2]>0)&(roi[3]>0)&(w[3]>.5)
            elif quality=='high_hit':
                valid &= (roi[1]>0)&(roi[2]>0)&(w[1]>=.53)&(w[2]>=.52)
            else:
                valid &= (roi[1]>0)|(roi[2]>0)
            order=np.argsort(-score,kind='stable')
            self.cache[key]=(order[valid[order]],score)
            if len(self.cache)>60000:
                self.cache.popitem(last=False)
        else:
            self.cache.move_to_end(key)
        return self.cache[key]


def replay_axis(prefix,masks,rows,axis,policy,warmup,cache):
    """Only a completed, positive challenger trial can replace a running policy."""
    size=len(rows)
    step=policy['step']
    selected=np.zeros((size,6),dtype=bool)
    active=pending=None
    trial_start=None
    selected_at=warmup
    paused_until=warmup
    log=[]
    for cutoff in range(warmup,size+1,step):
        stop=min(size,cutoff+step)
        old=active
        reason='持续影子验证'
        ranked,score=cache.rank(cutoff,axis,policy['ranking'],policy['quality'])
        if policy.get('pool_limit'):
            ranked=ranked[ranked<policy['pool_limit']]
        if pending is not None and cutoff-trial_start>=policy['trial_blocks']*step:
            n,w,net=prefix[pending,cutoff,axis]-prefix[pending,trial_start,axis]
            inc=(prefix[active,cutoff,axis]-prefix[active,trial_start,axis]) if active is not None else (0,0,0)
            incumbent_edge=inc[2]/(inc[0]*10000) if inc[0] else 0
            edge=net/(n*10000) if n else -1
            promotion=policy.get('promotion','roi')
            better=(edge>incumbent_edge+policy['trial_margin'] if promotion=='roi'
                    else net>inc[2] if promotion=='net'
                    else edge>incumbent_edge+policy['trial_margin'] and net>=inc[2])
            if n<policy['trial_min'] and cutoff-trial_start<(policy['trial_blocks']+policy.get('trial_patience',0))*step:
                reason='候选样本不足，延长影子验证'
            elif (cutoff>=paused_until and n>=policy['trial_min'] and net>=max(1,policy.get('trial_net',0)*100) and w/n>=policy['trial_win']
                and (not policy.get('recheck') or pending in ranked)
                and (active is None or (better and score[pending]>=score[active]+policy['rank_margin']))):
                active=pending;selected_at=cutoff
                reason='候选通过后续影子收益与命中率验证'
                pending=trial_start=None
            else:
                reason='候选未通过后续影子验证'
                pending=trial_start=None
        if active is not None and policy['pause_window']:
            start=max(0,cutoff-policy['pause_window'])
            if policy.get('pause_source')=='held':
                start=max(start,selected_at)
            recent=prefix[active,cutoff,axis]-prefix[active,start,axis]
            if recent[0]>=policy['trial_min'] and recent[2] < policy['pause_roi']*recent[0]*10000:
                active=None
                paused_until=cutoff+policy.get('cooldown',0)*step
                reason='当前策略近期模拟收益触及暂停条件'
        if active is not None:
            held=prefix[active,cutoff,axis]-prefix[active,selected_at,axis]
            limit=policy.get('loss_limit',0)
            take=policy.get('take_profit',0)
            max_hold=policy.get('max_active_blocks',0)
            stop_loss=limit and held[2]<=-100*limit
            stop_profit=take and held[2]>=100*take
            expired=max_hold and cutoff-selected_at>=max_hold*step
            if stop_loss or stop_profit or expired:
                active=None
                paused_until=cutoff+policy.get('cooldown',0)*step
                reason='本轮达到止损' if stop_loss else '本轮达到止盈' if stop_profit else '本轮达到最长保持期限'
        if pending==active:
            pending=trial_start=None
        if pending is None and cutoff>=paused_until and (active is None or cutoff-selected_at>=policy['hold_blocks']*step):
            challenger=next((int(k) for k in ranked if k!=active and
                             (active is None or score[k]>=score[active]+policy['rank_margin'])),None)
            if challenger is not None:
                pending=challenger;trial_start=cutoff
        if old!=active or pending is not None:
            log.append({'cutoff':rows[cutoff-1]['id'],'next_draw':rows[cutoff-1]['id']+1,
                        'axis':('大小','单双')[axis],'active':active,'candidate':pending,'reason':reason})
        if active is not None:
            columns=AXES[axis]
            selected[cutoff:stop,columns]=masks[active][cutoff:stop,columns]
    return selected,active,pending,log


def policy_options(count=512,expanded=False,advanced=False):
    rng=random.Random(20261224 if advanced else 20261221)
    seen=set()
    while len(seen)<count:
        policy={'step':rng.choice((50,100,150,200)),
                'ranking':rng.choice(('recent','balanced','stable','medium','long')),
                'quality':rng.choice(('strict','balanced','relaxed')),
                'trial_blocks':rng.choice((1,2,3)),
                'trial_min':rng.choice((5,8,12,20)),
                'trial_win':rng.choice((.50,.53,.55)),
                'trial_margin':rng.choice((0,.02,.05)),
                'rank_margin':rng.choice((0,.01,.025,.05)),
                'hold_blocks':rng.choice((0,1,2,4)),
                'pause_window':rng.choice((0,100,250,500,1000)),
                'pause_roi':rng.choice((-.10,-.05,0))}
        if expanded:
            policy.update(step=rng.choice((25,50,75,100,150,200,250)),
                          ranking=rng.choice(('recent','balanced','stable','medium','long','fast','recent_500','persistent','adaptive')),
                          quality=rng.choice(('strict','balanced','relaxed','persistent','short')),
                          trial_blocks=rng.choice((1,2,3,4)),trial_min=rng.choice((5,8,12,16,20,30)),
                          trial_win=rng.choice((.50,.52,.53,.55,.58)),
                          promotion=rng.choice(('roi','net','both')),recheck=rng.choice((True,False)),
                          pause_source=rng.choice(('shadow','held')),cooldown=rng.choice((0,1,2,3)),
                          pause_window=rng.choice((0,50,100,250,500,1000,2000)),
                          pause_roi=rng.choice((-.15,-.10,-.05,0,.02)))
        if advanced:
            policy.update(step=rng.choice((20,25,40,50,75,100,125,150,200,250,300)),
                          ranking=rng.choice(tuple(WEIGHTS)),
                          quality=rng.choice(('strict','balanced','relaxed','persistent','short','long_confirmed','high_hit')),
                          trial_patience=rng.choice((0,1,2,4)),trial_net=rng.choice((0,100,200,300)),
                          loss_limit=rng.choice((0,300,500,800,1200)),take_profit=rng.choice((0,300,500,800,1200)),
                          max_active_blocks=rng.choice((0,2,4,6,10,16)))
        key=tuple(policy.values())
        if key not in seen:
            seen.add(key)
            yield policy


def compare(pnl,hits,mask,fixed,end,warmup,axis=None):
    results=[]
    for n in (1000,5000,10000):
        start=max(warmup,end-n)
        if start>=end:
            return None
        m=metrics(pnl,hits,mask,start,end)
        b=metrics(pnl,hits,fixed,start,end)
        if m['orders']<min(50,max(10,n//50)) or b['win_rate'] is None:
            return None
        results.append((m,b))
    return results


def score_results(results):
    if results is None:
        return None
    net=[a['net']-b['net'] for a,b in results]
    hit=[a['win_rate']-b['win_rate'] for a,b in results]
    passed=[a['net']>max(0,b['net']) and a['win_rate']>max(.5,b['win_rate']) for a,b in results]
    return (sum(passed),min(hit),min(net),sum(net),sum(hit))


def merge_results(left,right):
    merged=[]
    for a,b in zip(left,right):
        n=a['orders']+b['orders'];w=a['wins']+b['wins'];net=a['net']+b['net']
        merged.append({'orders':n,'wins':w,'net':net,'win_rate':w/n if n else None,
                       'roi':net/(n*100) if n else None})
    return merged


def best_cross_pair(left,right,fixed,previous):
    """Evaluate all eligible axis pairs in bounded vectorized batches."""
    def array(items):
        return np.asarray([[(r['orders'],r['wins'],r['net']) for r in item[1]] for item in items],dtype=float)
    a,b=array(left),array(right)
    fixed_net=np.asarray([r['net'] for r in fixed])
    fixed_rate=np.asarray([r['win_rate'] for r in fixed])
    prev_net=np.asarray([r['net'] for r in previous])
    prev_rate=np.asarray([r['win_rate'] for r in previous])
    best=None
    for start in range(0,len(a),32):
        combined=a[start:start+32,None,:,:]+b[None,:,:,:]
        orders,wins,net=np.moveaxis(combined,3,0)
        rate=np.divide(wins,orders,out=np.zeros_like(wins),where=orders>0)
        fixed_hits=((net>np.maximum(fixed_net,0))&(rate>np.maximum(fixed_rate,.5))).sum(axis=2)
        previous_hits=((net>np.maximum(prev_net,0))&(rate>np.maximum(prev_rate,.5))).sum(axis=2)
        prior_delta=rate-prev_rate
        prior_profit=net-prev_net
        fixed_delta=rate-fixed_rate
        fixed_profit=net-fixed_net
        score_keys=(fixed_hits,previous_hits,prior_delta.min(axis=2),prior_profit.min(axis=2),
                    fixed_delta.min(axis=2),fixed_profit.min(axis=2),fixed_profit.sum(axis=2))
        flat=[key.ravel() for key in score_keys]
        k=int(np.lexsort(tuple(reversed(flat)))[-1])
        i,j=np.unravel_index(k,orders.shape[:2])
        rank=tuple(key[k] for key in flat)
        if best is None or rank>best[0]:
            best=(rank,left[start+i][0],right[j][0])
    return best


def replay_policy(prefix,masks,rows,pnl,hits,axis,policy,warmup,cache,live=None):
    if policy.get('type')=='regime':
        from .dynamic_regime import replay_locked
        return replay_locked(prefix,masks,rows,pnl,hits,axis,policy,warmup,cache,live)
    result=replay_axis(prefix,masks,rows,axis,policy,warmup,cache)
    if live is not None:
        live['models']=[result[1]] if result[1] is not None else []
        live['until']=warmup+((len(rows)-warmup)//policy['step']+1)*policy['step']
    return result


def optimize(prefix,masks,rows,pnl,hits,fixed,warmup,policies=512,locked=None,reference_policies=None,progress=None):
    cache=RankCache(prefix)
    size=len(rows)
    if locked:
        choices=[locked[label] for label in ('大小','单双')]
        axes=[replay_policy(prefix,masks,rows,pnl,hits,n,p,warmup,cache) for n,p in enumerate(choices)]
        return choices,axes,{'tested':0,'mode':'locked_forward'}
    earlier=max(warmup+1000,size-10000)
    tops=[[],[]]
    diverse=[[],[]]
    pair_candidates=[{},{}]
    robust=[None,None]
    prior_axes=[replay_policy(prefix,masks,rows,pnl,hits,n,reference_policies[label],warmup,cache)[0]
                for n,label in enumerate(('大小','单双'))] if reference_policies else None
    previous=(prior_axes[0]|prior_axes[1]) if prior_axes else fixed
    def rank_pair(base,prior):
        if base is None or prior is None:
            return None
        return (base[0],prior[0],prior[1],prior[2],base[1],base[2],base[3])
    def improved(mask,benchmark,reference,end):
        return rank_pair(score_results(compare(pnl,hits,mask,benchmark,end,warmup)),
                         score_results(compare(pnl,hits,mask,reference,end,warmup)))
    def retain(n,policy,mask,benchmark,reference):
        recent=compare(pnl,hits,mask,benchmark,size,warmup)
        old=compare(pnl,hits,mask,reference,size,warmup)
        rank=rank_pair(score_results(recent),score_results(old))
        if rank is None:
            return
        values=[a for a,_ in recent]
        pair_candidates[n][tuple(sorted(policy.items()))]=(policy.copy(),values)
        item=(rank,policy,mask,values)
        top=tops[n]
        if len(top)<80 or rank>top[-1][0]:
            top.append(item)
            top.sort(key=lambda value:value[0],reverse=True)
            del top[80:]
        # Complementary candidates can produce better combined returns even if
        # their standalone hit-rate ranking is lower.
        alt=(rank[0],rank[1],rank[3],rank[2],rank[6])
        group=diverse[n]
        if len(group)<48 or alt>group[-1][0]:
            group.append((alt,item))
            group.sort(key=lambda value:value[0],reverse=True)
            del group[48:]
    seeds=list(policy_options(min(768,policies)))
    seeds.extend(policy_options(min(1280,max(0,policies-len(seeds))),expanded=True))
    seeds.extend(policy_options(max(0,policies-len(seeds)),expanded=True,advanced=True))
    if reference_policies:
        seeds.extend(rule for rule in reference_policies.values() if rule.get('type')!='regime')
    for policy_index,policy in enumerate(seeds,1):
        for n in range(2):
            mask,*_=replay_axis(prefix,masks,rows,n,policy,warmup,cache)
            membership=np.isin(np.arange(6),AXES[n])
            reference=fixed&membership
            retain(n,policy,mask,reference,prior_axes[n] if prior_axes else reference)
            if earlier>=warmup+10000:
                rank=score_results(compare(pnl,hits,mask,reference,earlier,warmup))
                if rank and (robust[n] is None or rank>robust[n][0]):
                    robust[n]=(rank,policy)
        if progress and (policy_index%32==0 or policy_index==len(seeds)):
            progress(policy_index,len(seeds),'policies')
    # Refine around the strongest previously observed policies without using
    # future outcomes within their replay.
    rng=random.Random(20261223)
    choices={'step':(20,25,40,50,75,100,125,150,175,200,250,300),
             'ranking':tuple(WEIGHTS),'quality':('strict','balanced','relaxed','persistent','short','long_confirmed','high_hit'),
             'trial_blocks':(1,2,3,4),'trial_min':(5,8,12,16,20,25,30,35),
             'trial_win':(.50,.51,.52,.53,.54,.55,.56,.58),'trial_margin':(0,.01,.02,.03,.05),
             'rank_margin':(0,.005,.01,.02,.025,.04,.05),'hold_blocks':(0,1,2,3,4,6),
             'pause_window':(0,50,75,100,150,250,500,750,1000,2000),'pause_roi':(-.15,-.10,-.05,0,.02),
             'promotion':('roi','net','both'),'recheck':(True,False),
             'pause_source':('shadow','held'),'cooldown':(0,1,2,3),
             'trial_patience':(0,1,2,4),'trial_net':(0,100,200,300),
             'loss_limit':(0,300,500,800,1200),'take_profit':(0,300,500,800,1200),
             'max_active_blocks':(0,2,4,6,10,16)}
    refined=0
    refinement_total=sum((min(8,len(top))+int(bool(reference_policies and
                         reference_policies[('大小','单双')[n]].get('type')!='regime')))*150 for n,top in enumerate(tops))
    attempted=0
    visited=set()
    for n in range(2):
        reference=fixed&np.isin(np.arange(6),AXES[n])
        initial=[item[1] for item in tops[n][:8]]
        if reference_policies and reference_policies[('大小','单双')[n]].get('type')!='regime':
            initial.append(reference_policies[('大小','单双')[n]])
        for seed in initial:
            for _ in range(150):
                attempted+=1
                if progress and (attempted%50==0 or attempted==refinement_total):
                    progress(attempted,refinement_total,'refinements')
                policy=seed.copy()
                for key in rng.sample(list(choices),rng.choice((1,2,3))):
                    policy[key]=rng.choice(choices[key])
                if rng.random()<.3:
                    policy.pop('pool_limit',None)
                key=n,tuple(sorted(policy.items()))
                if key in visited:
                    continue
                visited.add(key)
                mask,*_=replay_axis(prefix,masks,rows,n,policy,warmup,cache)
                retain(n,policy,mask,reference,prior_axes[n] if prior_axes else reference)
                refined+=1
    if any(not top for top in tops):
        raise RuntimeError('动态选参搜索未找到足够有效订单的候选')
    pool=[list(group.values()) for group in pair_candidates]
    fixed_values=[b for _,b in compare(pnl,hits,fixed,fixed,size,warmup)]
    previous_values=[b for _,b in compare(pnl,hits,previous,previous,size,warmup)]
    best=best_cross_pair(*pool,fixed_values,previous_values)
    choices=list(best[1:])
    axes=[replay_axis(prefix,masks,rows,n,p,warmup,cache) for n,p in enumerate(choices)]
    earlier_result=None
    if all(robust):
        baseline_policies=[item[1] for item in robust]
        retrospective=[replay_axis(prefix,masks,rows,n,p,warmup,cache)[0] for n,p in enumerate(baseline_policies)]
        combined=retrospective[0]|retrospective[1]
        earlier_result={'policies':dict(zip(('大小','单双'),baseline_policies)),
                        'recent_crosscheck':compare(pnl,hits,combined,fixed,size,warmup)}
    return choices,axes,{'tested':len(seeds)+refined,'global_tested':len(seeds),'local_refinements':refined,
                         'cross_pairs':len(pool[0])*len(pool[1]),
                         'mode':'recent_tuned','fit_cutoff':rows[-1]['id'],
                         'earlier_selected_reference':earlier_result}
