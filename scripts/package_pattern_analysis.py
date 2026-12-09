"""Recheck temporal selection and package reviewed analysis without enabling strategies."""
import csv,json,hashlib,os
from pathlib import Path
from scripts.analyze_pattern_alert import OUT,ROOT,AXES,KINDS,verify,save_orders,snapshot_rows

r=json.loads((OUT/'analysis.json').read_text(encoding='utf8'))
rows,_=snapshot_rows()
for axis,x in r['axes'].items():
 with (OUT/(axis+'-initial-params.csv')).open() as f:params=[tuple(map(int,row[1:])) for row in csv.reader(f)]
 with (OUT/(axis+'-initial-metrics.csv')).open() as f:metrics=[{k:int(v) for k,v in row.items()} for row in csv.DictReader(f)]
 chosen=max(metrics,key=lambda m:(m['train_net_cents'],-m['id']))
 p=params[chosen['id']]
 snap,train,_=verify(rows[:7000],axis,p,name='train-only-selection')
 assert round(train['net']*100)==chosen['train_net_cents']
 _,test,orders=verify(rows[7000:],axis,p,name='frozen-validation')
 _,full,_=verify(rows,axis,p)
 x['temporal_validation']={'settings':snap['settings'],'train':train,'test':test,'full':full}
 save_orders(OUT/(axis+'-validation-orders.csv'),orders)
 # Independent arithmetic and direction audit from exported trade-level output.
 with (OUT/(axis+'-best-orders.csv')).open(encoding='utf-8-sig') as f:trades=list(csv.DictReader(f))
 net=peak=dd=0;hits=refunds=0
 raw={row['id']:row for row in rows}
 for o in trades:
  total=raw[int(o['target_draw'])]['total'];direction=o['direction']
  label=('大' if total>=14 else '小')+('单' if total%2 else '双')
  hit=(label==direction if len(direction)==2 else direction in label)
  if not hit:paid=-100
  elif total in (0,27) or (direction,total) in (('小单',13),('大双',14)):paid=0
  elif len(direction)==2:paid=100*(r['odds']['combo_thousandths'][direction]/1000-1)
  else:paid=100
  assert abs(paid-float(o['pnl']))<1e-8,(axis,o)
  assert hit==bool(int(o['hit']))
  net=round(net+paid,2);peak=max(peak,net);dd=max(dd,peak-net);hits+=hit;refunds+=paid==0
 result=x['best']['result']
 assert (net,len(trades),hits,refunds,round(dd,2))==(result['net'],result['bets'],result['wins'],result['refunds'],result['max_drawdown'])
 x['verification']['independent_export_arithmetic']='all trades reconciled: direction, payout, total net, hit count, refund count, maximum drawdown'

r['code_sha256']={name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in ['pc28/pattern_alert.py','pc28/history_backtest.py','pc28/model.py','scripts/analyze_pattern_alert.py','scripts/pattern_search_engine.cs']}
(OUT/'analysis.json').write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding='utf8')

def thin_result(s):return {k:s.get(k) for k in ['net','bets','wins','refunds','win_rate','profitable_win_rate','roi','investment','max_drawdown','balance']}
compact={'coverage':r['coverage'],'assumptions':r['assumptions'],'axes':{}}
curve_rows=[]
for axis,x in r['axes'].items():
 compact['axes'][axis]={'name':x['name'],'searched':x['searched'],'settings':x['best']['settings'],'result':thin_result(x['best']['result']),'default':thin_result(x['default']),'directions':x['best']['directions'],'isolated':{k:{'settings':v['settings'],'result':thin_result(v['result'])} for k,v in x['isolated'].items()},'validation':{'train':thin_result(x['temporal_validation']['train']),'test':thin_result(x['temporal_validation']['test'])}}
 compact['axes'][axis]['validationSettings']=x['temporal_validation']['settings']
 with (OUT/(axis+'-best-orders.csv')).open(encoding='utf-8-sig') as f:equity={int(o['target_draw']):float(o['equity']) for o in csv.DictReader(f)}
 net=0
 for i,row in enumerate(rows):
  net=equity.get(row['id'],net)
  if i%25==0 or i==len(rows)-1:curve_rows.append([i+1,net,x['name'],row['id']])
