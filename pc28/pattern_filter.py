"""Walk-forward pattern filters on locked release signals, before portfolio risk control."""
from dataclasses import asdict, dataclass
from itertools import product

import numpy as np

from .dual_cycle import WINDOWS, compare
from .indicator_filters import values
from .pattern_rotation import recognize
from .portfolio_guard import apply
from .strategy_rotation import AXES, closed_bars, metrics


@dataclass(frozen=True)
class Rule:
    interval: str
    history: int
    horizon: int
    minimum: int
    entry: int | None
    exit: int | None
    margin: int = 0
    confirm: int = 2
    source: str = 'shadow'
    persistence: int = 1
    stop_loss: int = 0
    max_hold: int = 0


def patterns(inputs, interval, details=None):
    """Classify each completed candle once, resetting pivots and indicators at gaps."""
    rows, times, segments, pnl, _, eligible = inputs
    bars, mapping = closed_bars(rows, times, segments, pnl, eligible, interval)
    states = np.zeros((len(bars), 6), dtype=np.int8)
    risk = np.zeros_like(states, dtype=bool)
    first = 0
    while first < len(bars):
        end = first+1
        while end < len(bars) and bars[end]['segment'] == bars[first]['segment']:
            end += 1
        group = bars[first:end]
        for j in range(6):
            close = np.array([b['close'][j] for b in group])
            ema, rsi = values(close, 8, 14)
            for k, signal, reason, atr, weakening in recognize(group, j):
                price = close[k]
                if reason:
                    state = 1
                elif signal:
                    state = 2 if signal.pattern in ('双底','头肩底','底部反转','箱体反弹') else 3
                elif price < ema[k] and rsi[k] < 45:
                    state = 4
                elif price > ema[k] and rsi[k] > 55:
                    state = 5
                else:
                    state = 6 if weakening else 7
                states[first+k,j] = state
                peak = max(b['high'][j] for b in group[k-5:k+1])
                risk[first+k,j] = bool(reason or (weakening and peak-price >= 1.5*atr))
                if details is not None and first+k == mapping[-1]:
                    details[j] = {'pattern':reason or (signal.pattern if signal else {
                        4:'均线下方偏弱',5:'均线上方偏强',6:'动能转弱',7:'动能回升'}[state]),
                        'weakening':bool(weakening),'risk_level':float(peak-1.5*atr)}
        first = end
    valid = mapping >= 0
    classes = np.zeros((len(mapping),6), dtype=np.int8)
    danger = np.zeros_like(classes, dtype=bool)
    classes[valid] = states[mapping[valid]]
    danger[valid] = risk[mapping[valid]]
    return classes, danger, mapping


def estimates(classes, mapping, pnl, hits, segments, horizon, history, minimum):
    """Learn each strategy's conditional return from fully settled, same-segment observations."""
    scores = np.full(pnl.shape, np.nan)
    starts = np.flatnonzero((mapping >= 0) & (mapping != np.roll(mapping, 1)))
    starts = starts[starts+horizon < len(pnl)]
    starts = starts[segments[starts] == segments[starts+horizon]]
    for j in range(6):
        for state in range(1, 8):
            observed = starts[classes[starts,j] == state]
            targets = np.flatnonzero(classes[:,j] == state)
            if len(observed) < minimum or not len(targets):
                continue
            offsets = observed[:,None]+np.arange(horizon)
            returns = pnl[offsets,j]
            curve = np.column_stack((np.zeros(len(observed)),returns.cumsum(axis=1)))
            risk = (np.maximum.accumulate(curve,axis=1)-curve).max(axis=1)
            data = np.column_stack((curve[:,-1], hits[offsets,j].sum(axis=1), risk))
            prefix = np.vstack((np.zeros(3),data.cumsum(axis=0)))
            left = np.searchsorted(observed,targets-history)
            right = np.searchsorted(observed,targets-horizon,side='right')
            count = right-left
            valid = count >= minimum
            net, wins, dd = (prefix[right[valid]]-prefix[left[valid]]).T
            n = count[valid]
            roi = net/(10000*n*horizon)
            rate = wins/(n*horizon)
            scores[targets[valid],j] = 100*(roi+.5*(rate-.5)-.2*dd/(10000*n*horizon)-.1/np.sqrt(n))
    return scores


def release_estimates(classes, base, pnl, hits, history, minimum):
    """Condition on settled orders the release would have placed in the same state."""
    scores = np.full(pnl.shape, np.nan)
    for j in range(6):
        for state in range(1, 8):
            targets = np.flatnonzero(classes[:,j] == state)
            observed = targets[base[targets,j]]
            if len(observed) < minimum:
                continue
            left = np.searchsorted(observed, targets-history)
            right = np.searchsorted(observed, targets)
            n = right-left
            valid = n >= minimum
            net = np.r_[0,pnl[observed,j].cumsum()]
            wins = np.r_[0,hits[observed,j].cumsum()]
            roi = (net[right]-net[left])/(10000*np.maximum(1,n))
            rate = (wins[right]-wins[left])/np.maximum(1,n)
            scores[targets[valid],j] = 100*(roi[valid]+.5*(rate[valid]-.5)-.1/np.sqrt(n[valid]))
    return scores


