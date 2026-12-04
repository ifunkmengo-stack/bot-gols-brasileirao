import unittest
from legenda_canal import fase_partida, legenda


class LegendaCanalTests(unittest.TestCase):
    def test_gol_e_assistencia(self):
        row = dict(side="home", hflag="🇮🇹", aflag="🇮🇹", h=1, a=0)
        phase = fase_partida({"round": {"name": "Round of 16"}})
        def render(helper):
            return legenda(row, "Inter de Milão", "Genoa", "Benjamin Pavard", helper, "Coppa Italia", phase)
        expected = ("🇮🇹 GOL DO INTER!\n⚽️ Benjamin Pavard 🥾 Henrikh Mkhitaryan\n"
                    "🇮🇹 Inter 1 x 0 Genoa 🇮🇹\n🏆 Coppa Italia 📸 Reprodução\n\n"
                    "🇧🇷 Siga também o Arena Gols Brasil:\nhttps://whatsapp.com/channel/0029Vb6weGSCRs1mHOpiam1O")
        self.assertEqual(render(None), expected.replace(" 🥾 Henrikh Mkhitaryan", ""))
        self.assertEqual(render("Henrikh Mkhitaryan"), expected)

    def test_visitante_e_fase_desconhecida(self):
        row = dict(side="away", hflag="🇧🇷", aflag="🇦🇷", h=0, a=1)
        text = legenda(row, "Palmeiras", "River Plate", "Autor a confirmar", None, "Libertadores", fase_partida({}))
        self.assertTrue(text.startswith("🇦🇷 GOL DO RIVER PLATE!\n"))
        self.assertIn("🏆 Libertadores 📸 Reprodução\n\n", text)
        self.assertEqual(fase_partida({"roundName":"Regular Season - 11"}), "11ª rodada")
