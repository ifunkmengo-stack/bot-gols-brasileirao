import unittest

import recibos
try:
    import bot
except ModuleNotFoundError:
    bot = None


@unittest.skipUnless(bot, "Teste da imagem com o formatador de gols")
class LegendaGol(unittest.TestCase):
    def test_legenda_e_atualizacao_de_assistencia(self):
        row = dict(league=next(k for k,v in bot.LEAGUES.items() if v["title"]=="Brasileirão Série A"),
                   side="away", home="Atlético-MG", away="Vasco da Gama", h=0, a=1,
                   hflag="🇧🇷", aflag="🇧🇷", scorer="Bruno Duarte", scorer_id=None,
                   assist=None, assist_id=None, correction=None, cancelled=False, sent=None)
        expected = ("🚨 GOL DO VASCO!\n🇧🇷 Atlético-MG 0x1 Vasco 🇧🇷\n"
                    "⚽ Bruno Duarte | 👟 -\n🏆 Brasileirão Série A | 📸 Reprodução")
        self.assertEqual(bot.caption(row), expected)
        self.assertEqual(recibos.public_goal(expected), ("vasco","atletico mg",0,1,"vasco"))
        row.update(assist="Lucas Silva", sent=expected)
        self.assertEqual(bot.caption(row), expected.replace("👟 -", "👟 Lucas Silva"))
