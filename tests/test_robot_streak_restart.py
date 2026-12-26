"""Restart counts at re-enable, including delayed settlement of older orders."""
import unittest
from pc28 import robot_risk
from pc28.member_orders import entry
import test_merged_robot_risk as fixture


class RobotStreakRestartTests(unittest.TestCase):
    setUp=fixture.MergedRobotRiskTests.setUp
    tearDown=fixture.MergedRobotRiskTests.tearDown
    member=fixture.MergedRobotRiskTests.member
    body=fixture.MergedRobotRiskTests.body
    create=fixture.MergedRobotRiskTests.create
    context=fixture.MergedRobotRiskTests.context
    order=fixture.MergedRobotRiskTests.order
    add=fixture.MergedRobotRiskTests.add
    policy=fixture.MergedRobotRiskTests.policy

    def seed(self):
        uid,bid=self.context()
        with self.s.db.tx() as c:
            robot_risk.save(c,bid,{**self.policy,'loss_streak_limit':3,'merged_loss_limit':3})
            self.add(c,uid,bid,1,100,-100)
            self.add(c,uid,bid,2,101,-100)
            risk=robot_risk.state(c,bid)
            self.assertEqual((risk['loss_streak'],risk['merged_loss_streak']),(2,2))
        return uid,bid,self.s.db.query('SELECT account_id FROM robot_bots WHERE id=?',(bid,))[0]['account_id']

    def change(self,aid,bid,kind,enabled):
        a=self.r.account_detail(aid);b=next(b for b in a['bots'] if b['id']==bid)
        body={'id':aid,'version':a['version'],'enabled':enabled}
        if kind=='bot-control':body.update(bot_id=bid,bot_version=b['version'])
        elif kind=='bot-save':body['bot']={**b,'enabled':enabled}
        if kind=='account-save':self.r.account_save({**a,**body},None,'')
        else:self.r.account_action(kind,body,None,'')

    def check_restart(self,kind):
        uid,bid,aid=self.seed()
        self.change(aid,bid,kind,False)
        self.change(aid,bid,kind,True)
        with self.s.db.tx() as c:
            restored=robot_risk.state(c,bid)
            self.assertEqual((restored['loss_streak'],restored['merged_loss_streak']),(0,0))
            self.assertEqual(restored['net'],-200)
            self.assertEqual((restored['profit_net'],restored['peak']),(0,0))
            self.add(c,uid,bid,3,102,-100)
            risk=robot_risk.check(c,bid)
            self.assertEqual((risk['loss_streak'],risk['merged_loss_streak']),(1,1))
            self.assertFalse(risk['paused'])
        # Saving an already-enabled robot/account must not reset a running streak.
        self.change(aid,bid,kind,True)
        with self.s.db.tx() as c:
            self.assertEqual(robot_risk.state(c,bid)['loss_streak'],1)
            self.assertEqual(robot_risk.state(c,bid)['profit_net'],-100)

    def test_bot_control_restart(self):self.check_restart('bot-control')
    def test_account_control_restart(self):self.check_restart('account-control')
    def test_bot_editor_restart(self):self.check_restart('bot-save')
    def test_account_editor_restart(self):self.check_restart('account-save')

    def test_manual_resume_excludes_old_pending_settlement(self):
        uid,bid,aid=self.seed()
        with self.s.db.tx() as c:
            self.add(c,uid,bid,3,102,None)
            c.execute("UPDATE robot_risk SET paused='test' WHERE bot_id=?",(bid,))
            restored=robot_risk.resume(c,bid,False)
            self.assertEqual((restored['loss_streak'],restored['merged_loss_streak']),(0,0))
            self.assertEqual(restored['pending'],100)
            c.execute("UPDATE member_orders SET status='settled',outcome='loss',pnl=-100 WHERE id=3")
            entry(c,uid,'settle',0,order_id=3)
            self.assertEqual(robot_risk.state(c,bid)['loss_streak'],0)
            self.assertEqual(robot_risk.state(c,bid)['merged_loss_streak'],0)
            self.add(c,uid,bid,4,103,-100)
            self.assertEqual(robot_risk.check(c,bid)['loss_streak'],1)
            self.assertFalse(robot_risk.check(c,bid)['paused'])

    def test_timed_recovery_excludes_unsettled_old_order(self):
        uid,bid,aid=self.seed()
        with self.s.db.tx() as c:
            self.add(c,uid,bid,3,102,None)
            c.execute("UPDATE robot_risk SET paused='test',pause_until_draw=104 WHERE bot_id=?",(bid,))
            c.execute("INSERT INTO draws(id,source_time,numbers,first_seen,source,raw_hash) VALUES(104,'t','[]','t','test','test')")
            restored=robot_risk.check(c,bid)
            self.assertEqual((restored['loss_streak'],restored['merged_loss_streak']),(0,0))
            c.execute("UPDATE member_orders SET status='settled',outcome='loss',pnl=-100 WHERE id=3")
            entry(c,uid,'settle',0,order_id=3)
            self.assertEqual(robot_risk.check(c,bid)['loss_streak'],0)

    def test_reset_is_per_robot_and_keeps_money_limits(self):
        uid,bid,aid=self.seed()
        other=self.r.account_detail(aid)['bots'][1]['id']
        with self.s.db.tx() as c:
            robot_risk.save(c,other,self.policy)
            self.add(c,uid,other,3,102,-100)
        self.change(aid,bid,'bot-control',False)
        self.change(aid,bid,'bot-control',True)
        with self.s.db.tx() as c:
            self.assertEqual(robot_risk.state(c,other)['loss_streak'],1)
            self.assertEqual(robot_risk.state(c,other)['merged_loss_streak'],1)
            self.assertEqual(robot_risk.state(c,bid)['net'],-200)

    def test_old_delivery_materialized_after_restart_does_not_count(self):
        uid,bid,aid=self.seed()
        with self.s.db.tx() as c:
            c.execute("""INSERT INTO robot_outbox(id,event_id,name,event_time,created,request,message,status,bot_id,target_draw)
                VALUES(50,'before-restart','test',0,'t','{}','test','sent',?,102)""",(bid,))
        self.change(aid,bid,'bot-control',False)
        self.change(aid,bid,'bot-control',True)
        with self.s.db.tx() as c:
            self.add(c,uid,bid,3,102,-100)
            c.execute('UPDATE member_orders SET outbox_id=50 WHERE id=3')
            self.assertEqual(robot_risk.state(c,bid)['loss_streak'],0)
            self.assertEqual(robot_risk.state(c,bid)['merged_loss_streak'],0)
            self.assertEqual(robot_risk.state(c,bid)['profit_net'],0)
            self.add(c,uid,bid,4,103,-100)
            c.execute('UPDATE member_orders SET outbox_id=51 WHERE id=4')
            self.assertEqual(robot_risk.state(c,bid)['loss_streak'],1)
            self.assertEqual(robot_risk.state(c,bid)['merged_loss_streak'],1)
            self.assertEqual(robot_risk.state(c,bid)['profit_net'],-100)

    def test_reenable_restarts_trailing_profit_without_restoring_cash(self):
        uid,bid,aid=self.seed()
        policy={**self.policy,'calibration_amount':70000,'profit_target':1000,
                'trailing_bps':4000,'max_drawdown':900}
        with self.s.db.tx() as c:
            robot_risk.save(c,bid,policy)
            self.add(c,uid,bid,3,102,2000)
            self.add(c,uid,bid,4,103,None)
            risk=robot_risk.check(c,bid)
            self.assertEqual((risk['peak'],risk['floor'],risk['available']),(2000,1200,71900))
        self.change(aid,bid,'bot-control',False)
        self.change(aid,bid,'bot-control',True)
        with self.s.db.tx() as c:
            risk=robot_risk.check(c,bid)
            self.assertEqual((risk['profit_net'],risk['peak'],risk['available']),(0,0,71900))
            self.assertEqual((risk['risk_capital'],risk['floor']),(70000,-35000))
            c.execute("UPDATE member_orders SET status='settled',outcome='win',pnl=100 WHERE id=4")
            entry(c,uid,'settle',200,order_id=4)
            risk=robot_risk.check(c,bid)
            self.assertEqual((risk['profit_net'],risk['peak'],risk['available']),(0,0,72100))
            self.add(c,uid,bid,5,104,1000)
            risk=robot_risk.check(c,bid)
            self.assertEqual((risk['profit_net'],risk['peak'],risk['floor']),(1000,1000,600))
            self.assertIn('止损线',robot_risk.admit(c,bid,[{'id':901,'push_cents':401}]))
            self.add(c,uid,bid,6,105,-400)
            self.assertEqual(robot_risk.check(c,bid)['paused'],'触及移动止损线')

    def test_recalibration_restarts_peak_and_excludes_old_stake_return(self):
        uid,bid,aid=self.seed()
        with self.s.db.tx() as c:
            self.add(c,uid,bid,3,102,1500)
            self.add(c,uid,bid,4,103,None)
            robot_risk.save(c,bid,{**self.policy,'calibration_amount':60000,'profit_target':100})
            c.execute("UPDATE member_orders SET status='settled',outcome='win',pnl=100 WHERE id=4")
            entry(c,uid,'settle',200,order_id=4)
            risk=robot_risk.check(c,bid)
            self.assertEqual((risk['profit_net'],risk['peak'],risk['available']),(0,0,60200))
            self.assertEqual(risk['floor'],-30000)
            self.add(c,uid,bid,5,104,200)
            risk=robot_risk.save(c,bid,{**self.policy,'profit_target':100})
            self.assertEqual((risk['profit_net'],risk['peak'],risk['floor']),(200,200,100))

if __name__=='__main__':unittest.main()
