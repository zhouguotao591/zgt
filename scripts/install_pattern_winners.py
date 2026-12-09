"""Add the three research winners as disabled drafts, with official frozen backtests."""
import json,threading
from pathlib import Path
from types import SimpleNamespace
from pc28.config import load
from pc28.db import DB
from pc28.custom_strategy import save
from pc28.history_backtest import prepare,execute,result_page
from pc28.model import utcnow

root=Path(__file__).resolve().parents[1]
folder=root/'data/exports/pattern-search-10000'
research=json.loads((folder/'analysis.json').read_text(encoding='utf8'))
cfg=load(root)
assert cfg['odds']==research['odds'],'Odds changed; revalidate before installation'
service=SimpleNamespace(root=root,cfg=cfg,db=DB(root/cfg['database']),lock=threading.RLock())
db=service.db
manifest_path=folder/'installed-strategies.json'
manifest=json.loads(manifest_path.read_text(encoding='utf8')) if manifest_path.exists() else {'created':utcnow(),'strategies':{}}
for axis in ('size','parity','combo'):
 item=research['axes'][axis];name='20期形态优选·'+item['name']+'（10000期样本）';settings=item['best']['settings']
 if axis in manifest['strategies']:
  key=manifest['strategies'][axis]['id']
  row=db.query('SELECT * FROM custom_strategies WHERE id=?',(key,))[0]
  assert json.loads(row['settings'])==settings and not row['enabled'],'Previously installed strategy was changed'
 else:
  existing=db.query('SELECT id,settings,enabled FROM custom_strategies WHERE name=? AND id NOT IN (SELECT id FROM deleted_strategies)',(name,))
  if existing:
   assert len(existing)==1 and json.loads(existing[0]['settings'])==settings and not existing[0]['enabled'],'Name collision'
   key=existing[0]['id']
  else:
   key=save(service,{'name':name,'settings':settings})['id']
   with db.tx() as c:c.execute("INSERT INTO public_visibility(kind,item_id,published) VALUES('strategy',?,0) ON CONFLICT(kind,item_id) DO UPDATE SET published=0",(key,))
  manifest['strategies'][axis]={'id':key,'name':name}
  manifest_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf8')
 record=manifest['strategies'][axis]
 if not record.get('run_id'):
  prepared=prepare(service,{'strategy_id':key,'range_mode':'count','periods':10000})
  prepared.update(cutoff_id=research['coverage']['last_id'],as_of=research['coverage']['actual_end'])
  print('backtesting',axis,key,flush=True)
  result=execute(service,prepared)
  assert result['coverage']['data_sha256']==research['coverage']['data_sha256'],'Frozen sample differs'
  for k in ('net','bets','wins','refunds','max_drawdown'):
   assert result[k]==item['best']['result'][k],(axis,k,result[k],item['best']['result'][k])
  result['notes'].append('此配置为固定10000期样本内参数搜索优选；冻结验证未显示稳定盈利，新增时保持停用和下架。')
  result['research_source']={'sample_sha256':research['coverage']['data_sha256'],'searched':item['searched'],'selection':'full_sample_max_net','validation_net':item['temporal_validation']['test']['net']}
  with db.tx() as c:c.execute('UPDATE history_backtest_runs SET result=? WHERE id=?',(json.dumps(result,ensure_ascii=False),result['run_id']))
  (root/'data'/result['summary_file'].lstrip('/')).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
  record.update(run_id=result['run_id'],net=result['net'],bets=result['bets'],win_rate=result['win_rate'],max_drawdown=result['max_drawdown'])
  manifest_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf8')
 assert not db.query('SELECT enabled FROM custom_strategies WHERE id=?',(key,))[0]['enabled']
 assert db.query('SELECT COUNT(*) n FROM custom_orders WHERE strategy=?',(key,))[0]['n']==0
 page=result_page(db,record['run_id'])
 assert page['result']['run_id']==record['run_id']
 print('verified',axis,json.dumps(record,ensure_ascii=True),flush=True)
print('INSTALLED',manifest_path,flush=True)
