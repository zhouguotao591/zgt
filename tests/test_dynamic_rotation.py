import unittest
from types import SimpleNamespace
from pathlib import Path
import tempfile
import time
from unittest.mock import patch
import numpy as np

from pc28.dynamic_rotation import DynamicResearch, adaptive, prefix_scores


class DynamicRotationTests(unittest.TestCase):
    def test_packaged_profile_is_used_for_first_research(self):
        from pc28.dynamic_rotation import PROFILE_NAME,load_release_profile
        source=Path(__file__).resolve().parents[1]
        release=load_release_profile(source)
        self.assertEqual(release['candidates'],1920)
        self.assertEqual(release['validation_status'],'research_only')
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            (root/'pc28').mkdir()
            (root/'pc28'/PROFILE_NAME).write_bytes((source/'pc28'/PROFILE_NAME).read_bytes())
            engine=DynamicResearch(SimpleNamespace(root=root,cfg={'odds':{}}))
            engine.inputs=lambda:[]
            with patch('pc28.dynamic_rotation.run',return_value={'policy_search':{}}) as mocked:
                engine.request({'action':'run'})
                deadline=time.monotonic()+5
                while engine.running and time.monotonic()<deadline:
                    time.sleep(.01)
                self.assertEqual(engine.page()['state']['status'],'done')
                kwargs=mocked.call_args.kwargs
                self.assertEqual(kwargs['fit_cutoff'],release['fit_cutoff'])
                self.assertEqual(kwargs['portfolio_rule'],release['portfolio_rule'])
                self.assertEqual(set(kwargs['locked']),{'大小','单双'})
                self.assertEqual(engine.page()['report']['profile_id'],release['profile_id'])

    def test_challenger_never_uses_future_and_waits_for_trial(self):
        count=450
        rows=[{'id':i+1} for i in range(count)]
        masks=np.zeros((2,count,6),dtype=bool)
        masks[0,:,[0,3]]=True
        masks[1,:,[1,4]]=True
        pnl=np.full((count,6),-10000)
        pnl[:,[0,3]]=10000
        hits=pnl>0
        settings={'warmup':100,'step':100,'trial_min':8}
        prefix=prefix_scores(pnl,hits,masks)
        dynamic,fixed,_,_,_,_=adaptive(prefix,masks,rows,settings)
        self.assertFalse(dynamic[:200].any())
        self.assertTrue(dynamic[200:300,0].all())
        self.assertTrue(fixed[100:,0].all())
        pnl[300:,[0,3]]=-10000
        changed=adaptive(prefix_scores(pnl,pnl>0,masks),masks,rows,settings)[0]
        np.testing.assert_array_equal(dynamic[:300],changed[:300])

    def test_persisted_auto_flag_and_invalid_request(self):
        with tempfile.TemporaryDirectory() as temp:
            service=SimpleNamespace(root=Path(temp))
            engine=DynamicResearch(service)
            self.assertFalse(engine.page()['auto'])
            engine.request({'action':'auto','enabled':False})
            self.assertFalse(DynamicResearch(service).page()['auto'])
            with self.assertRaises(ValueError):
                engine.request({'action':'auto','enabled':'true'})

    def test_expanded_pool_preserves_original_candidates(self):
        from pc28.dynamic_rotation import library,DEFAULT
        old=list(library({**DEFAULT,'structures':16}))
        previous=list(library({**DEFAULT,'structures':48}))
        v3=list(library({**DEFAULT,'structures':96}))
        v4=list(library({**DEFAULT,'structures':144}))
        v5=list(library({**DEFAULT,'structures':192}))
        expanded=list(library(DEFAULT))
        self.assertEqual(len(old),128)
        self.assertEqual(len(previous),384)
        self.assertEqual(len(v3),768)
        self.assertEqual(len(v4),1152)
        self.assertEqual(len(v5),1536)
        self.assertEqual(len(expanded),1920)
        self.assertEqual(expanded[:128],old)
        self.assertEqual(expanded[:384],previous)
        self.assertEqual(expanded[:768],v3)
        self.assertEqual(expanded[:1152],v4)
        self.assertEqual(expanded[:1536],v5)

    def test_policy_waits_for_shadow_trial_and_ignores_future(self):
        from pc28.dynamic_policy import RankCache,replay_axis
        count=450
        rows=[{'id':i+1} for i in range(count)]
        masks=np.zeros((2,count,6),dtype=bool)
        masks[0,:,[0,3]]=True
        masks[1,:,[1,4]]=True
        pnl=np.full((count,6),-10000);pnl[:,[0,3]]=10000
        policy={'step':100,'ranking':'balanced','quality':'balanced','trial_blocks':1,
                'trial_min':8,'trial_win':.5,'trial_margin':0,'rank_margin':0,
                'hold_blocks':1,'pause_window':500,'pause_roi':0}
        prefix=prefix_scores(pnl,pnl>0,masks)
        selected,*_=replay_axis(prefix,masks,rows,0,policy,100,RankCache(prefix))
        self.assertFalse(selected[:200].any())
        self.assertTrue(selected[200:300,0].all())
        pnl[300:,[0,3]]=-10000
        changed=prefix_scores(pnl,pnl>0,masks)
        revised,*_=replay_axis(changed,masks,rows,0,policy,100,RankCache(changed))
        np.testing.assert_array_equal(selected[:300],revised[:300])
        from pc28.dynamic_policy import optimize
        choices,axes,info=optimize(prefix,masks,rows,pnl,pnl>0,np.zeros_like(selected),100,
                                  policies=0,locked={'大小':policy,'单双':policy})
        self.assertEqual(info['mode'],'locked_forward')
        self.assertEqual(info['tested'],0)
        self.assertEqual(choices,[policy,policy])
        np.testing.assert_array_equal(axes[0][0],selected)

    def test_combined_window_metrics_use_order_weighted_hit_rate(self):
        from pc28.dynamic_policy import merge_results
        a={'orders':10,'wins':6,'net':200}
        b={'orders':30,'wins':15,'net':0}
        combined=merge_results([a],[b])[0]
        self.assertEqual(combined['orders'],40)
        self.assertEqual(combined['wins'],21)
        self.assertEqual(combined['net'],200)
        self.assertAlmostEqual(combined['win_rate'],.525)

    def test_cross_pair_finds_complementary_window_results(self):
        from pc28.dynamic_policy import best_cross_pair
        def item(name, wins):
            return {'name':name},[{'orders':100,'wins':w,'net':(w*2-100)*100} for w in wins]
        fixed=[{'net':0,'win_rate':.5}]*3
        prior=[{'net':1000,'win_rate':.525}]*3
        left=[item('A',[60,50,60]),item('B',[55,55,55])]
        right=[item('C',[50,62,51]),item('D',[53,53,53])]
        rank,l,r=best_cross_pair(left,right,fixed,prior)
        self.assertEqual(rank[0],3)
        self.assertEqual(rank[1],3)
        self.assertEqual((l['name'],r['name']),('A','C'))

    def test_meta_rotation_does_not_use_target_future_returns(self):
        from pc28.dynamic_regime import MetaRank,meta_replay
        count=400
        rows=[{'id':i+1} for i in range(count)]
        trajectories=np.zeros((2,count,6),dtype=bool)
        trajectories[0,:,0]=True;trajectories[1,:,1]=True
        totals=np.zeros((2,count,3),dtype=np.int32)
        totals[:,:,0]=1;totals[0,:,1]=1;totals[0,:,2]=10000;totals[1,:,2]=-10000
        sums=np.zeros((2,count+1,3),dtype=np.int32);sums[:,1:]=np.cumsum(totals,axis=1)
        rule={'step':50,'short':100,'long':200,'weight':.5,'metric':'roi','min_orders':5,
              'min_roi':0,'require_long':False,'pause_roi':-.05,'margin':0,'hold':0,
              'confirm':1,'trial_blocks':0,'trial_min':5}
        mask,*_=meta_replay(trajectories,sums,rows,0,rule,100,MetaRank(sums))
        self.assertTrue(mask[100:200,0].all())
        totals[:,200:,2]*=-1;totals[:,200:,1]=1-totals[:,200:,1]
        changed=np.zeros_like(sums);changed[:,1:]=np.cumsum(totals,axis=1)
        revised,*_=meta_replay(trajectories,changed,rows,0,rule,100,MetaRank(changed))
        np.testing.assert_array_equal(mask[:200],revised[:200])

    def test_meta_fallback_fills_only_idle_slots(self):
        from pc28.dynamic_regime import MetaRank,meta_replay
        count=300
        rows=[{'id':i+1} for i in range(count)]
        tracks=np.zeros((2,count,6),dtype=bool)
        tracks[0,:,0]=True
        tracks[1,::2,1]=True
        pnl=np.zeros((2,count,3),dtype=np.int32)
        pnl[0,:,0]=1;pnl[0,:,1]=1;pnl[0,:,2]=1000
        pnl[1,::2,0]=1;pnl[1,::2,1]=1;pnl[1,::2,2]=10000
        sums=np.zeros((2,count+1,3),dtype=np.int32);sums[:,1:]=np.cumsum(pnl,axis=1)
        rule={'step':50,'short':100,'long':200,'weight':1,'metric':'roi','min_orders':5,
              'min_roi':0,'require_long':False,'pause_roi':-.05,'margin':0,'hold':0,'confirm':1,
              'trial_blocks':0,'trial_min':5,'fallback':'reference','fill_idle':True}
        mask,*_=meta_replay(tracks,sums,rows,0,rule,100,MetaRank(sums))
        self.assertTrue((mask[100:].sum(axis=1)==1).all())
        self.assertTrue(mask[100,1] and mask[101,0])

    def test_portfolio_stop_pauses_only_after_realized_losses(self):
        from pc28.dynamic_regime import MetaRank,meta_replay
        count=300
        rows=[{'id':i+1} for i in range(count)]
        tracks=np.zeros((1,count,6),dtype=bool);tracks[0,:,0]=True
        pnl=np.zeros((count,6),dtype=int);pnl[:,0]=10000
        pnl[100:150,0]=-10000
        totals=np.zeros((1,count,3),dtype=np.int32);totals[0,:,0]=1
        totals[0,:,1]=(pnl[:,0]>0);totals[0,:,2]=pnl[:,0]
        sums=np.zeros((1,count+1,3),dtype=np.int32);sums[:,1:]=np.cumsum(totals,axis=1)
        rule={'step':50,'short':100,'long':200,'weight':.5,'metric':'roi','min_orders':5,
              'min_roi':0,'require_long':False,'pause_roi':-1,'margin':0,'hold':0,'confirm':1,
              'trial_blocks':0,'trial_min':5,'fallback':'reference','fill_idle':False,
              'portfolio_stop':300,'risk_cooldown':1}
        mask,*_=meta_replay(tracks,sums,rows,0,rule,100,MetaRank(sums),pnl)
        self.assertTrue(mask[100:150,0].all())
        self.assertFalse(mask[150:200].any())
        self.assertTrue(mask[200:250,0].all())

    def test_stability_ranking_requires_recent_and_overall_improvement(self):
        from pc28.dynamic_stability import rank_exact
        reference=[{'net':1000,'win_rate':.52,'max_drawdown':800}]*4
        candidate=[{'net':1200,'win_rate':.53,'max_drawdown':700}]*4
        self.assertEqual(rank_exact(candidate,reference)[0],1)
        candidate[-1]={'net':1200,'win_rate':.53,'max_drawdown':900}
        self.assertEqual(rank_exact(candidate,reference)[0],0)

    def test_combined_guard_pauses_after_realized_drawdown(self):
        from pc28.portfolio_guard import apply
        mask=np.zeros((120,6),dtype=bool);mask[:,0]=True;mask[:,3]=True
        pnl=np.zeros((120,6),dtype=int);pnl[:,0]=10000;pnl[:,3]=10000
        pnl[20:40,[0,3]]=-10000
        rule={'step':20,'threshold':500,'cooldown':1,'window':40,'mode':'pause',
              'recover_positive':False,'require_negative':False}
        selected,events=apply(mask,pnl,rule,0)
        self.assertTrue(selected[:40,0].all())
        self.assertFalse(selected[40:60].any())
        self.assertTrue(selected[60:80,0].all())
        self.assertEqual(events[0]['offset'],40)

    def test_sparse_trial_extension_uses_next_completed_block(self):
        from pc28.dynamic_policy import RankCache,replay_axis
        rows=[{'id':i+1} for i in range(450)]
        masks=np.zeros((2,len(rows),6),dtype=bool)
        masks[0,:100,0]=True
        masks[0,100:104,0]=True
        masks[0,200:220,0]=True
        masks[0,300:,0]=True
        pnl=np.full((len(rows),6),-10000);pnl[:,0]=10000
        prefix=prefix_scores(pnl,pnl>0,masks)
        policy={'step':100,'ranking':'balanced','quality':'balanced','trial_blocks':1,
                'trial_min':8,'trial_win':.5,'trial_margin':0,'rank_margin':0,
                'hold_blocks':1,'pause_window':0,'pause_roi':0,'trial_patience':1}
        selected,*_=replay_axis(prefix,masks,rows,0,policy,100,RankCache(prefix))
        self.assertFalse(selected[:300].any())
        self.assertTrue(selected[300:400,0].all())
