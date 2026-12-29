"""Closed 1h/4h strategy-equity signals and rolling comparisons against the locked release."""
from dataclasses import dataclass
from itertools import product
import json
from pathlib import Path

import numpy as np

from .dynamic_policy import RankCache, replay_policy
from .dynamic_rotation import bound_policy, candidate_inputs, library, prefix_scores, profile_digest
from .indicator_filters import values
from .model import utcnow
from .portfolio_guard import apply
from .rotation_search import gates, simulate
from .strategy_rotation import NAMES, closed_bars, metrics, shadow


MODES = ('base', 'strict', 'weight10', 'weight25')
FALLBACKS = {'fallback10': 'weight10', 'fallback25': 'weight25'}
LABELS = ('大小', '单双')
WINDOWS = (1000, 5000, 10000)
LOOKBACK = 12
EMA = 8
RSI = 14


@dataclass(frozen=True)
class TimeFilter:
    entry: np.ndarray
    exit: np.ndarray
    bonus: np.ndarray
    drawdown: np.ndarray


def indicators(bars, mapping):
    """Compute on completed bars, resetting all indicator history at data gaps."""
    result = np.full((len(bars), 6, 7), np.nan)
    first = 0
    while first < len(bars):
        end = first+1
        while end < len(bars) and bars[end]['segment'] == bars[first]['segment']:
            end += 1
        group = bars[first:end]
        close = np.array([bar['close'] for bar in group])
        high = np.array([bar['high'] for bar in group])
        low = np.array([bar['low'] for bar in group])
        ema, rsi = (np.asarray(v, dtype=float).T for v in zip(
            *(values(series, EMA, RSI) for series in close.T)))
        for k in range(max(LOOKBACK, EMA, RSI+1), len(group)):
            support = low[k-LOOKBACK:k].min(axis=0)
            resistance = high[k-LOOKBACK:k].max(axis=0)
            atr = np.maximum(1, (high[k-RSI+1:k+1]-low[k-RSI+1:k+1]).mean(axis=0))
            above = close[k] > ema[k]
            rising = ema[k] > ema[k-1]
            rebound = (low[k] <= support+.25*atr) & above & (close[k] > close[k-1])
            breakout = (close[k] > resistance) & (rsi[k] > rsi[k-1])
            drawdown = (high[k-LOOKBACK+1:k+1].max(axis=0)-close[k])/atr
            result[first+k] = np.stack((above, rising, rsi[k], rebound, breakout,
                                         close[k] < support, drawdown), axis=1)
        first = end
    expanded = np.full((len(mapping), 6, 7), np.nan)
    valid = mapping >= 0
    expanded[valid] = result[mapping[valid]]
    return np.moveaxis(expanded, 2, 0)


def filters(hour, four):
    _, _, rsi, rebound, breakout, broken, drawdown = hour
    above, rising, strength, _, _, lost, _ = four
    ready = np.isfinite(rsi) & np.isfinite(strength)
    trigger = ready & ((rebound == 1) | (breakout == 1))
    bullish = (above == 1) & (rising == 1) & (strength > 50)
    blocked = (lost == 1) & (rising == 0)
    exits = ~ready | (broken == 1) | blocked
    # A conflicting 4h signal discounts the score. Only a broken support
    # with falling EMA forces an exit, so a neutral bar does not churn positions.
    direction = np.where(bullish, 1, -1)
    return {
        'base': None,
        'strict': TimeFilter(trigger & bullish, exits, np.zeros_like(rsi), drawdown),
        'weight10': TimeFilter(trigger & ~blocked, exits, 10*direction, drawdown),
        'weight25': TimeFilter(trigger & ~blocked, exits, 25*direction, drawdown),
    }


