import unittest
import test_robot_streak_restart as fixture
from pc28 import robot_risk

class SessionLossTests(fixture.RobotStreakRestartTests):
    def test_session_limit_and_resume(self):
        uid,bid,aid=self.seed()
        with self.s.db.tx() as c:
            robot_risk.reset_streaks(c,bid)
            robot_risk.save(c,bid,{**self.policy,'session_loss_limit':200})
            self.add(c,uid,bid,3,102,-100)
            self.assertFalse(robot_risk.check(c,bid)['paused'])
            self.add(c,uid,bid,4,103,50)
            self.assertEqual(robot_risk.state(c,bid)['session_net'],-50)
            self.add(c,uid,bid,5,104,-150)
            self.assertEqual(robot_risk.check(c,bid)['paused'],'触及机器人单次最大亏损')
            resumed=robot_risk.resume(c,bid,False)
            self.assertEqual(resumed['session_net'],0)
            self.assertEqual(resumed['net'],-400)
            self.assertFalse(robot_risk.check(c,bid)['paused'])

    def test_disable_reenable_and_save(self):
        uid,bid,aid=self.seed()
        with self.s.db.tx() as c:
            robot_risk.save(c,bid,{**self.policy,'session_loss_limit':1000})
            self.assertEqual(robot_risk.state(c,bid)['session_net'],-200)
            robot_risk.save(c,bid,{**self.policy,'session_loss_limit':1000})
            self.assertEqual(robot_risk.state(c,bid)['session_net'],-200)
        self.change(aid,bid,'bot-control',False)
        self.change(aid,bid,'bot-control',True)
        with self.s.db.tx() as c:
            self.assertEqual(robot_risk.state(c,bid)['session_net'],0)
            self.add(c,uid,bid,3,102,-100)
            self.assertEqual(robot_risk.state(c,bid)['session_net'],-100)

if __name__=='__main__':unittest.main()
