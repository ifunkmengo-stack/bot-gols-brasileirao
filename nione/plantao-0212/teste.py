import json, unittest
from unittest.mock import Mock, patch
import plantao as p
class Recovery(unittest.TestCase):
    def setUp(self):
        self.db=p.connect(":memory:")
        self.agenda=json.loads((p.BASE/"agenda.json").read_text());p.setup(self.db,self.agenda)
        self.selected=self.agenda["fixtures"][0]
        self.t=int(p.stamp(self.selected["kickoffUtc"]))+200
        self.f=dict(id=self.selected["id"],matchStatus="LIVE",homeTeamScore=1,awayTeamScore=0,_stamp=self.t)
        self.net=Mock();self.net.telegram.return_value={"message_id":760}
    def test_send_then_enrich_and_restart(self):
        p.ingest(self.db,self.f,self.t-300);p.deliver(self.db,self.net);self.net.telegram.assert_not_called()
        p.ingest(self.db,self.f,self.t);p.deliver(self.db,self.net)
        self.assertIn("Autor a confirmar",self.net.telegram.call_args.kwargs["text"])
        f=dict(self.f,events=[dict(type="GOAL",score="1 - 0",homeScorer="H. Kane",homeScorerId="1",homeAssist="J. Silva",homeAssistId="2")],
               lineups=[dict(playerKey="1",lineupPlayer="Harry Kane"),dict(playerKey="2",lineupPlayer="João Silva")])
        p.ingest(self.db,f,self.t);p.deliver(self.db,self.net)
        self.assertIn("Harry Kane 🥾 João Silva",self.net.telegram.call_args.kwargs["text"])
        self.assertEqual(self.net.telegram.call_args.kwargs["message_id"],760)
        p.setup(self.db,self.agenda);p.deliver(self.db,self.net)
        self.assertEqual([c.args[0] for c in self.net.telegram.call_args_list],["sendMessage","editMessageText"])
        p.ingest(self.db,dict(self.f,homeTeamScore=0,_stamp=self.t+1),self.t+1);p.deliver(self.db,self.net)
        self.assertIn("GOL ANULADO",self.net.telegram.call_args.kwargs["text"])
    def test_ambiguous_send_checks_channel(self):
        p.ingest(self.db,self.f,self.t)
        self.net.telegram.side_effect=p.Remote(503)
        p.deliver(self.db,self.net)
        self.db.execute("update goals set retry=0")
        with patch.object(p,"public_result",return_value=761) as verify:p.deliver(self.db,self.net);verify.assert_called_once()
        self.assertEqual(self.db.execute("select msg from goals").fetchone()[0],761)
        self.assertEqual(self.net.telegram.call_count,1)
    def test_every_fixture(self):
        for f in self.agenda["fixtures"]:
            p.ingest(self.db,dict(self.f,id=f["id"]),int(p.stamp(f["kickoffUtc"]))+10)
        p.deliver(self.db,self.net)
        self.assertEqual(self.net.telegram.call_count,24)
if __name__=="__main__":unittest.main()