def replay(base, eligible, scores, danger, mapping, rule, pnl=None, axes=AXES, trace=None):
    """A release entry is accepted once. A stop stays latched until a new release signal."""
    result = np.zeros_like(base)
    for axis in axes:
        active = None
        previous = None
        waiting = None
        count = 0
        weak = 0
        last_bar = -1
        opened = 0
        net = 0
        reason = ''
        for i in np.flatnonzero(base[:,axis].any(axis=1)):
            requested = next(j for j in axis if base[i,j])
            fresh = requested != previous or not i or not base[i-1,requested]
            if fresh:
                reason = ''
                active, waiting, count = requested, None, 0
                weak = 0
                opened, net = i, 0
                if rule.entry is not None and scores[i,requested] < rule.entry:
                    active = None
                    reason = '进场评分低于门槛'
            new_bar = fresh or mapping[i] != last_bar
            if active is not None and ((rule.stop_loss and net <= -100*rule.stop_loss)
                                       or (rule.max_hold and i-opened >= rule.max_hold)):
                active = None
            if active is not None and rule.exit is not None and new_bar:
                weak = weak+1 if scores[i,active] < rule.exit else 0
                if weak and (danger[i,active] or rule.persistence > 1 and weak >= rule.persistence):
                    active = None
                    reason = '形态转弱且评分低于退出门槛' if danger[i,requested] else '连续低分退出'
            if rule.margin and mapping[i] != last_bar and mapping[i] >= 0:
                choices = [j for j in axis if eligible[i,j] and not danger[i,j] and scores[i,j] >= 0]
                best = max(choices, key=lambda j:scores[i,j], default=None)
                incumbent = scores[i,active] if active is not None else 0
                if best is not None and best != active and scores[i,best] >= incumbent+rule.margin:
                    count = count+1 if waiting == best else 1
                    waiting = best
                    if count >= rule.confirm:
                        active, waiting, count = best, None, 0
                        reason = '连续确认后切换'
                        weak = 0
                        opened, net = i, 0
                else:
                    waiting, count = None, 0
            if active is not None and eligible[i,active]:
                result[i,active] = True
                if rule.stop_loss:
                    net += pnl[i,active]
            last_bar = mapping[i]
            previous = requested
        if trace is not None and base[-1,axis].any():
            trace.update(requested=previous,active=active,waiting=waiting,count=count,weak=weak,reason=reason)
    return result


def rules():
    for interval, history, horizon, minimum in product(('5p','10p','20p','1h'),(2000,5000,10000),(5,10,20),(6,12)):
        for entry, exit_ in ((-10,None),(0,None),(5,None),(None,-10),(None,0),(None,10),
                             (-10,0),(0,0),(0,10),(5,10)):
            yield Rule(interval,history,horizon,minimum,entry,exit_)
        for margin, confirm in ((5,2),(10,2),(10,3)):
            yield Rule(interval,history,horizon,minimum,-10,0,margin,confirm)
        for threshold in (-10,0,10):
            yield Rule(interval,history,horizon,minimum,None,threshold,persistence=2)
            yield Rule(interval,history,horizon,minimum,-10,threshold,5,2,persistence=2)
        if horizon == 5:
            for entry, exit_ in ((-10,None),(0,None),(None,0),(None,10),(-10,0),(0,10)):
                yield Rule(interval,history,0,minimum,entry,exit_,source='release')
            for margin in (5,10):
                yield Rule(interval,history,0,minimum,-10,0,margin,2,source='release')


def trajectories(inputs, base, progress=None):
    _, _, segments, pnl, hits, eligible = inputs
    cache = {}
    previous = None
    pool = list(rules())
    for i, rule in enumerate(pool):
        if rule.interval != previous:
            classes, danger, mapping = patterns(inputs, rule.interval)
            cache.clear()
            previous = rule.interval
        key = rule.horizon, rule.history, rule.minimum
        if key not in cache:
            if rule.source == 'release':
                cache[key] = release_estimates(classes,base,pnl,hits,rule.history,rule.minimum)
            else:
                cache[key] = estimates(classes, mapping, pnl, hits, segments, *key)
        mask = replay(base, eligible, cache[key], danger, mapping, rule)
        if progress and i % 12 == 0:
            progress(i, len(pool), 'filter')
        yield rule, mask


def summaries(mask, pnl, hits, ranges):
    """The equity curve changes only at draws with an order."""
    at = np.flatnonzero(mask.any(axis=1))
    active, pay, wins = mask[at], pnl[at], hits[at]
    return [metrics(pay, wins, active, *np.searchsorted(at, (first, last)))
            for first, last in ranges]