def build_tracks(rows, times, segments, pnl, eligible, specs, progress, baseline=None):
    inputs = (rows, times, segments, pnl, eligible)
    hourly, four = [indicators(*closed_bars(*inputs, interval)) for interval in ('1h', '4h')]
    modes = filters(hourly, four)
    # One packed byte per draw keeps all four candidate pools below 400 MB at 50k draws.
    packed = {name: np.empty((len(specs), len(rows)), dtype=np.uint8) for name in MODES}
    if baseline is not None:
        packed['base'] = baseline
    for i, (spec, p, h, index, edge) in enumerate(candidate_inputs(*inputs, specs)):
        for name, signal in modes.items():
            if name == 'base' and baseline is not None:
                continue
            mask, _ = simulate(*gates(p, h, spec, edge, signal), index, eligible, spec, 0, len(rows))
            packed[name][i] = np.packbits(mask, axis=1)[:, 0]
        if progress:
            progress(i+1, len(specs), 'dual')
    return packed


def replay(rows, pnl, hits, packed, profile, progress):
    warmup = profile['settings']['warmup']
    policies = [bound_policy(profile['policies'][axis], profile['candidates']) for axis in LABELS]
    tracks = {}
    for i, name in enumerate(MODES):
        if progress:
            progress(i, len(MODES), 'dual_replay')
        masks = np.unpackbits(packed[name][:, :, None], axis=2, count=6).view(bool)
        prefix = prefix_scores(pnl, hits, masks)
        # Axis-specific rank caches never share keys. Release the first before the next.
        tracks[name] = [replay_policy(prefix, masks, rows, pnl, hits, n, rule, warmup, RankCache(prefix))[0]
                        for n, rule in enumerate(policies)]
        del prefix, masks
    return tracks


def compare(pnl, hits, mask, start, end):
    result = metrics(pnl, hits, mask, start, end)
    result['strategies'] = {name: metrics(pnl, hits, mask & (np.arange(6) == i), start, end)
                            for i, name in enumerate(NAMES)}
    return result


def independent_tests(inputs, ranges):
    """Run all six ledgers without competing for a slot, using the same fixed 20-draw setup."""
    rows, times, segments, pnl, hits, eligible = inputs
    spec = dict(period=20, lookback=12, fast=5, middle=10, slow=20, rsi_period=14,
                entry_mode='mixed', hour_filter='up', rsi_min=40, rsi_max=75, exit_rsi=40,
                stop_atr=2, entry_score=60, exit_score=25, exit_overbought=True,
                momentum_weight=0, exit_hourly_weak=False, edge_window=100,
                edge_weight=0, edge_entry=-1, edge_exit=None)
    args = (rows, times, segments, pnl, eligible)
    _, period, hour, index, _ = next(candidate_inputs(*args, [spec]))
    hourly, four = [indicators(*closed_bars(*args, interval)) for interval in ('1h', '4h')]
    signals = filters(hourly, four)
    masks = {}
    for mode, signal in signals.items():
        _, entry, exits = gates(period, hour, spec, time_filter=signal)
        # An exit wins over an entry on the same bar. Only a fresh period bar may open.
        entry[1:] &= (index[1:] != index[:-1])[:, None]
        mask = np.zeros_like(eligible)
        active = np.zeros(6, dtype=bool)
        for i in range(len(rows)):
            active = (active | entry[i]) & ~exits[i]
            mask[i] = active & eligible[i]
        masks[mode] = mask
    ready = np.isfinite(four[2])
    for name, mode in FALLBACKS.items():
        masks[name] = np.where(ready, masks[mode], masks['base'])
    return {mode: {label: compare(pnl, hits, mask, first, last)['strategies']
                   for label, (first, last) in ranges.items()} for mode, mask in masks.items()}


def rank(results, reference):
    """Prefer sufficient activity, then improvements across the four training windows."""
    if any(item['orders'] < minimum for item, minimum in zip(results, (20, 80, 160, 200))):
        return (-1,)
    improvements = []
    for item, base in zip(results, reference):
        improvements.extend((item['net'] > base['net'],
                             item['win_rate'] > (base['win_rate'] or 0),
                             item['roi'] > (base['roi'] or 0),
                             item['max_drawdown'] < base['max_drawdown']))
    long = results[-1]
    return (sum(improvements), long['net'], -long['max_drawdown'], long['win_rate'], long['roi'])


