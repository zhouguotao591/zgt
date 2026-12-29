"""Focused searches around the two previously observed pattern-filter combinations."""
from dataclasses import asdict, replace
from itertools import product

import numpy as np

from .dual_cycle import WINDOWS, compare
from .pattern_filter import Rule, estimates, patterns, rank, release_estimates, replay, summaries
from .portfolio_guard import apply
from .strategy_rotation import AXES


SIZE_A = Rule('10p',10000,20,6,-10,-10,5,2,persistence=2)
SIZE_B = Rule('1h',2000,0,6,-10,None,source='release')
PARITY = Rule('5p',5000,20,6,-10,-10,5,2,persistence=2)
ANCHORS = ((SIZE_A, PARITY), (SIZE_B, PARITY))


def neighborhood(axis):
    """Change each control separately, then test interactions around each anchor."""
    seeds = (SIZE_A,SIZE_B) if axis == 0 else (PARITY,)
    pool = dict.fromkeys(seeds)
    for seed in seeds:
        for history, minimum, entry in product(
                (1000,1500,2000,2500,3000,4000,5000,7500,10000,12500),
                (4,6,8,10,12), (-25,-15,-10,-5,0,5,10)):
            pool[replace(seed,history=history,minimum=minimum,entry=entry)] = None
        for entry, exit_, persistence in product((-15,-10,-5,0),(-15,-10,-5,0,5),(1,2,3)):
            pool[replace(seed,entry=entry,exit=exit_,persistence=persistence)] = None
        for stop, hold in product((0,200,300,400,500,600,800),(0,10,15,20,30,40,60)):
            pool[replace(seed,stop_loss=stop,max_hold=hold)] = None
        if seed.source == 'release':
            for entry, loss, limit in product((-15,-10,-5,0,5),(0,200,300,400,500),(0,10,20,30,40)):
                pool[replace(seed,entry=entry,stop_loss=loss,max_hold=limit)] = None
            continue
        for interval, horizon, history in product(('5p','8p','10p','12p','15p','20p'),
                                                   (5,10,15,20,25,30),(3000,5000,7500,10000)):
            pool[replace(seed,interval=interval,horizon=horizon,history=history)] = None
        for margin, confirm, exit_ in product((0,2,3,5,7,10,15),(1,2,3,4),(-15,-10,-5,0)):
            pool[replace(seed,margin=margin,confirm=confirm,exit=exit_)] = None
        for entry, margin, confirm, stop in product((-15,-10,-5,0),(3,5,8),(1,2,3),(0,200,400)):
            pool[replace(seed,entry=entry,margin=margin,confirm=confirm,stop_loss=stop)] = None
    return sorted(pool,key=lambda x:(x.interval,x.history,x.horizon,x.minimum))


def axis_tracks(inputs, base, axis, progress=None):
    _, _, segments, pnl, hits, eligible = inputs
    members = AXES[axis]
    pool = neighborhood(axis)
    previous = key = None
    for i, rule in enumerate(pool):
        if previous != rule.interval:
            classes, danger, mapping = patterns(inputs,rule.interval)
            previous = rule.interval
            key = None
        params = rule.horizon, rule.history, rule.minimum
        if params != key:
            if rule.source == 'release':
                scores = release_estimates(classes,base,pnl,hits,rule.history,rule.minimum)
            else:
                scores = estimates(classes,mapping,pnl,hits,segments,*params)
            key = params
        mask = replay(base,eligible,scores,danger,mapping,rule,pnl,(members,))
        if progress and i%32 == 0:
            progress(i,len(pool),'refine_size' if axis == 0 else 'refine_parity')
        yield rule, mask[:,members]


def objective(values, base, anchors):
    """Historical diagnostic only. Prefer profit in the shortest window, then stability."""
    if any(m['orders'] < .55*b['orders'] for m,b in zip(values,base)):
        return (-1,)
    wins = [(m['win_rate'] or 0)-(b['win_rate'] or 0) for m,b in zip(values,base)]
    net = [m['net']-b['net'] for m,b in zip(values,base)]
    dd = [b['max_drawdown']-m['max_drawdown'] for m,b in zip(values,base)]
    positive = values[0]['net'] > 0
    better = sum(x > 0 for x in net+wins)
    stability = sum(x >= 0 for x in dd)
    gain = sum(m['net']>max(a[i]['net'] for a in anchors) for i,m in enumerate(values))
    hit = sum((m['win_rate'] or 0)>max(a[i]['win_rate'] or 0 for a in anchors)
              for i,m in enumerate(values))
    return (int(positive and better==8 and stability==4 and dd[-1]>0),
            int(positive), better+stability, better, gain+hit, min(dd),
            dd[-1], min(net), values[-1]['net'], values[0]['net'])


