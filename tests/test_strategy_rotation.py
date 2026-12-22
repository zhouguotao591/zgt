import unittest
from datetime import datetime, timedelta, timezone

import numpy as np

from pc28.config import DEFAULT
from pc28.strategy_rotation import assessments, metrics, select_orders, shadow, STAKE


class RotationTests(unittest.TestCase):
    def rows(self, count):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        return [dict(id=i+1, draw_utc=(start+timedelta(seconds=210*i)).isoformat(),
                     size='小' if i%2==0 else '大',
                     parity='双' if i%2==0 else '单',
                     total=6 if i%2==0 else 17) for i in range(count)]

    def test_fixed_amount_and_follow_warmup(self):
        rows=self.rows(4)
        rows[2]['id']+=10
        rows[3]['id']+=10
        _,_,pnl,hits,eligible=shadow(rows,DEFAULT['odds'])
        self.assertEqual(pnl[:,0].tolist(),[-STAKE,STAKE,-STAKE,STAKE])
        self.assertEqual(eligible[:,2].tolist(),[False,True,False,True])
        self.assertEqual(metrics(pnl,hits,eligible,0,4)['orders'],20)

    def test_closed_bar_features_do_not_use_target_result(self):
        rows=self.rows(1400)
        settings=dict(lookback=10,fast=5,slow=20,rsi_period=14)
        full=assessments(rows,*self.shadow_inputs(rows),settings)
        cut=1101
        prefix=rows[:cut+1]
        prefix[-1]={**prefix[-1],'size':'小','total':6,'parity':'双'}
        part=assessments(prefix,*self.shadow_inputs(prefix),settings)
        for a,b in zip(full,part):
            np.testing.assert_allclose(a[cut],b[cut],equal_nan=True)

    def shadow_inputs(self, rows):
        times,segments,pnl,_,eligible=shadow(rows,DEFAULT['odds'])
        return times,segments,pnl,eligible

    def test_confirmation_one_per_dimension_and_immediate_exit(self):
        scores=np.full((5,6),80)
        allowed=np.ones_like(scores,dtype=bool)
        exits=np.zeros_like(allowed)
        eligible=np.ones_like(allowed)
        exits[3,0]=True
        index=np.array([0,0,1,1,2])
        mask,_=select_orders(scores,allowed,exits,index,eligible,dict(confirm=2,margin=5),0,5)
        self.assertFalse(mask[:2].any())
        self.assertEqual(np.flatnonzero(mask[2]).tolist(),[0,3])
        self.assertEqual(np.flatnonzero(mask[3]).tolist(),[3])
        self.assertTrue((mask[:,:3].sum(axis=1)<=1).all())
        self.assertTrue((mask[:,3:].sum(axis=1)<=1).all())

    def test_expanded_rotation_obeys_hold_and_cooldown(self):
        from pc28.rotation_search import simulate
        scores=np.full((12,6),80)
        allowed=np.ones_like(scores,dtype=bool)
        exits=np.zeros_like(allowed)
        eligible=np.ones_like(allowed)
        index=np.repeat(np.arange(6),2)
        scores[2:,1]=95
        settings=dict(confirm=1,margin=5,min_hold=2,max_hold=3,cooldown=2)
        mask,switches=simulate(scores,allowed,exits,index,eligible,settings,0,12)
        self.assertEqual(np.flatnonzero(mask[0]).tolist(),[0,3])
        self.assertEqual(np.flatnonzero(mask[2]).tolist(),[0,3])
        self.assertEqual(np.flatnonzero(mask[4]).tolist(),[1,3])
        self.assertFalse(mask[6:10,3:].any())
        self.assertEqual(switches,1)
        self.assertTrue((mask[:,:3].sum(axis=1)<=1).all())
        self.assertTrue((mask[:,3:].sum(axis=1)<=1).all())

    def test_recent_edge_uses_only_prior_draws_and_resets_on_gap(self):
        from pc28.rotation_search import rolling_edge
        pnl=np.ones((12,6),dtype=int)*STAKE
        eligible=np.ones_like(pnl,dtype=bool)
        segments=np.array([0]*6+[1]*6)
        pnl[4]=-STAKE
        edge=rolling_edge(pnl,eligible,segments,4)
        self.assertTrue(np.isnan(edge[:4]).all())
        np.testing.assert_allclose(edge[4],1)
        np.testing.assert_allclose(edge[5],.5)
        self.assertTrue(np.isnan(edge[6:10]).all())
        np.testing.assert_allclose(edge[10],1)
