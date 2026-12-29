"""Walk-forward recognition and rotation on six fixed-100U shadow equity curves."""
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .dual_cycle import LABELS, WINDOWS, compare, indicators, rank
from .dynamic_policy import RankCache, replay_policy
from .dynamic_rotation import bound_policy, build_masks, library, prefix_scores, profile_digest
from .indicator_filters import values
from .model import utcnow
from .portfolio_guard import apply
from .strategy_rotation import AXES, NAMES, closed_bars, metrics, shadow


HORIZONS = (5, 10, 20)
MODES = ('base', 'fixed', 'ai', 'ai_conservative')
SAMPLES = {'ai': 6, 'ai_conservative': 12}
MARGIN = 10
CONFIRM = 2
HISTORY = 10000


@dataclass(frozen=True)
class Signal:
    pattern: str
    stop: float
    score: float
    target: float = np.inf


def neckline(pivots, atr, bottom):
    """Find the neckline of the latest confirmed double or head-and-shoulders pattern."""
    side = -1 if bottom else 1
    if len(pivots) < 3 or pivots[-1][0] != side:
        return None
    values = [v for _, v in pivots[-5:]]
    if len(values) == 5:
        left, a, head, b, right = values
        if (abs(left-right) <= atr and side*(head-left) >= .5*atr
                and side*(head-right) >= .5*atr and abs(a-b) <= 1.5*atr):
            return ('头肩底' if bottom else '头肩顶', max(a,b) if bottom else min(a,b))
    left, middle, right = values[-3:]
    if abs(left-right) <= .8*atr and side*(right-middle) >= atr:
        return ('双底' if bottom else '双顶', middle)
    return None


def recognize(bars, strategy):
    """A pivot needs two bars on its right. A bullish neckline needs a later retest."""
    close = np.array([b['close'][strategy] for b in bars])
    low = np.array([b['low'][strategy] for b in bars])
    high = np.array([b['high'][strategy] for b in bars])
    ema, rsi = values(close, 8, 14)
    pivots = []
    pending = None
    for k in range(15, len(bars)):
        pivot = k-2
        around = close[pivot-2:k+1]
        side = 1 if np.argmax(around) == 2 else -1 if np.argmin(around) == 2 else 0
        if side:
            point = (side, close[pivot])
            if pivots and pivots[-1][0] == side:
                if side*(point[1]-pivots[-1][1]) > 0:
                    pivots[-1] = point
            else:
                pivots.append(point)
        atr = max(100, (high[k-13:k+1]-low[k-13:k+1]).mean())
        support, resistance = low[k-12:k].min(), high[k-12:k].max()
        price, prior = close[k], close[k-1]
        rising = rsi[k] > rsi[k-1]
        signal = None
        exit_reason = '跌破支撑' if price < support else ''
        top = neckline(pivots, atr, False)
        if top and prior >= top[1] > price:
            exit_reason = top[0]+'跌破颈线'
        if pending:
            name, level, started = pending
            if price < level or k-started > 5:
                pending = None
            elif low[k] <= level+.25*atr and rising and price > prior:
                signal = Signal(name, level, 85)
                pending = None
        bottom = neckline(pivots, atr, True)
        if bottom and prior <= bottom[1] < price:
            pending = (*bottom, k)
        if (not signal and rising and price > prior and low[k] <= support+.5*atr
                and resistance-support <= 6*atr and price < resistance
                and abs(ema[k]-ema[k-4]) <= atr):
            signal = Signal('箱体反弹', support, 65, resistance)
        if not signal and rising and price > prior and price > ema[k]:
            if price > resistance:
                signal = Signal('突破压力', resistance, 75)
            elif ema[k] > ema[k-1] and low[k] <= ema[k]+.25*atr:
                if close[k-6] > close[k-12]+2*atr and close[k-3] < close[k-6]:
                    signal = Signal('旗形整理', low[k-5:k+1].min(), 75)
                elif close[k-6] > close[k-12] and low[k-6:k].min() > low[k-12:k-6].min():
                    signal = Signal('上升通道', low[k-6:k].min(), 70)
                else:
                    signal = Signal('均线回踩', support, 60)
        if not signal and rising and price > prior and low[k] <= support+.25*atr and rsi[k-1] < 40:
            signal = Signal('底部反转', support, 60)
        yield k, signal if not exit_reason else None, exit_reason, atr, rsi[k] < rsi[k-1]


def events(inputs):
    rows, times, segments, pnl, eligible = inputs
    result = defaultdict(list)
    for interval in ('1h', '20p'):
        bars, mapping = closed_bars(*inputs, interval)
        offsets = {mapping[i]: i for i in np.flatnonzero(np.diff(mapping, prepend=-1)) if mapping[i] >= 0}
        start = 0
        while start < len(bars):
            end = start+1
            while end < len(bars) and bars[end]['segment'] == bars[start]['segment']:
                end += 1
            group = bars[start:end]
            for j in range(6):
                for k, signal, reason, atr, weakening in recognize(group, j):
                    i = offsets.get(start+k)
                    if i is not None:
                        result[i].append((j, interval, signal, reason, group[k]['close'][j], atr, weakening))
            start = end
    above, rising, rsi, _, _, lost, _ = indicators(*closed_bars(*inputs, '4h'))
    bonus = np.where(np.isfinite(rsi), np.where((above == 1) & (rising == 1) & (rsi > 50), 10, -10), 0)
    return result, bonus, (lost == 1) & (rising == 0)


