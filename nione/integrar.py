"""Build-time integration with the live Nione image. Never modifies a running container."""
import ast
from cobertura_ao_vivo import apply as apply_polling
from telegram_fila import apply as apply_edit_queue
from pathlib import Path


def changed(source, patches):
    for old, new in patches:
        if source.count(old) != 1:
            raise ValueError("Versão incompatível: " + old.splitlines()[0])
        source = source.replace(old, new, 1)
    ast.parse(source)
    return source


def apply(source):
    before = '*(threading.Thread(target=fontes.worker,args=(path,source,LEAGUES,CLUB_NAMES,inbox),daemon=True)\n                 for source in (*fontes.MATCH_READERS,"espn_lances"))'
    patches = [
        ('def ingest(db, fixture, now, started, live=True, stamp=0):',
         'def ingest(db, fixture, now, started, live=True, stamp=0, feed="rest"):\n    import tempo_gol'),
        ('    update_game(db,fixture,now,max(started,allowed["added"]),live,official)',
         '    floor = db.execute("SELECT coalesce(max(id),0) FROM goals").fetchone()[0]\n'
         '    update_game(db,fixture,now,max(started,allowed["added"]),live,official)\n'
         '    tempo_gol.observed(db, fixture["id"], floor, now, feed, version)'),
        ('ingest(db,f,now,started,not over,stamp)', 'ingest(db,f,now,started,not over,stamp,feed="websocket")'),
        ('fixture.get("matchPeriod") in ("HALF_TIME", "FINISHED") or fixture.get("matchStatus") == "FINISHED"',
         'fixture.get("matchPeriod") in ("HALF_TIME","FINISHED","BREAK","SUSPENDED") or '
         'fixture.get("matchStatus") in ("HALF_TIME","FINISHED","SUSPENDED","ABANDONED","CANCELLED","POSTPONED")'),
        ('            if row["publish_until"] <= time.time():',
         '            if not recibos.penalty_retry_allowed(db, row):\n                continue\n'
         '            if row["publish_until"] <= time.time():'),
        ('            if posted_at and reconcile_receipts(db,msg,posted_at):',
         '            if posted_at and not incident:\n'
         '                db.execute("UPDATE goal_delivery_times SET telegram_date=? WHERE goal_id=?", (posted_at, row["id"]))\n'
         '            if posted_at and reconcile_receipts(db,msg,posted_at):'),
        ('        key = attempt["event"]\n        changed = db.execute(',
         '        key = attempt["event"]\n'
         '        if table == "incidents" and db.execute("SELECT 1 FROM incidents WHERE id=? AND kind=?", (key, "penalty")).fetchone():\n'
         '            continue\n'
         '        changed = db.execute('),
        ('    fontes.setup(db)\n', '    fontes.setup(db)\n    import recibos\n    import site_queue\n    import tempo_gol\n    tempo_gol.setup(db)\n    recibos.setup(db)\n    site_queue.setup(db)\n'),
        ('        info = self.call("getChat", chat_id=chat)\n',
         '        info = self.call("getChat", chat_id=chat)\n        self.channel_info = info\n'),
        ('    inbox=queue.Queue(maxsize=512)\n',
         '    inbox=queue.Queue(maxsize=512)\n    canal_publico.start(path,tg,chat,inbox)\n'),
        ('def deliver(db, tg, chat):\n', 'def deliver(db, tg, chat):\n    import recibos\n    import tempo_gol\n'),
        ('(table,row["id"],int(time.time())))\n        posted_at = None',
         '(table,row["id"],int(time.time())))\n                recibos.remember(db,table,row["id"],text)\n                tempo_gol.sending(db,table,row["id"])\n        posted_at = None'),
        ('if kind in ("live","detail","push","names","decisions","external"):',
         'if kind in ("live","detail","push","names","decisions","external","receipt_ready"):'),
        ("    from tempo_real import MatchStream\n",
         "    from tempo_real import MatchStream\n"
         "    import site_queue\n    import premier\n    import canal_publico\n    import ws_recuperacao\n"
         '    premier.start(path, os.environ["GOAL_API_KEY"])\n'),
        ('threading.Thread(target=stream.run,daemon=True)',
         'threading.Thread(target=ws_recuperacao.run,args=(stream,os.environ["GOAL_API_KEY"]),daemon=True)'),
        (before, 'threading.Thread(target=site_queue.forward,args=(path,inbox),daemon=True)'),
        ('        if kind is not None:\n            with db:\n                if kind=="live":',
         '        if kind is not None:\n            with db:\n'
         '                if kind=="site_row":\n'
         '                    kind,payload=site_queue.take(db,payload)\n'
         '                if kind=="live":'),
        ("    for row in [*rows, *alerts]:",
         '    urgent = [r for r in alerts if r["kind"] == "penalty" and r["msg"] is None]\n'
         '    other = [r for r in alerts if r["kind"] != "penalty" or r["msg"] is not None]\n'
         '    for row in [*urgent, *rows, *other]:'),
    ]
    return apply_polling(apply_edit_queue(changed(source, patches)))


