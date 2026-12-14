import unittest
from pc28.indicator_filters import values,validate,compare
from pc28.config import DEFAULT
from test_pattern_alert import rows,rule

class IndicatorTests(unittest.TestCase):
    def test_values_and_no_future(self):
        e,r=values([1,2,3,4,5],3,2)
        self.assertEqual(e,[None,None,2,3,4]);self.assertEqual(r,[None,None,100,100,100])
        self.assertEqual(values([1,2,3,100],3,2)[0][:3],e[:3])
        self.assertEqual(values([5]*6,3,2)[1][-1],50)
        with self.assertRaises(ValueError):validate({'rsi_min':80,'rsi_max':70})
        with self.assertRaises(ValueError):validate({'ema_period':1})

    def test_comparison_continues_shadow_source(self):
        h=rows((['大']*8+['小']*5)*100)
        snap={'kind':'pattern_alert','settings':rule('long'),'odds':DEFAULT['odds']}
        c=compare(h,snap,{'ema_period':3,'rsi_period':2})
        self.assertEqual(set(c['results']),{'baseline','ema','rsi','combined'})
        self.assertTrue(c['candles'])
        self.assertLessEqual(c['results']['combined']['bets'],c['results']['ema']['bets'])
        self.assertLessEqual(c['results']['combined']['bets'],c['results']['rsi']['bets'])
