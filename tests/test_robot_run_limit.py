import unittest
from pc28 import robot_risk
import test_robot_streak_restart as fixture

class RunLimitTests(fixture.RobotStreakRestartTests):
    def test_unique_draw_limit_and_restart(self):
        uid,bid,aid=self.seed()
        with self.s.db.tx() as c:
            robot_risk.start_run(c,bid,2)
            def add(oid,draw,attempts):
                c.execute("INSERT INTO robot_outbox(id,event_id,name,event_time,created,request,message,status,bot_id,target_draw,attempts,push_cents) VALUES(?,?,'test',0,'t','{}','test','pending',?,?,?,100)",(oid,str(oid),bid,draw,attempts))
            add(10,100,1);add(11,100,1);add(12,101,1);add(13,102,0)
            self.assertEqual(robot_risk.run_state(c,bid)['used'],2)
            self.assertIn('期数',robot_risk.admit(c,bid,[{'id':13,'push_cents':100}]))
            self.assertEqual(robot_risk.admit(c,bid,[{'id':12,'push_cents':100}]),'')
            robot_risk.start_run(c,bid,1)
            self.assertEqual(robot_risk.run_state(c,bid)['used'],0)
            add(14,103,0)
            self.assertEqual(robot_risk.admit(c,bid,[{'id':14,'push_cents':100}]),'')
            add(15,104,0)
            self.assertIn('期数',robot_risk.admit(c,bid,[{'id':15,'push_cents':100}]))

if __name__=='__main__':unittest.main()