class History:
    """A sample is available only after its entire horizon settles in the same segment."""
    def __init__(self, pnl, hits, segments):
        self.pnl, self.hits, self.segments = pnl, hits, segments
        self.pending = defaultdict(list)
        self.samples = defaultdict(deque)

    def observe(self, i, key):
        for duration in HORIZONS:
            self.pending[i+duration].append((key, i, duration))

    def settle(self, i):
        for key, start, duration in self.pending.pop(i, ()):
            if self.segments[start] != self.segments[i]:
                continue
            j = key[0]
            curve = np.r_[0, np.cumsum(self.pnl[start:i, j])]
            drawdown = (np.maximum.accumulate(curve)-curve).max()
            self.samples[key, duration].append((start, curve[-1], self.hits[start:i,j].sum(), drawdown))

    def score(self, i, key, minimum):
        choices = []
        for duration in HORIZONS:
            history = self.samples[key, duration]
            while history and history[0][0] < i-HISTORY:
                history.popleft()
            if len(history) < minimum:
                continue
            _, net, wins, risk = np.asarray(history).mean(axis=0)
            roi, rate = net/(10000*duration), wins/duration
            if roi > 0 and rate > .5:
                score = 60+100*(roi+.5*(rate-.5)-.25*risk/(10000*duration)-.2/np.sqrt(len(history)))
                if score >= 60:
                    choices.append((score, duration, len(history)))
        return max(choices, default=None)


def simulate_patterns(rows, times, segments, pnl, hits, eligible, warmup):
    signals, bonus, blocked = events((rows, times, segments, pnl, eligible))
    history = History(pnl, hits, segments)
    modes = MODES[1:]
    masks = {m: np.zeros_like(eligible) for m in modes}
    independent = {m: np.zeros_like(eligible) for m in modes}
    logs = {m: [] for m in modes}
    positions = {m: {} for m in modes}
    active = {m: [None, None] for m in modes}
    waiting = {m: [None, None] for m in modes}
    for i, row in enumerate(rows):
        history.settle(i)
        updates = signals.get(i, ())
        gap = i > 0 and segments[i] != segments[i-1]
        for j, interval, signal, *_ in updates:
            if signal:
                history.observe(i, (j, interval, signal.pattern))
        if i < warmup:
            continue
        for mode in modes:
            current = positions[mode]
            exits = {}
            for j, pos in list(current.items()):
                if gap:
                    exits[j] = '缺期重置'
                elif blocked[i,j]:
                    exits[j] = '4小时支撑失守'
                elif i >= pos['until']:
                    exits[j] = '持有期结束'
                elif pnl[pos['start']:i,j].sum() <= -20000:
                    exits[j] = '累计亏损达到200U'
            for j, interval, signal, reason, price, atr, weakening in updates:
                pos = current.get(j)
                if reason:
                    exits[j] = reason
                elif pos and pos['interval'] == interval:
                    if price < pos['stop']:
                        exits[j] = '跌破形态支撑'
                    elif price >= pos['target'] and weakening:
                        exits[j] = '箱体压力位转弱'
                    elif pos['peak']-price >= 2*atr:
                        exits[j] = '回撤达到2倍波幅'
                    pos['peak'] = max(pos['peak'], price)
            for j in exits:
                current.pop(j, None)
            for j, interval, signal, _, price, _, _ in updates:
                if not signal or j in exits or blocked[i,j]:
                    continue
                evidence = (signal.score, 20, 0) if mode == 'fixed' else history.score(
                    i, (j, interval, signal.pattern), SAMPLES[mode])
                if evidence is None:
                    continue
                score, duration, samples = evidence
                score += bonus[i,j]
                if score < 60 or (j in current and current[j]['score'] >= score):
                    continue
                current[j] = dict(start=i, until=i+duration, score=score, interval=interval,
                                  pattern=signal.pattern, stop=signal.stop, target=signal.target,
                                  peak=price, samples=samples, duration=duration)
            for j in current:
                independent[mode][i,j] = eligible[i,j]
            for axis, members in enumerate(AXES):
                old = active[mode][axis]
                chosen = old if old in current else None
                candidates = [j for j in members if j in current]
                best = max(candidates, key=lambda j: current[j]['score'], default=None)
                if chosen is None:
                    chosen = best
                    waiting[mode][axis] = None
                elif updates and any(item[0] in members for item in updates):
                    challenger = best != chosen and current[best]['score'] >= current[chosen]['score']+MARGIN
                    if challenger and waiting[mode][axis] == best:
                        chosen = best
                        waiting[mode][axis] = None
                    else:
                        waiting[mode][axis] = best if challenger else None
                if chosen != old:
                    active[mode][axis] = chosen
                    if old is not None:
                        logs[mode].append(dict(draw=row['id'], strategy=NAMES[old], action='退出',
                                               reason=exits.get(old, '连续确认后切换')))
                    if chosen is not None:
                        pos = current[chosen]
                        logs[mode].append(dict(draw=row['id'], strategy=NAMES[chosen], action='进场',
                                               reason=pos['pattern'], interval=pos['interval'],
                                               score=round(float(pos['score']), 2), samples=pos['samples'],
                                               duration=pos['duration']))
                if chosen is not None:
                    masks[mode][i,chosen] = eligible[i,chosen]
    return masks, independent, logs


