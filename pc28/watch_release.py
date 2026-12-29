"""Incremental replay of the locked release, shared by both monitoring views."""
from copy import deepcopy
import json
from pathlib import Path
import threading

import numpy as np

from .dynamic_policy import RankCache, replay_policy
from .dynamic_rotation import bound_policy, library, prefix_scores, profile_digest
from .rotation_recent import feature_bank
from .rotation_search import gates, rolling_edge, simulate
from .strategy_rotation import AXES


def tracks(inputs, specs, start, states, model_ids):
    rows, times, segments, pnl, hits, eligible = inputs
    describe = feature_bank(rows,times,segments,pnl,eligible,start)
    edges, masks = {}, {}
    previous = None
    for i in model_ids:
        spec = specs[i]
        shape = tuple(spec[k] for k in ('period','lookback','fast','middle','slow','rsi_period'))
        if shape != previous:
            period, hour, index = describe(spec)
            previous = shape
        window = spec['edge_window']
        if window not in edges:
            edges[window] = rolling_edge(pnl,eligible,segments,window)[start:]
        flags = gates(period,hour,spec,edges[window])
        masks[i], _ = simulate(*flags,index,eligible[start:],spec,0,len(rows)-start,states[i])
    return masks


def make_checkpoint(inputs, odds, profile, directory):
    rows, times, segments, pnl, hits, eligible = inputs
    specs = list(library(profile['settings']))
    warmup = profile['settings']['warmup']
    if len(rows) < warmup:
        raise ValueError('发布版需要至少 5000 期有效数据预热')
    path = Path(directory)/'watch-tracks.npz'
    digest = lambda n: profile_digest([rows[:n],specs,odds,profile['profile_id']])
    packed, states = None, None
    if path.exists():
        with np.load(path,allow_pickle=False) as saved:
            n = saved['masks'].shape[1]
            if n <= len(rows) and str(saved['digest']) == digest(n):
                packed = saved['masks']
                states = json.loads(str(saved['states']))
    if packed is None:
        from .dynamic_rotation import candidate_inputs
        states = [[] for _ in specs]
        packed = np.empty((len(specs),len(rows)),dtype=np.uint8)
        for i,(spec,period,hour,index,edge) in enumerate(candidate_inputs(rows,times,segments,pnl,eligible,specs)):
            mask,_ = simulate(*gates(period,hour,spec,edge),index,eligible,spec,0,len(rows),states[i])
            packed[i] = np.packbits(mask,axis=1)[:,0]
    elif packed.shape[1] < len(rows):
        start = packed.shape[1]
        tail = tracks(inputs,specs,start,states,range(len(specs)))
        packed = np.concatenate((packed,np.stack([np.packbits(tail[i],axis=1)[:,0] for i in range(len(specs))])),axis=1)
    directory.mkdir(parents=True,exist_ok=True)
    temp = path.with_suffix('.tmp.npz')
    np.savez_compressed(temp,digest=digest(len(rows)),masks=packed,states=json.dumps(states))
    temp.replace(path)
    masks = np.unpackbits(packed[:,:,None],axis=2,count=6).view(bool)
    prefix = prefix_scores(pnl,hits,masks)
    release, leaders = np.zeros_like(eligible), []
    for axis,label in enumerate(('大小','单双')):
        policy = bound_policy(profile['policies'][label],len(specs))
        trace = {}
        release |= replay_policy(prefix,masks,rows,pnl,hits,axis,policy,warmup,RankCache(prefix),trace)[0]
        leaders.append(trace)
    checkpoint = {'digest':digest(len(rows)), 'states':states, 'leaders':leaders, 'mask':release}
    path = directory/'watch-release.npz'
    temp = path.with_suffix('.tmp.npz')
    np.savez_compressed(temp,digest=checkpoint['digest'],states=json.dumps(states),
                        leaders=json.dumps(leaders),mask=release)
    temp.replace(path)
    return checkpoint


def project(inputs, odds, profile, checkpoint):
    """Extend only the selected candidate(s) until the next policy evaluation boundary."""
    rows, times, segments, pnl, hits, eligible = inputs
    n = len(checkpoint['mask'])
    specs = list(library(profile['settings']))
    leaders = checkpoint['leaders']
    if len(rows)>min(t['until'] for t in leaders) or n>=len(rows):
        return None
    if checkpoint['digest'] != profile_digest([rows[:n],specs,odds,profile['profile_id']]):
        return None
    ids = {i for t in leaders for i in t['models']}
    states = {i:deepcopy(checkpoint['states'][i]) for i in ids}
    candidates = tracks(inputs,specs,n,states,ids)
    result = np.zeros_like(eligible)
    result[:n] = checkpoint['mask']
    for axis,trace in enumerate(leaders):
        members = AXES[axis]
        for model in trace['models']:
            idle = ~result[n:,members].any(axis=1)
            result[n:,members] |= candidates[model][:,members] & idle[:,None]
    return result


def get(engine, inputs, odds):
    directory = engine.path.parent
    with engine.lock:
        checkpoint = getattr(engine,'watch_checkpoint',None)
        path = directory/'watch-release.npz'
        if checkpoint is None and path.exists():
            with np.load(path,allow_pickle=False) as saved:
                checkpoint = {'digest':str(saved['digest']), 'mask':saved['mask'],
                              'states':json.loads(str(saved['states'])), 'leaders':json.loads(str(saved['leaders']))}
            engine.watch_checkpoint = checkpoint
    if checkpoint is not None:
        result = project(inputs,odds,engine.profile,checkpoint)
        if result is not None:
            return result
    with engine.lock:
        if not getattr(engine,'watch_building',False):
            engine.watch_building = True
            engine.watch_error = ''
            def build():
                try:
                    saved = make_checkpoint(tuple(x[:-1] for x in inputs),odds,engine.profile,directory)
                    with engine.lock:
                        engine.watch_checkpoint = saved
                except Exception as error:
                    engine.watch_error = str(error)
                finally:
                    engine.watch_building = False
            threading.Thread(target=build,name='pc28-release-watch',daemon=True).start()
    raise ValueError(getattr(engine,'watch_error','') or '正在更新发布版策略轨迹，完成后自动刷新')