if __name__ == "__main__":
    path = Path("/app/bot.py")
    path.write_text(apply(path.read_text(encoding="utf-8")), encoding="utf-8")
    path = Path("/app/lances.py")
    src = path.read_text(encoding="utf-8")
    old = "same = any(m == when and (s < 0 or second is None or s == second) for m,s in known)"
    if src.count(old) != 1:
        raise ValueError("Leitor de marcações incompatível")
    src = src.replace(old, old + """
                    if not same and source == "espn":
                        from penalty_text import same_espn_award
                        same = same_espn_award(db, f["id"], side, when, second, known)""")
    src = changed(src, [
        ("import re\n", "import re\nfrom penalty_clock import deadline_for\n"),
        ("0 if settled else penalty_deadline(f, when, created, now)",
         "0 if settled else deadline_for(f, when, second, created, now)"),
    ])
    path.write_text(src, encoding="utf-8")
    path = Path("/app/fontes.py")
    src = changed(path.read_text(encoding="utf-8"), [
        ("from urllib.parse import urlsplit\n",
         "from urllib.parse import urlsplit\nfrom espn_live import commentary_url\nfrom site_queue import record_first_penalties\nfrom recibos import observe_site\n"),
        ('board_source = "espn" if play_feed else source',
         'board_source = "espn" if play_feed or source == "espn_pagina" else source'),
        ('page = fetch(ref["url"])',
         'link = commentary_url(ref["id"]) if source == "espn_pagina" else ref["url"]\n'
         '                                page = fetch(link)'),
        ('if exc.code not in (404,410,500,502,504):', 'if exc.code not in (404,410):'),
        ('if exc.code in (403,429) or (exc.code == 503 and delay):',
         'if exc.code in (403,429) or (exc.code >= 500 and delay):'),
        ('card_types = ("RED_CARD", "SECOND_YELLOW", "RED_RESCINDED")',
         'record_first_penalties(db, game, added, source, data, checked)\n'
         '    observe_site(db,game,added,source,data,checked)\n'
         '    if source == "bundesliga":\n'
         '        current = db.execute("SELECT h,a FROM games WHERE id=?", (game,)).fetchone()\n'
         '        if current is None or tuple(current) != tuple(data["score"]) or now-checked > 12:\n'
         '            data = dict(data, events=[e for e in data["events"] if e["type"] != "PENALTY_AWARDED"])\n'
         '    card_types = ("RED_CARD", "SECOND_YELLOW", "RED_RESCINDED")'),
        ('cards=cards, _observed=checked)',
         'cards=cards, _observed=checked, _award_source=source,\n'
         '                 _penalty_clock_basis=("elapsed" if source=="espn_lances" else data.get("penalty_clock_basis")))'),
        ('provider="espn" if source=="espn_lances" else source',
         'provider="espn" if source in ("espn_lances","espn_pagina") else source'),
    ])
    path.write_text(src, encoding="utf-8")