def release_mask(inputs, odds, profile, progress, cache_dir):
    rows, times, segments, pnl, hits, eligible = inputs
    specs = list(library(profile['settings']))
    digest = profile_digest([rows, specs, odds, profile['profile_id']])
    path = Path(cache_dir)/'pattern-release.npz' if cache_dir else None
    if path and path.is_file():
        with np.load(path, allow_pickle=False) as saved:
            if str(saved['digest']) == digest and saved['mask'].shape == pnl.shape:
                return saved['mask']
    masks = build_masks(rows, times, segments, pnl, eligible, specs, progress)
    prefix = prefix_scores(pnl, hits, masks)
    warmup = profile['settings']['warmup']
    result = np.zeros_like(eligible)
    for axis, label in enumerate(LABELS):
        policy = bound_policy(profile['policies'][label], len(specs))
        result |= replay_policy(prefix, masks, rows, pnl, hits, axis, policy, warmup, RankCache(prefix))[0]
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix('.tmp.npz')
        np.savez_compressed(temp, digest=digest, mask=result)
        temp.replace(path)
    return result


def evaluate(rows, pnl, hits, masks, independent, logs, profile):
    warmup = profile['settings']['warmup']
    end = len(rows)
    split = end-10000
    training = [(split-n, split) for n in WINDOWS]+[(warmup, split)]
    ranges = {str(n): (end-n, end) for n in WINDOWS}
    ranges['overall'] = (warmup, end)
    forward = next((i for i, row in enumerate(rows) if row['id'] > profile['fit_cutoff']), end)
    if forward < end:
        ranges['forward'] = (max(warmup, forward), end)
    results, scores = {}, {}
    for a in MODES:
        for b in MODES:
            key = a+'_'+b
            combined = np.column_stack((masks[a][:,:3], masks[b][:,3:]))
            mask, _ = apply(combined, pnl, profile.get('portfolio_rule'), warmup)
            fit = [metrics(pnl, hits, mask, first, last) for first, last in training]
            if a == b == 'base':
                reference = fit
            scores[key] = rank(fit, reference)
            results[key] = {'modes': [a, b], 'qualified': scores[key][0] >= 0, 'training': fit,
                            'windows': {k: compare(pnl, hits, mask, first, last)
                                        for k, (first,last) in ranges.items()}}
    chosen = max(scores, key=scores.get)
    if scores[chosen][0] < 0:
        chosen = 'base_base'
    baseline = results['base_base']['windows']
    candidate = results[chosen]['windows']
    # Keep the training decision separate from the subsequent comparison.
    passed = chosen != 'base_base' and all(
        candidate[key]['net'] > baseline[key]['net']
        and (candidate[key]['win_rate'] or 0) > (baseline[key]['win_rate'] or 0)
        and (candidate[key]['roi'] or 0) > (baseline[key]['roi'] or 0)
        and candidate[key]['max_drawdown'] <= baseline[key]['max_drawdown']
        for key in ('1000','5000','10000','overall'))
    return {'created': utcnow(), 'profile_id': profile['profile_id'], 'stake': 100,
            'recommended': chosen if passed else 'base_base',
            'source_draws': end, 'cutoff': rows[-1]['id'], 'fit_cutoff': rows[split-1]['id'],
            'release_cutoff': profile['fit_cutoff'], 'selected': chosen,
            'ranges': {key: {'first': rows[first]['id'], 'last': rows[last-1]['id'], 'draws': last-first}
                       for key, (first,last) in ranges.items()},
            'combinations': results,
            'independent': {mode: {k: compare(pnl, hits, mask, first, last)['strategies']
                                   for k, (first,last) in ranges.items()} for mode, mask in independent.items()},
            'events': {mode: records[-30:] for mode, records in logs.items()}}


def research(rows, odds, profile, progress=None, cache_dir=None):
    from .pattern_filter import search
    warmup = profile['settings']['warmup']
    if len(rows) < warmup+20000:
        raise ValueError('形态研究需要预热期及两段各10000期的有效开奖')
    inputs = (rows, *shadow(rows, odds))
    if progress:
        progress(0, 1, 'patterns')
    masks, independent, logs = simulate_patterns(*inputs, warmup)
    masks['base'] = release_mask(inputs, odds, profile, progress, cache_dir)
    if progress:
        progress(1, 1, 'patterns')
    report = evaluate(rows, inputs[3], inputs[4], masks, independent, logs, profile)
    report['filters'] = search(inputs, masks['base'], profile, progress)
    return report