def search(inputs, base, profile, ranges, progress=None):
    rows, _, _, pnl, hits, _ = inputs
    warmup = profile['settings']['warmup']
    split = len(rows)-10000
    training = [(split-n,split) for n in WINDOWS]+[(warmup,split)]
    evaluation = [ranges[k] for k in ('1000','5000','10000','overall')]
    guard = profile.get('portfolio_rule')
    release = apply(base,pnl,guard,warmup)[0]
    fit = summaries(release,pnl,hits,training)
    reference = summaries(release,pnl,hits,evaluation)
    pools, diagnostic, seeds = [], [], {}
    for axis,members in enumerate(AXES):
        benchmark = summaries(base[:,members],pnl[:,members],hits[:,members],training)
        eval_base = summaries(base[:,members],pnl[:,members],hits[:,members],evaluation)
        candidates, hindsight = {}, {}
        for rule,part in axis_tracks(inputs,base,axis,progress):
            if any(rule==pair[axis] for pair in ANCHORS):
                seeds[rule] = part
            signature = np.packbits(part[:split]).tobytes()
            if signature not in candidates:
                values = summaries(part,pnl[:,members],hits[:,members],training)
                candidates[signature] = (rank(values,benchmark),rule,part)
            full = np.packbits(part).tobytes()
            if full not in hindsight:
                values = summaries(part,pnl[:,members],hits[:,members],evaluation)
                gains = [m['net']-b['net'] for m,b in zip(values,eval_base)]
                improvement = sum(x>0 for x in gains)
                score = (improvement, sum(gains), gains[-1], -values[-1]['max_drawdown'])
                hindsight[full] = (score,rule,part)
        pool = sorted(candidates.values(), key=lambda item:item[0], reverse=True)[:48]
        pools.append([(rule,part) for _,rule,part in pool])
        # These additional combinations can only be reported as retrospective.
        top = sorted(hindsight.values(),key=lambda item:item[0],reverse=True)[:40]
        diagnostic.append([(rule,part) for _,rule,part in top])
    anchor_masks = []
    for left,right in ANCHORS:
        for axis,rule in enumerate((left,right)):
            if not any(spec==rule for spec,_ in pools[axis]):
                pools[axis].append((rule,seeds[rule]))
        anchor_masks.append(apply(np.column_stack((seeds[left],seeds[right])),pnl,guard,warmup)[0])
    anchors = [summaries(mask,pnl,hits,evaluation) for mask in anchor_masks]
    best = {'anchor_a':(*ANCHORS[0],anchor_masks[0]),'anchor_b':(*ANCHORS[1],anchor_masks[1])}
    scores = {}
    tested = matched = 0
    training_pairs = {(a,b) for a,_ in pools[0] for b,_ in pools[1]}
    combined = [dict(pools[i]+diagnostic[i]) for i in range(2)]
    for i, ((left,large),(right,parity)) in enumerate(product(*(d.items() for d in combined))):
        if progress and i%32==0:
            progress(i,len(combined[0])*len(combined[1]),'refine_pairs')
        mask = apply(np.column_stack((large,parity)),pnl,guard,warmup)[0]
        actual = objective(summaries(mask,pnl,hits,evaluation),reference,anchors)
        tested += 1
        matched += int(actual[0]==1)
        if 'historical' not in scores or actual > scores['historical']:
            scores['historical'] = actual
            best['historical'] = (left,right,mask)
        if (left,right) in training_pairs:
            training_score = rank(summaries(mask,pnl,hits,training),fit)
            if 'refined' not in scores or training_score > scores['refined']:
                scores['refined'] = training_score
                best['refined'] = (left,right,mask)
    result = {}
    for name,(left,right,mask) in best.items():
        result[name] = {'rules':[asdict(left),asdict(right)],
                        'training':summaries(mask,pnl,hits,training),
                        'windows':{key:compare(pnl,hits,mask,first,last)
                                   for key,(first,last) in ranges.items()}}
    return {'pool':sum(len(neighborhood(axis)) for axis in range(2)),
            'tested':tested,'training_pairs':len(training_pairs),'matched':matched,'results':result}
