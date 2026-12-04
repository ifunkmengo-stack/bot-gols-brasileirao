"""Adapt Saturday's goal worker to the separate incident bot and existing posts."""
from hashlib import sha256
from pathlib import Path

from integrar import apply_caption, changed


def restore(path):
    original = path.read_bytes()
    if sha256(original).hexdigest() != "a0e1d16aab491a5b29ec9799cd7f61ed93166b1cec959dbc15d042f4bc852060":
        raise ValueError("O código de origem não corresponde ao serviço de sábado.")
    source = apply_caption(original.decode())
    commentary = source[source.index("                # Rotate through live selected"):source.index("            except (ApiError,ValueError) as exc:",source.index("                # Rotate through live selected"))]
    source = changed(source, [
        (commentary, ""),
        ("    commentary_checked = {}\n", ""),
        ('                active_fixtures={f["id"]:f for f in fixtures}\n', ""),
        ('    lances.collect(db, fixture, allowed["added"], allowed["kickoff"])\n', ""),
        ('    alerts = db.execute("""SELECT i.*,m.league,m.home,m.away FROM selected_incidents i\n'
         '        JOIN games m ON i.game=m.id WHERE NOT i.uncertain ORDER BY i.id""").fetchall()', '    alerts = []'),
        ('    from tempo_real import MatchStream\n', '    from tempo_real import MatchStream\n'
         '    import premier\n    premier.start(path, os.environ["GOAL_API_KEY"])\n'),
        ('                fixtures=[f for f in rows or () if f.get("id") in allowed]',
         '                if rows:\n                    import premier\n                    allowed.update(premier.from_live(db, rows, now))\n'
         '                fixtures=[f for f in rows or () if f.get("id") in allowed]'),
        ('    if "sent" not in row.keys() or not row["sent"] or row["sent"].startswith("🚨 "):',
         '    if row["sent"] and row["sent"].startswith("🚨 "):\n'
         '        if "penalty_goal" in row.keys() and row["penalty_goal"]:\n            author += " (pênalti)"'),
    ])
    source = aplicar_legenda(source)
    path.write_text(source, encoding="utf-8")


def aplicar_legenda(source):
    return changed(source, [
        ('def caption(row, players=(), clubs=None, totals=(0, 0)):',
         'from legenda_canal import RODAPE, RODAPE_ANTERIOR, fase_partida, legenda\n\n'
         'def caption(row, players=(), clubs=None, totals=(0, 0), phase=""):'),
        ('    if row["sent"] and row["sent"].startswith("🚨 "):',
         '    sent = row["sent"] if "sent" in row.keys() else None\n'
         '    if not sent or sent.endswith((RODAPE, RODAPE_ANTERIOR)):\n'
         '        return legenda(row, home, away, author, helper, LEAGUES[row["league"]]["title"], phase)\n'
         '    if sent.startswith("🚨 "):'),
        ('fixtures[game] = players, clubs, match_tallies(goals, players)',
         'fixtures[game] = players, clubs, match_tallies(goals, players), fase_partida(fixture)'),
        ('players, clubs, totals = fixtures[game]', 'players, clubs, totals, phase = fixtures[game]'),
        ('text = caption(row, players, clubs, totals.get(row["id"], (0, 0)))',
         'text = caption(row, players, clubs, totals.get(row["id"], (0, 0)), phase)'),
    ])



if __name__ == "__main__":
    restore(Path("/app/bot.py"))
