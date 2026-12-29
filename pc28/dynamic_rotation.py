"""Walk-forward strategy research. Candidate policies run on independent shadow ledgers."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random
import threading

import numpy as np

from .model import utcnow
from .rotation_recent import feature_bank, options
from .rotation_search import gates, rolling_edge, simulate
from .strategy_rotation import AXES, NAMES, metrics, read_rows, shadow

VERSION='dynamic-rotation-v6'
DEFAULT={'step':100,'warmup':5000,'structures':240,'per_structure':8,'trial_min':8,'policies':6144}
WINDOWS=(100,500,1000,5000,10000)
PROFILE_NAME='dynamic_rotation_profile.json'


def library(settings):
    """Fixed seeded pool, declared before observing any research data."""
    rng=random.Random(20261220)
    shapes=[(p,w,f,m,s,r) for p in (5,10,15,20,30,50) for w in (8,15,30)
            for f,m,s in ((3,7,15),(5,10,20),(8,15,35),(10,20,50)) for r in (7,14,21)]
    # Preserve the original 128 candidates and therefore the fixed comparator.
    original=rng.sample(shapes,min(16,settings['structures']))
    for p,w,f,m,s,r in original:
        base=dict(period=p,lookback=w,fast=f,middle=m,slow=s,rsi_period=r)
        for extra in options(rng,settings['per_structure']):
            yield {**base,**extra}
    rng=random.Random(20261221)
    expanded=[shape for shape in shapes if shape not in original]
    second=rng.sample(expanded,min(32,max(0,settings['structures']-len(original))))
    for p,w,f,m,s,r in second:
        base=dict(period=p,lookback=w,fast=f,middle=m,slow=s,rsi_period=r)
        for extra in options(rng,settings['per_structure']):
            yield {**base,**extra}
    rng=random.Random(20261222)
    remaining=[shape for shape in expanded if shape not in second]
    third=rng.sample(remaining,min(48,max(0,settings['structures']-len(original)-len(second))))
    for p,w,f,m,s,r in third:
        base=dict(period=p,lookback=w,fast=f,middle=m,slow=s,rsi_period=r)
        for extra in options(rng,settings['per_structure']):
            yield {**base,**extra}
    rng=random.Random(20261224)
    extra_shapes=[(p,w,f,m,s,r) for p in (3,8,12,25,40,60,100) for w in (5,12,20,45)
                  for f,m,s in ((2,5,10),(4,8,16),(6,12,24),(12,26,55),(15,30,60))
                  for r in (5,10,18,28)]
    fourth=rng.sample(extra_shapes,min(48,max(0,settings['structures']-len(original)-len(second)-len(third))))
    for p,w,f,m,s,r in fourth:
        base=dict(period=p,lookback=w,fast=f,middle=m,slow=s,rsi_period=r)
        for extra in options(rng,settings['per_structure']):
            yield {**base,**extra}
    rng=random.Random(20261228)
    long_shapes=[(p,w,f,m,s,r) for p in (4,6,18,24,35,75,125)
                 for w in (7,14,25,40,60) for f,m,s in ((3,6,12),(6,15,30),(8,21,42),(13,26,65),(15,35,80))
                 for r in (6,12,20,35)]
    fifth=rng.sample(long_shapes,min(48,max(0,settings['structures']-len(original)-len(second)-len(third)-len(fourth))))
    for p,w,f,m,s,r in fifth:
        base=dict(period=p,lookback=w,fast=f,middle=m,slow=s,rsi_period=r)
        for extra in options(rng,settings['per_structure']):
            yield {**base,**extra}
    rng=random.Random(20261230)
    newest=[(p,w,f,m,s,r) for p in (2,7,14,28,45,80,150) for w in (4,9,18,36,54)
            for f,m,s in ((2,4,9),(4,11,22),(7,14,28),(9,24,48),(16,32,72))
            for r in (4,9,16,24,40)]
    for p,w,f,m,s,r in rng.sample(newest,max(0,settings['structures']-len(original)-len(second)-len(third)-len(fourth)-len(fifth))):
        base=dict(period=p,lookback=w,fast=f,middle=m,slow=s,rsi_period=r)
        for extra in options(rng,settings['per_structure']):
            yield {**base,**extra}


def prefix_scores(pnl,hits,masks):
    """Candidate ledger totals at each cutoff, exclusive of the target draw."""
    shape=(len(masks),len(pnl)+1,2,3)
    # At most 50,000 fixed-100U draws per candidate; signed 32-bit cents suffice.
    prefix=np.zeros(shape,dtype=np.int32)
    for k,mask in enumerate(masks):
        for axis_no,axis in enumerate(AXES):
            active=mask[:,axis]
            prefix[k,1:,axis_no,0]=np.cumsum(active.sum(axis=1))
            prefix[k,1:,axis_no,1]=np.cumsum((hits[:,axis]&active).sum(axis=1))
            prefix[k,1:,axis_no,2]=np.cumsum((pnl[:,axis]*active).sum(axis=1))
    return prefix


def rankings(prefix,cutoff,axis):
    score=np.zeros(len(prefix))
    qualified=np.ones(len(prefix),dtype=bool)
    weights=(.10,.20,.35,.25,.10)
    for window,weight in zip(WINDOWS,weights):
        span=min(cutoff,window)
        n,w,net=(prefix[:,cutoff,axis]-prefix[:,cutoff-span,axis]).T
        roi=np.divide(net,n*10000,out=np.full(len(n),-1.),where=n>0)
        win=np.divide(w,n,out=np.zeros(len(n),dtype=float),where=n>0)
        # Discount noisy high returns in sparse candidate ledgers.
        score+=weight*(roi-.5/np.sqrt(np.maximum(n,1)))
        if window in (500,1000,5000):
            qualified &= n>=max(10,int(span*.025))
        if window==1000:
            qualified &= (net>0)&(win>.5)
    order=np.argsort(-score,kind='stable')
    return [int(k) for k in order if qualified[k]],score


def choose_fixed(prefix,cutoff,axis):
    ranked,score=rankings(prefix,cutoff,axis)
    if ranked:
        return ranked[0]
    n=prefix[:,cutoff,axis,0]
    eligible=np.flatnonzero(n>=30)
    return int(max(eligible,key=lambda i:(score[i],-i))) if len(eligible) else None


def bound_policy(policy,pool_size):
    """Replay an older policy using exactly its earlier candidate universe."""
    if policy.get('type')=='regime':
        return {**policy,'leaves':[bound_policy(leaf,pool_size) for leaf in policy['leaves']]}
    return {**policy,'pool_limit':min(policy.get('pool_limit',pool_size),pool_size)}


def profile_digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
                                     separators=(',',':')).encode('utf8')).hexdigest()


def load_release_profile(root):
    path=Path(root)/'pc28'/PROFILE_NAME
    if not path.is_file():
        return None
    profile=json.loads(path.read_text(encoding='utf8'))
    payload={key:value for key,value in profile.items() if key!='profile_id'}
    if profile.get('profile_id')!=profile_digest(payload):
        raise ValueError('发布的动态策略规则校验失败')
    if profile.get('schema')!=1 or not str(profile.get('version','')).startswith('dynamic-rotation-v'):
        raise ValueError('发布的动态策略规则版本不匹配')
    settings=profile['settings']
    specs=list(library(settings))
    if len(specs)!=profile['candidates'] or profile_digest(specs)!=profile['library_sha256']:
        raise ValueError('发布的候选参数池与程序不一致')
    if set(profile['policies'])!={'大小','单双'}:
        raise ValueError('发布的动态策略维度不完整')
    return profile


def adaptive(prefix,masks,rows,settings):
    """A challenger is observed in the next block before it can replace an incumbent."""
    size=len(rows)
    warmup=settings['warmup'];step=settings['step'];minimum=settings['trial_min']
    selected=np.zeros_like(masks[0]);fixed=np.zeros_like(selected)
    fixed_keys=[choose_fixed(prefix,warmup,n) for n in range(2)]
    active=[None,None];pending=[None,None];trial_start=[None,None];log=[]
    for cutoff in range(warmup,size+1,step):
        stop=min(size,cutoff+step)
        for n,axis in enumerate(AXES):
            old=active[n]
            candidate=pending[n]
            reason='继续验证'
            if candidate is not None and trial_start[n] is not None:
                count,wins,net=prefix[candidate,cutoff,n]-prefix[candidate,trial_start[n],n]
                incumbent_net=0 if old is None else prefix[old,cutoff,n,2]-prefix[old,trial_start[n],n,2]
                if count>=minimum and net>0 and wins/count>.5 and net>incumbent_net:
                    active[n]=candidate
                    reason='候选经过后续影子区间验证，采用新参数'
                else:
                    reason='候选影子区间未通过'
                pending[n]=trial_start[n]=None
            ranked,_=rankings(prefix,cutoff,n)
            current=active[n]
            if current is not None:
                recent=prefix[current,cutoff,n]-prefix[current,max(0,cutoff-500),n]
                if recent[0]>=minimum and recent[2]<0:
                    active[n]=current=None
                    reason='当前参数最近500期模拟收益为负，暂停'
            challenger=next((k for k in ranked if k!=current),None)
            if challenger is not None:
                pending[n]=challenger;trial_start[n]=cutoff
            if active[n]!=old or pending[n] is not None:
                log.append({'cutoff':rows[cutoff-1]['id'],'next_draw':rows[cutoff-1]['id']+1,
                            'axis':('大小','单双')[n],'active':active[n],'candidate':pending[n],'reason':reason})
            if current is None:
                current=active[n]
            if current is not None:
                selected[cutoff:stop,axis]=masks[current][cutoff:stop,axis]
            if fixed_keys[n] is not None:
                fixed[cutoff:stop,axis]=masks[fixed_keys[n]][cutoff:stop,axis]
    # Current state represents the latest completed adjustment boundary. A
    # partial final block cannot be used to approve the pending challenger.
    return selected,fixed,active,pending,fixed_keys,log


def candidate_inputs(rows, times, segments, pnl, eligible, specs):
    describe = feature_bank(rows, times, segments, pnl, eligible, 0)
    edges = {}
    previous_shape = None
    for spec in specs:
        shape = tuple(spec[key] for key in ('period','lookback','fast','middle','slow','rsi_period'))
        if shape != previous_shape:
            p, h, index = describe(spec)
            previous_shape = shape
        window = spec['edge_window']
        if window not in edges:
            edges[window] = rolling_edge(pnl, eligible, segments, window)
        yield spec, p, h, index, edges[window]


def build_masks(rows, times, segments, pnl, eligible, specs, progress=None):
    masks = np.empty((len(specs), len(rows), 6), dtype=bool)
    for j, (spec, p, h, index, edge) in enumerate(candidate_inputs(rows, times, segments, pnl, eligible, specs)):
        masks[j], _ = simulate(*gates(p, h, spec, edge), index, eligible, spec, 0, len(rows))
        if progress:
            progress(j+1, len(specs))
    return masks


def run(rows,odds,settings=None,progress=None,locked=None,fit_cutoff=None,reference_policies=None,precomputed=None,
        portfolio_rule=None,reference_portfolio_rule=None):
    settings={**DEFAULT,**(settings or {})}
    if len(rows)<settings['warmup']+1000:
        raise ValueError('有效开奖记录不足，需要预热期加至少1000期验证数据')
    times,segments,pnl,hits,eligible=shadow(rows,odds)
    specs=list(library(settings))
    if precomputed is not None:
        if precomputed.shape!=(len(specs),len(rows),6):
            raise ValueError('候选模拟轨迹缓存与本次数据范围不匹配')
        masks=precomputed
    else:
        masks=build_masks(rows,times,segments,pnl,eligible,specs,progress)
    prefix=prefix_scores(pnl,hits,masks)
    warmup=settings['warmup']
    fixed=np.zeros_like(masks[0])
    fixed_keys=[choose_fixed(prefix[:min(128,len(prefix))],warmup,n) for n in range(2)]
    for n,axis in enumerate(AXES):
        if fixed_keys[n] is not None:
            fixed[warmup:,axis]=masks[fixed_keys[n]][warmup:,axis]
    from .dynamic_policy import optimize,replay_policy,RankCache
    choices,axes,search=optimize(prefix,masks,rows,pnl,hits,fixed,warmup,settings['policies'],locked,reference_policies,progress)
    dynamic=axes[0][0]|axes[1][0]
    from .portfolio_guard import apply as apply_portfolio_guard
    dynamic,portfolio_events=apply_portfolio_guard(dynamic,pnl,portfolio_rule,warmup)
    active=[value[1] for value in axes];pending=[value[2] for value in axes]
    logs=sorted(axes[0][3]+axes[1][3],key=lambda item:(item['cutoff'],item['axis']))
    previous=None
    if reference_policies:
        cache=RankCache(prefix)
        old=[replay_policy(prefix,masks,rows,pnl,hits,n,reference_policies[label],warmup,cache)[0]
             for n,label in enumerate(('大小','单双'))]
        previous=old[0]|old[1]
        previous,_=apply_portfolio_guard(previous,pnl,reference_portfolio_rule,warmup)
    fit_cutoff=fit_cutoff if locked else search['fit_cutoff']
    search['fit_cutoff']=fit_cutoff
    def evaluate(first,last):
        result={'first':rows[first]['id'],'last':rows[last-1]['id'],'draws':last-first}
        for name,mask in (('dynamic',dynamic),('fixed',fixed)):
            result[name]=metrics(pnl,hits,mask,first,last)
            result[name+'_axes']={label:metrics(pnl,hits,mask&np.isin(np.arange(6),axis),first,last)
                                  for label,axis in zip(('大小','单双'),AXES)}
        if previous is not None:
            result['previous_dynamic']=metrics(pnl,hits,previous,first,last)
        result['six_baselines']={name:metrics(pnl,hits,eligible&(np.arange(6)==j),first,last)
                                 for j,name in enumerate(NAMES)}
        return result
    def equity_series():
        a=np.cumsum((pnl*dynamic)[warmup:].sum(axis=1))/100
        b=np.cumsum((pnl*fixed)[warmup:].sum(axis=1))/100
        points=np.unique(np.r_[0,np.linspace(0,len(a)-1,min(500,len(a)),dtype=int)])
        return [{'draw':rows[warmup+i]['id'],'dynamic':float(a[i]),'fixed':float(b[i])} for i in points.tolist()]
    def model(key):
        return {'id':key,'params':specs[key]} if key is not None else None
    overall=evaluate(warmup,len(rows))
    windows={str(n):evaluate(max(warmup,len(rows)-n),len(rows)) for n in (1000,5000,10000)}
    passed=all(
        w['draws']==int(n) and w['dynamic']['net']>0 and w['dynamic']['win_rate'] is not None
        and w['dynamic']['net']>w['fixed']['net']
        and w['fixed']['win_rate'] is not None and w['dynamic']['win_rate']>max(.5,w['fixed']['win_rate'])
        and w['dynamic']['roi'] is not None and w['fixed']['roi'] is not None
        and w['dynamic']['roi']>w['fixed']['roi'] for n,w in windows.items())
    forward_start=next((i for i,r in enumerate(rows) if r['id']>fit_cutoff),len(rows))
    forward=evaluate(forward_start,len(rows)) if forward_start<len(rows) else None
    forward_pass=bool(forward and forward['draws']>=10000 and forward['dynamic']['net']>0 and
                      all(w['first']>fit_cutoff for w in windows.values()) and passed)
    improved=bool(previous is not None and all(
        w['dynamic']['net']>w['previous_dynamic']['net'] and w['dynamic']['win_rate'] is not None
        and w['previous_dynamic']['win_rate'] is not None and w['dynamic']['win_rate']>w['previous_dynamic']['win_rate']
        for w in windows.values()))
    return {'version':VERSION,'created':utcnow(),'source_draws':len(rows),'cutoff':rows[-1]['id'],
            'data_sha256':hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest(),
            'settings':settings,'candidates':len(specs),'stake':100,
            'policy_search':search,'policies':dict(zip(('大小','单双'),choices)),
            'reference_policies':reference_policies,'recent_target_met':passed,'improved_previous':improved,'forward':forward,
            'portfolio_rule':portfolio_rule,'reference_portfolio_rule':reference_portfolio_rule,
            'portfolio_events':[{'cutoff':rows[event['offset']-1]['id'],'action':event['action'],'reason':event['reason']}
                                for event in portfolio_events],
            'overall':overall,'windows':windows,'equity':equity_series(),
            'current':{label:{'active':model(active[n]),'candidate':model(pending[n]),'fixed':model(fixed_keys[n])}
                       for n,label in enumerate(('大小','单双'))},
            'adjustments':logs,'parameter_library':specs,
            'validation_status':'candidate' if forward_pass else 'research_only',
            'note':'候选参数池预先固定；每次仅使用截止期以前的已结算模拟记录选参，候选需在随后区间验证后才启用。自动选参规则本身使用近期三个重叠窗口优化，后续自动研究锁定这些规则。固定对照沿用原128组候选池，在预热结束时一次选参。'}


class DynamicResearch:
    """Durable report and opt-in periodic research, independent of robot execution."""
    def __init__(self,service):
        self.service=service
        self.path=Path(service.root)/'data/private/dynamic-rotation.json'
        self.dual_path=self.path.with_name('dual-cycle.json')
        self.pattern_path=self.path.with_name('pattern-rotation.json')
        self.lock=threading.RLock()
        self.running=False
        self.state={'status':'idle','completed':0,'total':0}
        self.saved={'auto':False,'report':None}
        self.profile=load_release_profile(service.root)
        if self.path.exists():
            try:
                self.saved=json.loads(self.path.read_text(encoding='utf8'))
            except (OSError,ValueError):
                pass

    def store(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        temp=self.path.with_suffix('.tmp')
        temp.write_text(json.dumps(self.saved,ensure_ascii=False),encoding='utf8')
        temp.replace(self.path)

    def inputs(self):
        supplemental=[]
        for name in ('rotation-research-older-draws.json','rotation-research-draws.json'):
            loc=self.path.parent/name
            if loc.is_file():
                supplemental.extend(json.loads(loc.read_text(encoding='utf8')))
        return read_rows(self.service.db,supplemental)[-50000:]

    def page(self):
        with self.lock:
            result={'auto':self.saved['auto'],'state':dict(self.state),'report':self.saved['report']}
        if self.profile:
            result['release_profile']={k:self.profile[k] for k in
                ('profile_id','version','fit_cutoff','candidates','source_draws','validation_status','metrics')}
            for name,path in (('dual_cycle',self.dual_path),('patterns',self.pattern_path)):
                if not path.is_file():
                    continue
                try:
                    comparison=json.loads(path.read_text(encoding='utf8'))
                    if comparison.get('profile_id')==self.profile['profile_id']:
                        result[name]=comparison
                except (OSError,ValueError):
                    pass
        stability=self.path.with_name('dynamic-rotation-stability-research.json')
        if stability.is_file():
            try:
                candidate=json.loads(stability.read_text(encoding='utf8'))
                result['stability_research']={k:candidate[k] for k in
                    ('cutoff','candidates','policy_search','improved_previous','windows')}
            except (OSError,ValueError,KeyError):
                pass
        return result

    def request(self,body):
        if set(body)-{'action','enabled'}:
            raise ValueError('研究请求参数无效')
        action=body.get('action','run')
        if action=='auto':
            if type(body.get('enabled')) is not bool:
                raise ValueError('自动研究开关无效')
            with self.lock:
                self.saved['auto']=body['enabled']
                self.store()
            if body['enabled']:
                self.maybe_refresh()
        elif action in ('run','published','dual','patterns'):
            if action!='run' and self.profile is None:
                raise ValueError('没有已发布的动态策略规则')
            self.launch(published=action=='published',comparison=action if action in ('dual','patterns') else None)
        else:
            raise ValueError('研究操作无效')
        return {'ok':True,**self.page()}

    def launch(self,automatic=False,published=False,comparison=None):
        with self.lock:
            if self.running:
                if comparison:
                    raise ValueError('已有研究任务运行中，请在结束后重新发起回测')
                return
            self.running=True
            self.state={'status':'running','completed':0,'total':0}
            previous=self.saved.get('report')
        def work():
            try:
                rows=self.inputs()
                def progress(done,total,phase='candidates'):
                    with self.lock:
                        self.state.update(completed=done,total=total,phase=phase)
                if comparison:
                    if comparison=='patterns':
                        from .pattern_rotation import research
                        path=self.pattern_path
                    else:
                        from .dual_cycle import research
                        path=self.dual_path
                    result=research(rows,deepcopy(self.service.cfg['odds']),self.profile,progress,path.parent)
                    path.parent.mkdir(parents=True,exist_ok=True)
                    temp=path.with_suffix('.tmp')
                    temp.write_text(json.dumps(result,ensure_ascii=False),encoding='utf8')
                    temp.replace(path)
                    with self.lock:
                        self.state['status']='done'
                    return
                use_release=bool(self.profile and (published or not previous or previous.get('profile_id')!=self.profile['profile_id']))
                settings=None
                if use_release:
                    release=self.profile
                    locked={axis:bound_policy(rule,release['candidates']) for axis,rule in release['policies'].items()}
                    fit_cutoff=release['fit_cutoff']
                    reference=release.get('reference_policies')
                    settings=release['settings']
                    portfolio_rule=release.get('portfolio_rule')
                    reference_portfolio_rule=release.get('reference_portfolio_rule')
                    previous_search=release['policy_search']
                else:
                    locked=previous.get('policies') if automatic and previous else None
                    if locked and previous.get('version')!=VERSION:
                        locked={axis:bound_policy(rule,previous['candidates']) for axis,rule in locked.items()}
                    fit_cutoff=previous.get('policy_search',{}).get('fit_cutoff') if locked else None
                    reference=None
                    if previous and previous.get('policies'):
                        reference=previous.get('reference_policies') if locked else {
                            axis:bound_policy(rule,previous['candidates']) for axis,rule in previous['policies'].items()}
                    portfolio_rule=previous.get('portfolio_rule') if locked else None
                    reference_portfolio_rule=previous.get('reference_portfolio_rule') if locked else previous.get('portfolio_rule') if previous else None
                    previous_search=previous.get('policy_search',{}) if previous else {}
                    settings=previous.get('settings') if locked else None
                result=run(rows,deepcopy(self.service.cfg['odds']),settings=settings,progress=progress,locked=locked,
                           fit_cutoff=fit_cutoff,reference_policies=reference,portfolio_rule=portfolio_rule,
                           reference_portfolio_rule=reference_portfolio_rule)
                if locked:
                    result['policy_search']['locked_search']=previous_search.get('locked_search',previous_search)
                if self.profile:
                    result['profile_id']=self.profile['profile_id']
                with self.lock:
                    self.saved['report']=result
                    self.store()
                    self.state['status']='done'
            except Exception as error:
                with self.lock:
                    self.state.update(status='error',error=str(error))
            finally:
                with self.lock:
                    self.running=False
        threading.Thread(target=work,name='pc28-dynamic-research',daemon=True).start()

    def maybe_refresh(self):
        with self.lock:
            if self.running or not self.saved['auto']:
                return
            report=self.saved['report']
        cutoff=report['cutoff'] if report else 0
        count=self.service.db.query("""SELECT COUNT(*) n FROM draws WHERE id>? AND draw_utc IS NOT NULL
                 AND verification IN ('full_keno','crosschecked_abc') AND julianday(draw_utc)<=julianday('now')
                 AND NOT EXISTS(SELECT 1 FROM conflicts WHERE draw_id=draws.id AND resolved=0)""",(cutoff,))[0]['n']
        if report is None or report.get('version')!=VERSION or (self.profile and report.get('profile_id')!=self.profile['profile_id']) or count>=DEFAULT['step']:
            self.launch(automatic=True)

    def start(self):
        def loop():
            while not self.service.stop.is_set():
                self.maybe_refresh()
                if self.service.stop.wait(60):
                    break
        threading.Thread(target=loop,name='pc28-dynamic-monitor',daemon=True).start()