def rank(results, reference):
    """Prefer simultaneous gains, with a separate penalty for increased drawdown."""
    if any(m['orders'] < .55*b['orders'] for m,b in zip(results, reference)):
        return (-1,)
    net = [m['net']-b['net'] for m,b in zip(results, reference)]
    win = [(m['win_rate'] or 0)-(b['win_rate'] or 0) for m,b in zip(results, reference)]
    risk = [b['max_drawdown']-m['max_drawdown'] for m,b in zip(results, reference)]
    improved = sum(x > 0 for x in net+win)
    return (int(improved == 8 and min(risk) >= 0 and risk[-1] > 0),
            improved+sum(x>0 for x in risk), improved, sum(x>=0 for x in risk),
            min(net), min(win), risk[-1], net[-1])


def search(inputs, base, profile, progress=None):
    rows, _, _, pnl, hits, _ = inputs
    warmup = profile['settings']['warmup']
    end = len(rows)
    split = end-10000
    fit = [(split-n,split) for n in WINDOWS]+[(warmup,split)]
    ranges = {str(n):(end-n,end) for n in WINDOWS}
    ranges['overall'] = (warmup,end)
    forward = next((i for i,r in enumerate(rows) if r['id'] > profile['fit_cutoff']), end)
    if forward < end:
        ranges['forward'] = (max(warmup, forward), end)
    guard = profile.get('portfolio_rule')
    baseline, _ = apply(base,pnl,guard,warmup)
    reference = summaries(baseline,pnl,hits,fit)
    evaluation = [ranges[k] for k in ('1000','5000','10000','overall')]
    evaluation_ref = summaries(baseline,pnl,hits,evaluation)
    axis_base = [summaries(base[:,axis],pnl[:,axis],hits[:,axis],fit) for axis in AXES]
    shortlists = [{},{}]
    best = {'base': ((0,),None,None,baseline)}
    tested = 0
    matched = []

    def consider(left,right,mask,kind):
        nonlocal tested
        guarded, _ = apply(mask,pnl,guard,warmup)
        score = rank(summaries(guarded,pnl,hits,fit),reference)
        tested += 1
        for group in ('selected',kind):
            if group not in best or score > best[group][0]:
                best[group] = (score,left,right,guarded)
        # This diagnostic is never used to select a training winner.
        actual = rank(summaries(guarded,pnl,hits,evaluation),evaluation_ref)
        if actual[0] == 1:
            matched.append([asdict(r) if r else None for r in (left,right)])
        if 'retrospective' not in best or actual > best['retrospective'][0]:
            best['retrospective'] = (actual,left,right,guarded)

    for rule, mask in trajectories(inputs,base,progress):
        kind = 'switch' if rule.margin else 'exit' if rule.entry is None else 'entry' if rule.exit is None else 'both'
        consider(rule,rule,mask,kind)
        for a,axis in enumerate(AXES):
            part = mask[:,axis]
            key = np.packbits(part[:split]).tobytes()
            if key not in shortlists[a]:
                score = rank(summaries(part,pnl[:,axis],hits[:,axis],fit),axis_base[a])
                shortlists[a][key] = (score,rule,part)
    choices = []
    for a,axis in enumerate(AXES):
        tops = sorted(shortlists[a].values(), key=lambda item:item[0], reverse=True)[:32]
        choices.append([(None,base[:,axis])]+[(rule,part) for _,rule,part in tops])
    pairs = list(product(*choices))
    for i, ((left,large),(right,parity)) in enumerate(pairs):
        if left != right:
            consider(left,right,np.column_stack((large,parity)),'mixed')
        if progress and i % 20 == 0:
            progress(i,len(pairs),'filter_pairs')
    if best['selected'][0][0] < 0:
        best['selected'] = best['base']
    results = {}
    for name, (_,left,right,mask) in best.items():
        results[name] = {'rules':[asdict(r) if r else None for r in (left,right)],
                         'training':summaries(mask,pnl,hits,fit),
                         'windows':{key:compare(pnl,hits,mask,first,last)
                                    for key,(first,last) in ranges.items()}}
    original = results['base']['windows']
    selected = results['selected']['windows']
    passed = all(selected[k]['net'] > original[k]['net']
                 and (selected[k]['win_rate'] or 0) > (original[k]['win_rate'] or 0)
                 and selected[k]['max_drawdown'] < original[k]['max_drawdown']
                 for k in ('1000','5000','10000','overall'))
    from .pattern_refinement import search as refine
    refinement = refine(inputs,base,profile,ranges,progress)
    results.update(refinement.pop('results'))
    return {'tested':tested,'pool':len(list(rules())), 'matched':len(matched), 'matched_rules':matched,
            'refinement':refinement,
            'recommended':'selected' if passed else 'base',
            'results':results}