def evaluate(rows, pnl, hits, tracks, profile, inputs=None):
    warmup = profile['settings']['warmup']
    end = len(rows)
    split = end-10000
    training = [(split-n, split) for n in WINDOWS]+[(warmup, split)]
    ranges = {str(n): (end-n, end) for n in WINDOWS}
    ranges['overall'] = (warmup, end)
    forward = next((i for i, row in enumerate(rows) if row['id'] > profile['fit_cutoff']), end)
    if forward < end:
        ranges['forward'] = (max(warmup, forward), end)
    ready = None
    if inputs is not None:
        raw = (rows, inputs[1], inputs[2], pnl, inputs[5])
        four = indicators(*closed_bars(*raw, '4h'))
        ready = np.isfinite(four[2, :, 0])
        tracks = dict(tracks)
        for name, mode in FALLBACKS.items():
            tracks[name] = [np.where(ready[:, None], tracks[mode][axis], tracks['base'][axis])
                            for axis in range(2)]
    combinations = {}
    scores = {}
    for a, b in product(tracks, repeat=2):
        key = a+'_'+b
        mask, _ = apply(tracks[a][0] | tracks[b][1], pnl, profile.get('portfolio_rule'), warmup)
        fit = [metrics(pnl, hits, mask, first, last) for first, last in training]
        if a == b == 'base':
            reference = fit
        scores[key] = rank(fit, reference)
        combinations[key] = {'modes': [a, b], 'training': fit, 'qualified': scores[key][0] >= 0,
                             'windows': {label: compare(pnl, hits, mask, first, last)
                                         for label, (first, last) in ranges.items()}}
    selected = max(scores, key=scores.get)
    if scores[selected][0] == -1:
        selected = 'base_base'
    return {'created': utcnow(), 'profile_id': profile['profile_id'], 'stake': 100,
            'independent': independent_tests(inputs, ranges) if inputs is not None else {},
            'source_draws': end, 'cutoff': rows[-1]['id'], 'fit_cutoff': rows[split-1]['id'],
            'release_cutoff': profile['fit_cutoff'], 'selected': selected,
            'ranges': {label: {'first': rows[first]['id'], 'last': rows[last-1]['id'], 'draws': last-first,
                               'ready': int(ready[first:last].sum()) if ready is not None else None}
                       for label, (first, last) in ranges.items()},
            'combinations': combinations}


def research(rows, odds, profile, progress=None, cache_dir=None):
    if len(rows) < profile['settings']['warmup']+20000:
        raise ValueError('双周期研究至少需要预热期及两段各10000期的有效开奖')
    times, segments, pnl, hits, eligible = shadow(rows, odds)
    specs = list(library(profile['settings']))
    digest = profile_digest([rows, specs, odds])
    packed = baseline = None
    if cache_dir:
        cache_dir = Path(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        path = cache_dir/'dual-tracks.npz'
        if path.is_file():
            with np.load(path, allow_pickle=False) as cache:
                if str(cache['digest']) == digest:
                    packed = {name: cache[name] for name in MODES}
        base_path = cache_dir/'dual-baseline.npz'
        if packed is None and base_path.is_file():
            with np.load(base_path, allow_pickle=False) as cache:
                if str(cache['digest']) == digest:
                    baseline = cache['masks'][:, :, 0]
    if packed is None:
        packed = build_tracks(rows, times, segments, pnl, eligible, specs, progress, baseline)
        if cache_dir:
            temp = path.with_suffix('.tmp.npz')
            np.savez_compressed(temp, digest=digest, **packed)
            temp.replace(path)
    tracks = replay(rows, pnl, hits, packed, profile, progress)
    return evaluate(rows, pnl, hits, tracks, profile, (rows, times, segments, pnl, hits, eligible))
