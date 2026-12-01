"""Legenda de gol e fase informada na ficha da partida."""
import re
import unicodedata

RODAPE = "🔔 Compartilhe e siga o canal !"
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
    if "penalty_goal" in row.keys() and row["penalty_goal"]:
        author += " (pênalti)"
    players = f"⚽️ {author}" + (f" 🥾 {helper}" if helper else "")
    competition = f"🏆 {league}" + (f" | {phase}" if phase else "")
    return (f"{flag} GOL DO {team.upper()}!\n{players}\n"
            f"{row['hflag']} {home} {row['h']}x{row['a']} {away} {row['aflag']}\n"
            f"{competition}\n\n📸 Reprodução\n{RODAPE}")
