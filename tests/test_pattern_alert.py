import copy,json,unittest
from datetime import datetime,timedelta,timezone
from pc28.config import DEFAULT
from pc28.pattern_alert import defaults,validate,detect,signal,settled
from pc28.history_backtest import replay,selection,execute,prepare

def rows(values,axis='size',start=None):
 start=start or datetime(2026,1,1,tzinfo=timezone.utc);out=[]
 totals={'大':16,'小':7,'单':15,'双':8,'大单':15,'大双':16,'小单':7,'小双':8}
 for i,v in enumerate(values):
  total=totals[v];at=start+timedelta(seconds=210*i);a=total//3
  out.append(dict(id=100+i,draw_utc=at.isoformat(),first_seen=at.isoformat(),_time=at,a=a,b=a,c=total-2*a,total=total,size='大' if total>=14 else '小',parity='单' if total%2 else '双',verification='full_keno'))
 return out
def rule(kind,axis='size',**updates):
 s=defaults(DEFAULT,axis)
 for r in s['pattern_rules']:r['enabled']=r['kind']==kind
 s.update(updates);return s

class PatternTests(unittest.TestCase):
 def test_patterns_and_reverse(self):
  for kind,values,want in [('long',['小']*15+['大']*5,'大'),('break',['小']*15+['大']*4+['小'],'小'),('single',['大','小']*10,'大'),('double',['大','大','小','小']*5,'大')]:
   s=rule(kind);m,why=detect(rows(values),s);self.assertEqual(m['direction'],want);self.assertEqual(m['kind'],kind)
   next(r for r in s['pattern_rules'] if r['enabled'])['action']='reverse'
   direction,m,why=signal(rows(values),s,{});self.assertNotEqual(direction,want)
 def test_old_dragon_and_gap_do_not_trigger(self):
  s=rule('long');h=rows(['大']*12+['小','大','小','大','小','大','小','大']);self.assertIsNone(detect(h,s)[0])
  h=rows(['大']*20);h[10]['id']+=100;self.assertIsNone(detect(h,s)[0])
  h=rows(['大']*20);h[10]['verification']='unverified';self.assertIsNone(detect(h,s)[0])
 def test_priority_warning_confirmation_and_combo(self):
  s=rule('break',pattern_confirmation=2);h=rows(['小']*14+['大']*4+['小']*2);self.assertIsNotNone(detect(h,s)[0])
  s=rule('long','combo');h=rows(['小单']*15+['大双']*5);s['pattern_rules'][1]['action']='reverse';self.assertEqual(signal(h,s,{})[0],'小单')
  s['pattern_rules'][1]['action']='warn';self.assertIsNone(signal(h,s,{})[0])
 def test_max_bets_waits_for_warning_exit_and_cooldown(self):
  s=rule('long',pattern_max_bets=1,pattern_cooldown=2);state={};h=rows(['大']*20)
  self.assertEqual(signal(h,s,state)[0],'大');settled(state,s,'loss',1,120);self.assertIsNone(signal(rows(['大']*21),s,state)[0]);self.assertIsNone(signal(rows(['大']*22),s,state)[0]);self.assertIsNone(signal(rows(['大']*25),s,state)[0])
  self.assertIsNone(signal(rows(['大']*25+['小']),s,state)[0]);self.assertEqual(signal(rows(['大']*25+['小']*4),s,state)[0],'小')
 def test_validation_and_refunds(self):
  s=defaults(DEFAULT);self.assertEqual(validate(DEFAULT,s),s)
  for updates in ({'lookback':19},{'pattern_max_bets':0},{'pattern_confirmation':4},{'stake_mode':'multiply'}):
   with self.assertRaises(ValueError):validate(DEFAULT,{**s,**updates})
  s=rule('long',pattern_win_stop=True);state={};signal(rows(['大']*20),s,state);settled(state,s,'refund',1,120);self.assertTrue(state['pattern_active']);settled(state,s,'win',2,121);self.assertIsNone(state['pattern_active'])
 def test_replay_no_future_and_breakdown(self):
  s=rule('long',pattern_max_bets=1000);snapshot={'kind':'pattern_alert','settings':s,'odds':DEFAULT['odds']};h=rows(['大']*25+['小']*25+['大']*25)
  result,a=replay(h,snapshot);changed=copy.deepcopy(h);changed[30].update(total=16,size='大',parity='双');_,b=replay(changed,snapshot)
  self.assertEqual([x for x in a if x['target_draw']<130],[x for x in b if x['target_draw']<130]);self.assertEqual(next(x for x in a if x['target_draw']==130)['direction'],next(x for x in b if x['target_draw']==130)['direction'])
  self.assertTrue(result['pattern_breakdown']);self.assertEqual(sum(x['bets'] for x in result['pattern_breakdown'].values()),result['bets']);self.assertTrue(all(x['cutoff_draw']<x['target_draw'] for x in a))

