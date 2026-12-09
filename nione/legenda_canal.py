"""Legenda de gol e fase informada na ficha da partida."""
import re
import unicodedata

RODAPE_ANTERIOR = "🔔 Compartilhe e siga o canal !"
RODAPE = "🇧🇷 Siga também o Arena Gols Brasil:\nhttps://whatsapp.com/channel/0029Vb6weGSCRs1mHOpiam1O"
FASES = {
    "round of 16": "Oitavas de final", "last 16": "Oitavas de final",
    "1/8 finals": "Oitavas de final", "1/8 final": "Oitavas de final",
    "oitavas de final": "Oitavas de final", "8th finals": "Oitavas de final",
    "round of 32": "16 avos de final", "quarter finals": "Quartas de final",
    "quarterfinals": "Quartas de final", "1/4 finals": "Quartas de final",
    "semi finals": "Semifinais", "semifinals": "Semifinais",
    "1/2 finals": "Semifinais", "final": "Final",
    "group stage": "Fase de grupos", "league phase": "Fase de liga",
}


def fase_partida(fixture):
    fallback = ""
    for key in ("roundName", "round", "stageName", "stage", "matchRound", "matchStage", "leagueRound"):
        value = fixture.get(key)
        if isinstance(value, dict):
            value = value.get("name") or value.get("number")
        if type(value) not in (int, str):
            continue
        label = " ".join(str(value).split())
        normalized = unicodedata.normalize("NFKC", label).casefold().replace("-", " ")
        if normalized in FASES:
            return FASES[normalized]
        number = re.fullmatch(r"(?:(?:regular season|matchday|round|rodada)\s+)?(\d{1,3})", " ".join(normalized.split()))
        if number:
            fallback = f'{int(number[1])}ª rodada'
        elif label and not fallback and normalized not in ("regular season", "knockout stage", "none", "n/a", " "):
            fallback = label
    return fallback


def legenda(row, home, away, author, helper, league, phase=""):
    def clube(name, flag):
        if flag == "🇮🇹" and name.casefold() in {"inter de milão", "inter milan", "internazionale", "fc internazionale milano"}:
            return "Inter"
        return name
    home = clube(home, row["hflag"])
    away = clube(away, row["aflag"])
    flag, team = (row["hflag"], home) if row["side"] == "home" else (row["aflag"], away)
    if "own_goal" in row.keys() and row["own_goal"]:
        author += " (gol contra)"
        helper = None
    elif "penalty_goal" in row.keys() and row["penalty_goal"]:
        author += " (pênalti)"
    players = f"⚽️ {author}" + (f" 🥾 {helper}" if helper else "")
    heading = f"{flag} GOL DO {team.upper()}!\n{players}\n"
    def score(separator):
        return f"{row['hflag']} {home} {row['h']}{separator}{row['a']} {away} {row['aflag']}"
    sent = row["sent"] if "sent" in row.keys() else None
    if sent and sent.endswith(RODAPE_ANTERIOR):
        competition = f"🏆 {league}" + (f" | {phase}" if phase else "")
        previous = f"{heading}{score('x')}\n{competition}\n\n📸 Reprodução\n{RODAPE_ANTERIOR}"
        if previous == sent:
            return sent
    return f"{heading}{score(' x ')}\n🏆 {league} 📸 Reprodução\n\n{RODAPE}"
