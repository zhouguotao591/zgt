import copy,json,math,tempfile,unittest
from unittest.mock import patch
from pathlib import Path
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from pc28.config import DEFAULT
from pc28.sequence_research import Engine,settings,clean,run,Research
from pc28.db import DB

def draws(n=400):
 t=datetime(2026,1,1,tzinfo=timezone.utc);out=[]
 for i in range(n):
  total=[16,7,16,8,7,16,7][i%7];a=total//3;b=total//3;c=total-a-b
  out.append(dict(id=100+i,draw_utc=(t+timedelta(seconds=210*i)).isoformat(),a=a,b=b,c=c,total=total,size='大' if total>=14 else '小',parity='单' if total%2 else '双'))
 return out

class SequenceTests(unittest.TestCase):
 def test_exact_counts_and_probability_normalization(self):
  rows,_=clean(draws());s=settings({'min_samples':1});e=Engine('size',s)
  for r in rows:e.align(r);e.observe(r)
  p=e.predict();c=next(c for c in p['components'] if c['length']==3)
  actual=[]
  for i in range(3,len(rows)):
   if [r['size'] for r in rows[i-3:i]]==c['pattern']:actual.append(rows[i]['size'])
  self.assertEqual(c['samples'],len(actual));self.assertEqual(c['counts']['大'],actual.count('大'));self.assertAlmostEqual(sum(p['probabilities'].values()),1)
  self.assertTrue(all(0<=p<=1 for p in p['probabilities'].values()));self.assertTrue(all(x['target_draw']<=rows[-1]['id'] for x in c['examples']))
 def test_no_future_leakage_and_earlier_training_only(self):
  rows,_=clean(draws());s=settings({'min_samples':1});start=rows[100]['_time'];end=rows[-1]['_time']
  summary,a,_=run(rows,s,DEFAULT['odds'],start,end)
  changed=copy.deepcopy(rows);changed[250].update(total=6,a=2,b=2,c=2,size='小',parity='双')
  _,b,_=run(changed,s,DEFAULT['odds'],start,end)
  self.assertEqual([x for x in a if x['target_draw']<350],[x for x in b if x['target_draw']<350])
  for axis in ('size','parity','combo'):
   x=next(x for x in a if x['target_draw']==350 and x['axis']==axis);y=next(x for x in b if x['target_draw']==350 and x['axis']==axis)
   self.assertEqual(x['probabilities'],y['probabilities']);self.assertLess(x['cutoff_draw'],x['target_draw'])
   chosen=[x for x in a if x['axis']==axis and x['stake']];m=summary[axis]
   self.assertEqual(sum(x['pnl'] for x in chosen),m['net']);self.assertEqual(len(chosen),m['bets']);self.assertEqual(sum(x['stake'] for x in chosen),m['investment'])
 def test_gap_and_invalid_rows_break_sequences(self):
  raw=draws(90);raw.pop(40);raw[50]['size']='错误';rows,q=clean(raw);self.assertEqual(q['missing_periods'],1);self.assertTrue(q['excluded'])
  s=settings({'min_samples':1});_,records,_=run(rows,s,DEFAULT['odds'],rows[0]['_time'],rows[-1]['_time'])
  self.assertTrue(all(x['cutoff_draw'] is None and not x['stake'] for x in records if x['target_draw']==141))
  e=Engine('size',s)
  for r in rows:e.align(r);e.observe(r)
  self.assertEqual(sum(e.base.values()),len(rows))
 def test_low_support_skips_and_parameters(self):
  rows,_=clean(draws(80));summary,records,_=run(rows,settings({'min_samples':10000}),DEFAULT['odds'],rows[0]['_time'],rows[-1]['_time'])
  self.assertTrue(all(x['bets']==0 for x in summary.values()));self.assertTrue(all(not x['stake'] for x in records))
  for body in ({'lengths':[]},{'lengths':[True]},{'edge':float('nan')},{'min_samples':0},{'warmup':99},{'stake':0},{'x':1}):
   with self.assertRaises(ValueError):settings(body)

class PersistenceTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.db=DB(Path(self.tmp.name)/'test.sqlite3');self.s=SimpleNamespace(db=self.db,cfg=copy.deepcopy(DEFAULT));self.r=Research(self.s)
  with self.db.tx() as c:
   for r in draws():c.execute('INSERT INTO draws(id,draw_utc,a,b,c,total,size,parity,numbers,source,first_seen,verification,source_time,raw_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(r['id'],r['draw_utc'],r['a'],r['b'],r['c'],r['total'],r['size'],r['parity'],'null','test',r['draw_utc'],'crosschecked_abc',r['draw_utc'],'test'))
 def tearDown(self):self.tmp.cleanup()
 def test_saved_report_paging_and_no_orders(self):
  raw=draws();before=self.db.query('SELECT * FROM draws');p=self.r.prepare({'start':raw[100]['draw_utc'],'end':raw[-1]['draw_utc'],'settings':{'min_samples':1}});report=self.r.execute(p)
  d=self.r.page({'action':'result','id':report['id'],'axis':'size','page':'999'});self.assertEqual(d['page'],d['pages']);self.assertEqual(d['total'],300);self.assertLessEqual(len(d['rows']),50);self.assertEqual(before,self.db.query('SELECT * FROM draws'))
  with self.assertRaises(ValueError):self.r.page({'action':'result','id':report['id'],'axis':'bad'})
  with self.assertRaises(ValueError):self.r.prepare({'start':raw[10]['draw_utc'],'end':raw[0]['draw_utc']})
 def test_stale_live_preview_never_archived(self):
  d=self.r.page({'action':'preview'});self.assertTrue(all(not x['direction'] for x in d['cards'].values()));self.assertEqual(self.db.query('SELECT * FROM sequence_live'),[])
 def test_live_prediction_is_first_write_only_and_scored_after_draw(self):
  now=datetime.now(timezone.utc);raw=draws()
  with self.db.tx() as c:
   for i,r in enumerate(raw):c.execute('UPDATE draws SET draw_utc=? WHERE id=?',((now-timedelta(seconds=(399-i)*210+5)).isoformat(),r['id']))
  with patch('pc28.sequence_research.maintenance.block_reason',return_value=''):
   a=self.r.page({'action':'preview'});saved=self.db.query('SELECT * FROM sequence_live');self.assertEqual(len(saved),3)
   b=self.r.page({'action':'preview'});self.assertEqual(saved,self.db.query('SELECT * FROM sequence_live'));self.assertEqual(a['cards'],b['cards'])
   at=now+timedelta(seconds=205)
   with self.db.tx() as c:c.execute("INSERT INTO draws(id,source_time,draw_utc,numbers,a,b,c,total,size,parity,first_seen,source,raw_hash) VALUES(500,?,?,'null',2,2,2,6,'小','双',?,'test','test')",(at.isoformat(),at.isoformat(),at.isoformat()))
   with patch('pc28.sequence_research.datetime',wraps=datetime) as clock:
    clock.now.return_value=at+timedelta(seconds=10);self.r.page({'action':'preview'})
   self.assertEqual(self.db.query('SELECT COUNT(*) n FROM sequence_live WHERE target_draw=500 AND actual IS NOT NULL')[0]['n'],3)


class ResearchHTTPTests(unittest.TestCase):
 def setUp(self):
  import test_auth
  self.fixture=test_auth.AuthTests();self.fixture.setUp();self.fixture.setup()
 def tearDown(self):self.fixture.tearDown()
 def test_admin_research_routes_and_public_denial(self):
  status,d=self.fixture.admin.call('/api/admin/ai-research');self.assertEqual(status,200);self.assertIn('runs',d)
  status,d=self.fixture.admin.call('/api/admin/ai-research',{});self.assertEqual(status,400)
  import test_auth
  public=test_auth.Client(self.fixture.url);status,d=public.call('/api/admin/ai-research');self.assertEqual(status,403)