class PatternLiveTests(unittest.TestCase):
 def setUp(self):
  import test_follow_strategy as f
  self.fixture=f.FollowTests();self.fixture.setUp();self.s=self.fixture.s
 def tearDown(self):self.fixture.tearDown()
 def test_save_live_settlement_idempotence_and_backtest(self):
  from pc28.custom_strategy import save,tick
  from pc28.strategies import control,catalog
  s=rule('long',pattern_max_bets=1);key=save(self.s,{'name':'形态预警测试','settings':s})['id'];self.assertFalse(self.s.db.query('SELECT enabled FROM custom_strategies WHERE id=?',(key,))[0]['enabled']);control(self.s,{'id':key,'enabled':True})
  tick(self.s.db,self.s.cfg,self.fixture.now);tick(self.s.db,self.s.cfg,self.fixture.now)
  orders=self.s.db.query('SELECT * FROM custom_orders WHERE strategy=?',(key,));self.assertEqual(len(orders),1);self.assertEqual(orders[0]['direction'],'大');self.assertEqual(json.loads(orders[0]['strategy_json'])['evidence'][0]['pattern']['kind'],'long')
  import test_follow_strategy as f
  self.s.db.import_records([{'id':136,'time':(self.fixture.now+timedelta(seconds=210)).isoformat(),'numbers':f.BIG}],'test');self.fixture.received(self.fixture.now+timedelta(seconds=211));tick(self.s.db,self.s.cfg,self.fixture.now+timedelta(seconds=211));self.assertEqual(len(self.s.db.query('SELECT * FROM custom_orders WHERE strategy=?',(key,))),1)
  prepared=prepare(self.s,{'strategy_id':key,'range_mode':'count','periods':30});result=execute(self.s,prepared);self.assertEqual(result['strategy']['kind'],'pattern_alert');self.assertEqual(result['bets'],1);self.assertEqual(next(r for r in catalog(self.s.db,self.s.cfg)['strategies'] if r['id']==key)['editor_type'],'pattern_alert')

class PatternHTTPTests(unittest.TestCase):
 def setUp(self):
  import test_auth
  self.f=test_auth.AuthTests();self.f.setUp();self.f.setup()
 def tearDown(self):self.f.tearDown()
 def test_defaults_create_edit_and_backtest_metadata(self):
  status,html=self.f.admin.call('/admin');self.assertEqual(status,200)
  self.assertEqual(html.count('id="strategy-add-pattern-alert"'),1)
  self.assertIn('新增20期形态预警策略',html)
  status,s=self.f.admin.call('/api/strategy-defaults?kind=pattern_alert');self.assertEqual(status,200);self.assertEqual(s['lookback'],20)
  status,d=self.f.admin.call('/api/strategy-save',{'name':'形态预警HTTP测试','settings':s});self.assertEqual(status,200);key=d['id']
  status,d=self.f.admin.call('/api/strategies?compact=1');self.assertEqual(status,200);row=next(r for r in d['strategies'] if r['id']==key);self.assertEqual(row['editor_type'],'pattern_alert');self.assertFalse(row['enabled'])
  s['axis']='combo';status,d=self.f.admin.call('/api/strategy-save',{'id':key,'name':'组合形态','settings':s});self.assertEqual(status,200)
  status,d=self.f.admin.call('/api/history-backtests');self.assertEqual(status,200);self.assertEqual(next(r for r in d['strategies'] if r['id']==key)['kind'],'pattern_alert')
