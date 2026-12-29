import unittest
from datetime import datetime, timedelta, timezone

import numpy as np

from pc28.config import DEFAULT
from pc28.strategy_rotation import assessments, metrics, select_orders, shadow, STAKE


class RotationTests(unittest.TestCase):
    def test_watch_rebases_charts_and_excludes_pending_draw(self):
        from pc28.pattern_watch import monitor
        rows = self.rows(900)
        times = self.shadow_inputs(rows)[0]
        planned = times[-1]+timedelta(seconds=210)
        base = np.zeros((len(rows)+1,6),dtype=bool)
        base[700:710,0] = True
        base[-1,3] = True
        def watch(first,focus,interval='1h',pause=''):
            return monitor(rows,DEFAULT['odds'],{},times[first],planned,pause,interval,focus,'release',base=base)
        past = watch(500,'大')
        later = watch(650,'大','5p')
        self.assertEqual(past['first'],501)
        self.assertEqual(later['first'],651)
        self.assertEqual(past['next'],901)
        self.assertEqual(later['candles'][0]['open'],0)
        self.assertEqual(later['candles'][-1]['close'],later['cards'][0]['current'])
        self.assertEqual(sum(b['orders'] for b in later['candles']),250)
        shift = past['cards'][0]['current']-later['cards'][0]['current']
        for key in ('support','resistance','breakout','closed'):
            self.assertAlmostEqual(past['cards'][0]['levels'][key]-later['cards'][0]['levels'][key],shift)
        portfolio = watch(500,'portfolio')
        self.assertEqual(portfolio['candles'][-1]['close'],portfolio['overall']['net'])
        self.assertEqual(portfolio['overall']['orders'],10)
        self.assertEqual(portfolio['axes'],[[],['单']])
        self.assertEqual(portfolio['cards'][3]['entry'],portfolio['cards'][3]['current'])
        self.assertEqual(portfolio['cards'][0]['exit_amount'],0)
        best = monitor(rows,DEFAULT['odds'],{},times[500],planned,'','1h','portfolio',base=base)
        self.assertEqual(best['mode'],'best')
        self.assertEqual(best['cards'][3]['exit_score'],-10)
        self.assertEqual(best['axes'],[[],[]])
        stopped = watch(500,'portfolio',pause='等待核验')
        self.assertEqual(stopped['axes'],[[],[]])
        self.assertTrue(all(c['status']=='暂停' for c in stopped['cards']))
        rows[-10]['id'] += 1000
        reset = watch(500,'大')
        self.assertIsNone(reset['cards'][0]['levels'])

    def test_four_hour_close_does_not_include_target_or_cross_gap(self):
        from pc28.strategy_rotation import closed_bars
        rows = self.rows(210)
        times, segments, pnl, eligible = self.shadow_inputs(rows)
        bars, mapping = closed_bars(rows, times, segments, pnl, eligible, '4h')
        self.assertEqual(mapping[68], -1)
        self.assertEqual(mapping[69], 0)
        np.testing.assert_array_equal(bars[0]['close'], pnl[:69].sum(axis=0)/100)
        self.assertEqual(mapping[137], 0)
        self.assertEqual(mapping[138], 1)
        segments[100:] = 1
        _, mapping = closed_bars(rows, times, segments, pnl, eligible, '4h')
        self.assertTrue((mapping[100:206] == -1).all())

    def test_dual_filter_disagreement_and_immediate_exit(self):
        from pc28.dual_cycle import filters
        hour = np.zeros((7, 2, 6))
        four = np.zeros_like(hour)
        hour[2] = 60
        hour[3] = 1
        four[:3] = 1
        four[2] = 55
        four[2, :, 1] = 49
        four[1, :, 2] = 0
        four[5, :, 2] = 1
        hour[5, 1, 0] = 1
        four[2, :, 3] = np.nan
        modes = filters(hour, four)
        self.assertTrue(modes['strict'].entry[0, 0])
        self.assertFalse(modes['strict'].entry[0, 1])
        self.assertTrue(modes['weight10'].entry[0, 1])
        self.assertEqual(modes['weight25'].bonus[0, 1], -25)
        for name in ('strict','weight10','weight25'):
            self.assertTrue(modes[name].exit[1, 0])
            self.assertTrue(modes[name].exit[0, 2])
            self.assertTrue(modes[name].exit[0, 3])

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
