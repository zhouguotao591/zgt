"""Closed-hour EMA/RSI comparisons on continuously running neutral 100U signals."""
import copy
from datetime import datetime,timedelta

def validate(value):
    value=value or {}
    if not isinstance(value,dict) or set(value)-{'ema_period','rsi_period','rsi_min','rsi_max'}:raise ValueError('指标参数无效')
    result={'ema_period':20,'rsi_period':14,'rsi_min':50,'rsi_max':70,**value}
    for k in ('ema_period','rsi_period'):
        if type(result[k]) is not int or not 2<=result[k]<=200:raise ValueError('指标周期须为2—200整数')
    if not all(type(result[k]) in (int,float) for k in ('rsi_min','rsi_max')) or not 0<=result['rsi_min']<result['rsi_max']<=100:raise ValueError('RSI范围须为0—100且下限小于上限')
    return result

def values(closes,ep,rp):
    ema=[];rsi=[];e=None;gain=loss=0
    for i,c in enumerate(closes):
        if i==ep-1:e=sum(closes[:ep])/ep
        elif i>=ep:e+=2/(ep+1)*(c-e)
        ema.append(e)
        if i:
            d=c-closes[i-1];up=max(d,0);down=max(-d,0)
            if i<=rp:gain+=up;loss+=down
            if i==rp:gain/=rp;loss/=rp
            elif i>rp:gain=(gain*(rp-1)+up)/rp;loss=(loss*(rp-1)+down)/rp
        rsi.append(None if i<rp else 50 if gain==loss==0 else 100 if loss==0 else 100-100/(1+gain/loss))
    return ema,rsi

def compare(rows,snapshot,options=None):
    from .history_backtest import replay,income_candles
    from .strategy_signals import neutral
    from .trend_strategy import summary
    cfg=validate(options);shadow=copy.deepcopy(snapshot);shadow['settings']=neutral(shadow['settings'])
    _,orders=replay(rows,shadow)
    bars=income_candles(orders,'1h',rows[0]['_time'].isoformat(),rows[-1]['_time'].isoformat())
    ema,rsi=values([b['close'] for b in bars],cfg['ema_period'],cfg['rsi_period'])
    from .maintenance import covered_gap
    gaps=[b['_time'] for a,b in zip(rows,rows[1:]) if b['id']!=a['id']+1 or not (0<(b['_time']-a['_time']).total_seconds()<=480 or covered_gap(a['_time'],b['_time']))]
    cuts={0,len(bars)}
    for gap in gaps:
        cut=next((i for i,b in enumerate(bars) if datetime.fromisoformat(b['time'])>gap),len(bars))
        cuts.add(cut)
    for start,end in zip(sorted(cuts),sorted(cuts)[1:]):
        e,r=values([b['close'] for b in bars[start:end]],cfg['ema_period'],cfg['rsi_period'])
        ema[start:end]=e;rsi[start:end]=r
    # Reject decisions between a missing draw and the first subsequent full hour.
    groups={k:[] for k in ('baseline','ema','rsi','combined')};index=-1
    for order in orders:
        at=datetime.fromisoformat(order['beijing_time']).replace(tzinfo=rows[0]['_time'].astimezone(__import__('zoneinfo').ZoneInfo('Asia/Shanghai')).tzinfo)
        while index+1<len(bars) and datetime.fromisoformat(bars[index+1]['time'])+timedelta(hours=1)<=at:index+=1
        if any(datetime.fromisoformat(bars[index]['time'])<gap<=at for gap in gaps) if index>=0 else False:
            groups['baseline'].append(order);continue
        e=index>0 and ema[index] is not None and ema[index-1] is not None and bars[index]['close']>ema[index] and ema[index]>ema[index-1]
        r=index>=0 and rsi[index] is not None and cfg['rsi_min']<=rsi[index]<=cfg['rsi_max']
        groups['baseline'].append(order)
        if e:groups['ema'].append(order)
        if r:groups['rsi'].append(order)
        if e and r:groups['combined'].append(order)
    return {'settings':cfg,'interval':'1h','source':'标准固定100U信号收益；独立影子策略持续运行，已收盘小时K线判断，下一期生效。EMA收盘高于均线且均线上行；RSI位于设定区间；组合取交集。预热不足暂停，缺期后重新预热。仅研究过滤效果，不模拟实际资金风控和发送延迟。','results':{k:summary(v,10000000) for k,v in groups.items()},'candles':bars}
