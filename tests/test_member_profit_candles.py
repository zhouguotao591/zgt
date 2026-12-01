import sqlite3
import unittest
from datetime import datetime

from pc28.member_center import profit_candles


class ProfitCandlesTests(unittest.TestCase):
    def test_ohlc_boundaries_gaps_and_member_isolation(self):
        with sqlite3.connect(':memory:') as c:
            c.row_factory = sqlite3.Row
            c.execute('CREATE TABLE member_robot_orders(user_id, draw_time, settled_pnl, settled_stake)')
            c.executemany('INSERT INTO member_robot_orders VALUES(?,?,?,?)', [
                (1,'2026-11-30T23:00:00+08:00',100,100),
                (1,'2026-12-01T00:00:00+08:00',300,100),
                (1,'2026-12-01T00:10:00+08:00',-500,100),
                (1,'2026-12-01T00:20:00+08:00',100,100),
                (1,'2026-12-01T04:00:00+08:00',200,100),
                (2,'2026-12-01T00:00:00+08:00',99999,100),
                (1,'2026-12-01T01:00:00+08:00',99999,0),
                (1,'2026-12-02T00:00:00+08:00',99999,100),
            ])
            now = datetime.fromisoformat('2026-12-01T04:30:00+08:00')
            for interval in ('1h','4h','1d'):
                data = profit_candles(c,1,{'interval':interval},now)
                self.assertEqual(len(data['candles']),120)
                self.assertEqual(data['candles'][-1]['close'],200)
                self.assertFalse(data['candles'][-1]['complete'])
            hourly = profit_candles(c,1,{'interval':'1h'},now)['candles']
            self.assertEqual([hourly[-5][k] for k in ('open','high','low','close')],[100,400,-100,0])
            self.assertEqual(hourly[-4]['draws'],0)
            daily = profit_candles(c,1,{'interval':'1d'},now)['candles'][-1]
            self.assertEqual(daily['time'],'2026-11-30T16:00:00+00:00')
            self.assertFalse(profit_candles(c,3,{},now)['has_data'])
            with self.assertRaises(ValueError):
                profit_candles(c,1,{'interval':'2h'},now)