chart={'id':'pattern-search-curves','title':'样本内最佳参数的累计净收益','description':'固定100U；最近10000条有效开奖；13个缺失期号保留。各维度单独运行、独立本金。曲线每25期取样，表中最大回撤按全部订单计算。','height':320,'columns':['period','net','axis','draw_id'],'rows':curve_rows,'spec':{'type':'line','x':'period','y':'net','series':'axis','xLabel':'窗口内开奖序号','yLabel':'累计净收益（U）','showLegend':True,'startAtZero':True,'valueFormat':{'style':'decimal','maximumFractionDigits':2}}}
vis=Path(os.environ.get('PC28_VISUALIZATION_DIR',str(OUT/'visualizations')))
vis.mkdir(parents=True,exist_ok=True)
template=(ROOT/'scripts/pattern-analysis-fragment.html').read_text(encoding='utf8')
fragment=template.replace('__DATA__',json.dumps(compact,ensure_ascii=False).replace('<','\\u003c')).replace('__CHART__',json.dumps(chart,ensure_ascii=False).replace('<','\\u003c'))
(vis/'pattern-alert-analysis.html').write_text(fragment,encoding='utf8')
print(json.dumps({a:{'searched':x['searched'],'net':x['best']['result']['net'],'bets':x['best']['result']['bets'],'win_rate':x['best']['result']['win_rate'],'drawdown':x['best']['result']['max_drawdown'],'validation_net':x['temporal_validation']['test']['net']} for a,x in r['axes'].items()},ensure_ascii=True))
print('packaged',vis/'pattern-alert-analysis.html')

sources={'schemaVersion':1,'items':[{'id':'pattern-backtest','title':'20期形态预警参数搜索与逐笔回测','queries':[{'id':'draw-window','source':{'label':'本地开奖数据库与正式策略回测代码','tables':['draws','conflicts'],'files':['draws.json','coverage.json','odds.json','analysis.json','各维度最佳订单CSV','pattern_alert.py','history_backtest.py','pattern_search_engine.cs'],'sql':'SELECT * FROM draws ORDER BY id DESC LIMIT 11000;\nSELECT draw_id FROM conflicts WHERE resolved=0;','filters':['从有效记录中截取固定截止点的最近10000条','每次信号只观察目标期之前20条记录','缺期、异常时间与维护时段按正式回测规则跳过'],'metricDefinitions':[{'label':'净收益','definition':'已结算订单返还金额减下单本金之和，单位U。'},{'label':'方向命中率','definition':'方向命中订单数 / 实际结算订单数，包含命中退本。'},{'label':'实际盈利率','definition':'净盈利订单数 / 实际结算订单数，排除退本。'},{'label':'最大回撤','definition':'从历史累计净收益高点到随后低点的最大差额，按全部订单计算。'}],'caveats':['最佳仅指本次搜索范围内的样本内最佳，多形态参数没有全空间穷举。','原始区间仍缺13个期号；观察窗口跳过缺期并重新预热。','训练选择和后3000期冻结验证分开，后者三类均亏损；不据样本内收益推断未来获利。'],'executedAt':r['created']},'reportingPeriod':r['coverage']['actual_start']+' 至 '+r['coverage']['actual_end'],'columns':['维度','配置数','净收益U','下单数','方向命中率','最大回撤U'],'rows':[[x['name'],x['searched'],x['best']['result']['net'],x['best']['result']['bets'],x['best']['result']['win_rate'],x['best']['result']['max_drawdown']] for x in r['axes'].values()],'preview':{'kind':'aggregate','note':'三类维度各自在固定10000期窗口的样本内最优配置回测汇总。','totalRows':3}}]}]}
for item in sources['items']:
 for query in item['queries']:
  query['rows']=[dict(zip(query['columns'],row)) for row in query['rows']]
(OUT/'sources.json').write_text(json.dumps(sources,ensure_ascii=False,indent=2),encoding='utf8')

import zipfile
with zipfile.ZipFile(OUT.parent/'pattern-alert-10000-results.zip','w',zipfile.ZIP_DEFLATED) as z:
 for path in OUT.iterdir():
  if path.is_file() and path.suffix in ('.json','.csv') and not path.name.endswith('-features.csv'):z.write(path,path.name)
 for name in ['scripts/analyze_pattern_alert.py','scripts/package_pattern_analysis.py','scripts/pattern_search_engine.cs','pc28/pattern_alert.py','pc28/history_backtest.py','pc28/model.py']:z.write(ROOT/name,'source/'+name)
print('archive',OUT.parent/'pattern-alert-10000-results.zip')
