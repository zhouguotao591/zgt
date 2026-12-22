"""Causal combined-portfolio drawdown controls on fixed-stake shadow signals."""
import numpy as np

from .strategy_rotation import AXES


def prepare(mask,pnl,step,start):
    modes=np.zeros((len(mask),3),dtype=np.int64)
    modes[:,1]=(mask[:,AXES[0]]*pnl[:,AXES[0]]).sum(axis=1)
    modes[:,2]=(mask[:,AXES[1]]*pnl[:,AXES[1]]).sum(axis=1)
    modes[:,0]=modes[:,1]+modes[:,2]
    totals=np.vstack((np.zeros(3,dtype=np.int64),np.cumsum(modes,axis=0)))
    points=list(range(start,len(mask),step))
    blocks=[]
    for first in points:
        stop=min(len(mask),first+step)
        curve=np.vstack((np.zeros(3,dtype=np.int64),np.cumsum(modes[first:stop],axis=0)))
        blocks.append((first,stop,curve[-1],curve.max(axis=0),curve.min(axis=0),
                       (np.maximum.accumulate(curve,axis=0)-curve).max(axis=0)))
    return totals,blocks


def apply(mask,pnl,rule,start,prepared=None):
    """Re-evaluate risk only at block boundaries using previously settled P&L."""
    if not rule or not rule.get('threshold'):
        return mask.copy(),[]
    totals,blocks=prepared if prepared is not None else prepare(mask,pnl,rule['step'],start)
    chosen=np.full(len(mask),-1,dtype=np.int8)
    equity=peak=0
    cooldown=0
    tripped=False
    events=[]
    for first,stop,net,high,low,internal in blocks:
        shadow=totals[first]-totals[max(start,first-rule['window'])]
        if tripped:
            cooldown=rule['cooldown']
            peak=equity
            events.append({'offset':first,'action':rule['mode'],'reason':'组合模拟回撤达到阈值'})
            tripped=False
        mode=0
        if cooldown>0:
            cooldown-=1
            if rule['mode']=='reduce':
                mode=1 if shadow[1]>=shadow[2] else 2
                if rule['recover_positive'] and shadow[mode]<=0:
                    mode=-1
            else:
                mode=-1
        elif rule['recover_positive'] and shadow[0]<0 and peak-equity>=rule['threshold']*50:
            mode=-1
        if mode<0:
            continue
        chosen[first:stop]=mode
        drawdown=max(peak-(equity+int(low[mode])),int(internal[mode]))
        peak=max(peak,equity+int(high[mode]))
        equity+=int(net[mode])
        if drawdown>=rule['threshold']*100 and (not rule.get('require_negative') or shadow[0]<0):
            tripped=True
    membership=np.stack((np.ones(6,dtype=bool),np.isin(np.arange(6),AXES[0]),np.isin(np.arange(6),AXES[1])))
    valid=chosen>=0
    result=np.zeros_like(mask)
    result[valid]=mask[valid]&membership[chosen[valid]]
    return result,events
