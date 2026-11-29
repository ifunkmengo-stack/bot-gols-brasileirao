import copy
import unittest
from unittest.mock import patch

import recibos
import test_recibos_conexao


class CanalCompartilhado(unittest.TestCase):
    def setUp(self):
        self.row = dict(kind="goals", anchor=434, attempted_at=1406, text="Gol do Vitória 1 x 1!")
        self.known = {434:"Gol do Santos 0 x 1"}
        self.now = 1878
        self.channel = "arena"
        self.chat = -10077
        self.history = "s/arena?after=433"
        self.latest = "s/arena"
        self.center = "s/arena/434"
        self.paths = {}
        for path in (self.history, self.latest, self.center):
            page = recibos.ChannelPage("arena")
            for mid, text, stamp in ((434, self.known[434],367), (451, "Outro bot: defesa",1290),
                                     (452,"Outro bot: defesa",1293), (453, "Outro bot: gol anterior do Santos",1675)):
                page.posts[mid] = text, stamp
                page.peers[mid] = 77
            self.paths[path] = page
        self.missing = recibos.ChannelPage("arena")
        self.missing.errors.append("Post not found")
        self.paths["arena/435?embed=1"] = self.paths["arena/454?embed=1"] = self.missing

    def read(self, path, channel):
        item = self.paths[path]
        if isinstance(item, Exception):
            raise item
        return item, self.now

    def check(self):
        return recibos.public_evidence(self.channel, self.chat, self.row, self.known, self.read)

    def test_two_verified_views_enclose_complete_window_without_other_bot_database(self):
        del self.paths[self.center].posts[453]
        self.assertEqual(self.check(), ("absent", None))

    def test_only_acknowledged_interleaved_posts_prove_absence(self):
        for path in (self.history, self.latest, self.center):
            page = self.paths[path]
            page.posts[452] = ("cartão amarelo", 1410)
        self.assertIsNone(self.check())
        self.known[452] = "cartão amarelo"
        self.assertEqual(self.check(), ("absent", None))
        self.paths[self.latest].posts[452] = ("legenda diferente", 1410)
        self.assertIsNone(self.check())

    def test_partial_views_edits_wrong_peer_in_window_wrong_date_or_delayed_matching_caption(self):
        original = copy.deepcopy(self.paths)
        for error in ("one_view","wrong_peer","missing_id","early_right","late_left","edit","in_window",
                      "delayed_match","post_in_future","missing_anchor","different_text","null_time"):
            with self.subTest(error=error):
                self.paths = copy.deepcopy(original)
                for key in (self.latest, self.history, self.center):
                    page = self.paths[key]
                    if error=="one_view" and key!=self.latest: del page.posts[452]
                    if error=="wrong_peer" and key==self.latest: page.peers[453]=88
                    if error=="missing_id":
                        page.posts[454] = page.posts.pop(453)
                        page.peers[454]=77
                    if error=="early_right":page.posts[453]=("Outro bot: gol",1451)
                    if error=="late_left":page.posts[452]=("Outro bot: defesa",1404)
                    if error=="edit" and key==self.latest:page.posts[452]=("edited",1293)
                    if error=="in_window":page.posts[451]=("publicada na janela",1407)
                    if error=="delayed_match":
                        page.posts[454]=(self.row["text"],1800)
                        page.peers[454]=77
                    if error=="post_in_future":page.posts[453]=("outro",2000)
                    if error=="missing_anchor":page.posts[434]=("incompatível",367)
                    if error=="different_text" and key==self.latest:page.posts[453]=("diferente",1675)
                    if error=="null_time":page.posts[453]=("outro",None)
                self.assertIsNone(self.check())

    def test_boundary_beyond_anchor_page_is_checked_by_its_own_centered_listing(self):
        for key in (self.history,self.center):
            del self.paths[key].posts[453]
        self.paths["s/arena/453"] = copy.deepcopy(self.paths[self.latest])
        self.assertEqual(self.check(), ("absent", None))
        del self.paths["s/arena/453"].peers[453]
        self.assertIsNone(self.check())

    def test_fallback_can_reveal_an_out_of_window_receipt_or_a_more_recent_tail(self):
        for key in (self.history,self.center):
            del self.paths[key].posts[453]
        extra = copy.deepcopy(self.paths[self.latest])
        extra.posts[454] = (self.row["text"],1800)
        extra.peers[454] = 77
        self.paths["s/arena/453"] = extra
        self.assertIsNone(self.check())
        self.row["attempted_at"] = 1807
        extra.posts[454] = ("Outro post",1810)
        self.assertIsNone(self.check())

    def test_exact_receipt_still_wins_and_incidents_do_not_gain_new_retry(self):
        self.paths[self.latest].posts[453]=(self.row["text"],1407)
        self.assertEqual(self.check(), ("found",453,1407))
        self.paths[self.latest].posts[453]=self.paths[self.history].posts[453]
        self.row["kind"]="incidents"
        self.assertIsNone(self.check())

    def test_tail_after_other_bot_needs_verified_latest_view_and_missing_successor(self):
        self.row["attempted_at"] = 1807
        self.assertEqual(self.check(), ("tail",(453,self.now,self.now)))
        self.missing.errors=[]
        self.assertIsNone(self.check())
        self.missing.errors=["Post not found"]
        self.paths[self.latest].peers[453] = 88
        self.assertIsNone(self.check())
        self.paths[self.latest].peers[453] = 77
        self.known[454]="entrega posterior já vinculada"
        self.assertIsNone(self.check())

    def test_tail_needs_second_fresh_observation_before_rearming(self):
        # Exercise the existing persisted retry state with the multi-publisher evidence.
        fixture = test_recibos_conexao.RetryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.row["attempted_at"] = 1807
        proof = self.check()
        fixture.db.execute("UPDATE send_attempts SET attempted_at=1807 WHERE kind='goals'")
        recibos.remember(fixture.db,"goals",3,"gol")
        fixture.db.commit()
        with patch.object(recibos,"public_evidence",return_value=proof):
            self.assertFalse(fixture.check(self.now))
        self.now += recibos.TAIL_INTERVAL + 1
        with patch.object(recibos,"public_evidence",return_value=self.check()):
            self.assertTrue(fixture.check(self.now))
        self.assertEqual(tuple(fixture.db.execute("SELECT msg,uncertain FROM goals WHERE id=3").fetchone()), (None,0))
