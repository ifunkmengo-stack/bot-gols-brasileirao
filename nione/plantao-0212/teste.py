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

    def test_gol_contra_com_nome_da_escalacao(self):
        f=next(f for f in self.agenda["fixtures"] if f["homeTeamName"]=="Athletico-PR")
        now=int(p.stamp(f["kickoffUtc"]))+3600
        event=dict(type="GOAL",score="1 - 1",awayScorer="G. Benavidez (o.g.)",awayScorerId="42")
        update=dict(id=f["id"],matchStatus="LIVE",homeTeamScore=1,awayTeamScore=0)
        p.ingest(self.db,update,now)
        update["awayTeamScore"]=1
        p.ingest(self.db,update,now)
        p.deliver(self.db,self.net)
        update.update(events=[event],lineups=[dict(playerKey="42",lineupPlayer="Gastón Benavídez")])
        p.ingest(self.db,update,now)
        p.deliver(self.db,self.net)
        call=self.net.telegram.call_args
        self.assertEqual(call.args,("editMessageText",))
        self.assertEqual(call.kwargs["message_id"],760)
        self.assertEqual(call.kwargs["text"],"🇧🇷 GOL DO SÃO PAULO!\n⚽️ Gastón Benavídez (gol contra)\n"
                         "🇧🇷 Athletico-PR 1 x 1 São Paulo 🇧🇷\n🏆 Brasileirão Série A 📸 Reprodução\n\n"
                         "🇧🇷 Siga também o Arena Gols Brasil:\nhttps://whatsapp.com/channel/0029Vb6weGSCRs1mHOpiam1O")
if __name__=="__main__":unittest.main()
