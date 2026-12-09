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


def apply_caption(source):
    anchor = '    assist = " 🥾 " + helper if helper else ""'
    layout = '''    if "sent" not in row.keys() or not row["sent"] or row["sent"].startswith("🚨 "):
        home = "Vasco" if home == "Vasco da Gama" else home
        away = "Vasco" if away == "Vasco da Gama" else away
        name = home if home_goal else away
        league = LEAGUES[row["league"]]["title"]
        league = {"Primeira Liga": "Liga Portugal", "La Liga": "LaLiga"}.get(league, league)
        return (f"🚨 GOL DO {name.upper()}!\\n"
                f"{row['hflag']} {home} {row['h']}x{row['a']} {away} {row['aflag']}\\n"
                f"⚽ {author} | 👟 {helper or '-'}\\n"
                f"🏆 {league} | 📸 Reprodução")
'''
    return changed(source, [(anchor, layout + anchor)])


def apply(source):
    before = '*(threading.Thread(target=fontes.worker,args=(path,source,LEAGUES,CLUB_NAMES,inbox),daemon=True)\n                 for source in (*fontes.MATCH_READERS,"espn_lances"))'
    patches = [
        ('                reserved = db.execute(f"UPDATE {table} SET uncertain=1 WHERE id=? AND msg IS NULL AND NOT uncertain",key)',
         '                coverage = "" if incident else """ AND (cancelled OR correction IS NOT NULL OR NOT EXISTS (\n                    SELECT 1 FROM goal_channel_coverage c WHERE c.event=goals.id AND c.game=goals.game\n                    AND c.h=goals.h AND c.a=goals.a AND c.side=goals.side))"""\n                reserved = db.execute(f"UPDATE {table} SET uncertain=1 WHERE id=? AND msg IS NULL AND NOT uncertain{coverage}",key)'),
        ('                if msg is None and (exc.before_send or 400 <= exc.code < 500):',
         '                if exc.code == 429 or exc.retry:\n'
         '                    tempo_gol.aguardar_telegram(db, time.time(), exc.retry or 60)\n'
         '                if msg is None and not incident and (exc.code == 0 or 500 <= exc.code < 600) and not exc.retry:\n'
         '                    LOG.warning("Gol %s sem confirmação do Telegram (HTTP %s); nova tentativa na fila.", row["id"], exc.code)\n'
         '                    released = True\n                    continue\n'
         '                if msg is None and (exc.before_send or 400 <= exc.code < 500):'),
        ('                msg = message["message_id"]',
         '                if not isinstance(message, dict) or type(message.get("message_id")) is not int or message["message_id"] <= 0:\n'
         '                    raise ApiError(0, "Telegram sem ID de mensagem")\n'
         '                msg = message["message_id"]'),
        ('JOIN games m ON g.game=m.id WHERE NOT g.uncertain AND (g.msg IS NOT NULL',
         'JOIN games m ON g.game=m.id LEFT JOIN goal_channel_coverage c '
         'ON c.event=g.id AND c.game=g.game AND c.h=g.h AND c.a=g.a AND c.side=g.side '
         'WHERE NOT g.uncertain AND (c.event IS NULL OR g.msg IS NOT NULL OR g.cancelled '
         'OR g.correction IS NOT NULL) AND (g.msg IS NOT NULL'),
        ('AND (g.correction IS NULL OR g.msg IS NOT NULL)\n        AND (m.seen',
         'AND (g.correction IS NULL OR g.msg IS NOT NULL OR c.event IS NOT NULL)\n        AND (m.seen'),

        ('LOG = logging.getLogger("gols")', 'LOG = logging.getLogger("gols")\n'
         'LANCES_ATIVOS = False'),
        ('    alerts = db.execute("""SELECT i.*,m.league,m.home,m.away FROM selected_incidents i',
         '    alerts = [] if not LANCES_ATIVOS else db.execute("""SELECT i.*,m.league,m.home,m.away FROM selected_incidents i'),
        ('JOIN games m ON i.game=m.id WHERE NOT i.uncertain AND',
         'JOIN games m ON i.game=m.id WHERE NOT i.uncertain AND (i.msg IS NOT NULL OR i.id >\n'
         '        coalesce((SELECT cast(value AS INTEGER) FROM meta WHERE key=\'site_incident_floor\'),0)) AND'),
        ('            counts = fontes.register_sources(db, args.selecionar, LEAGUES, CLUB_NAMES)\n'
         '            print("Agendas conferidas:", ", ".join(f"{src} {counts.get(src, 0)}" for src in fontes.MATCH_READERS))',
         '            if LANCES_ATIVOS:\n'
         '                counts = fontes.register_sources(db, args.selecionar, LEAGUES, CLUB_NAMES)\n'
         '                print("Agendas conferidas:", ", ".join(f"{src} {counts.get(src, 0)}" for src in fontes.MATCH_READERS))'),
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
         '        if table == "goals":\n            continue\n'
         '        if table == "incidents" and not LANCES_ATIVOS:\n            continue\n'
         '        if table == "incidents" and db.execute("SELECT 1 FROM incidents WHERE id=? AND kind=?", (key, "penalty")).fetchone():\n'
         '            continue\n'
         '        changed = db.execute('),
        ('    fontes.setup(db)\n', '    fontes.setup(db)\n    import recibos\n    import site_queue\n    import tempo_gol\n    tempo_gol.setup(db)\n    recibos.setup(db)\n    site_queue.setup(db)\n'),
        ('        info = self.call("getChat", chat_id=chat)\n',
         '        info = self.call("getChat", chat_id=chat)\n        self.channel_info = info\n'),
        ('    inbox=queue.Queue(maxsize=512)\n',
         '    inbox=queue.Queue(maxsize=512)\n'
         '    with db:\n        site_queue.configure_mode(db,LANCES_ATIVOS,int(time.time()))\n'
         '    LOG.info("Coleta e publicação de lances dos sites: %s.", "ativas" if LANCES_ATIVOS else "pausadas")\n'),
        ('    released = False\n    rows = db.execute',
         '    if tempo_gol.telegram_em_pausa(db, time.time()):\n        return True\n'
         '    released = tempo_gol.retomar_envios(db, time.time())\n    rows = db.execute'),
        ('def deliver(db, tg, chat):\n', 'def deliver(db, tg, chat):\n    import recibos\n    import tempo_gol\n'),
        ('(table,row["id"],int(time.time())))\n        posted_at = None',
         '(table,row["id"],int(time.time())))\n                if incident:\n                    recibos.remember(db,table,row["id"],text)\n                tempo_gol.sending(db,table,row["id"])\n        posted_at = None'),
        ('if kind in ("live","detail","push","names","decisions","external"):',
         'if kind in ("live","detail","push","names","decisions","external","receipt_ready"):'),
        ("    from tempo_real import MatchStream\n",
         "    from tempo_real import MatchStream\n"
         "    import site_queue\n    import premier\n    import ws_recuperacao\n"
         '    premier.start(path, os.environ["GOAL_API_KEY"])\n'),
        ('threading.Thread(target=stream.run,daemon=True)',
         'threading.Thread(target=ws_recuperacao.run,args=(stream,os.environ["GOAL_API_KEY"]),daemon=True)'),
        (before + ')', ')\n    if LANCES_ATIVOS:\n'
         '        workers += (threading.Thread(target=site_queue.forward,args=(path,inbox),daemon=True),)'),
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
    src = apply_polling(apply_edit_queue(apply_caption(changed(source, patches))))
    return changed(src, [
        ("    outage = cobertura_ao_vivo.OutagePoll()", "    import placar_gol\n    boards = placar_gol.LeagueBoards()\n    outage = cobertura_ao_vivo.OutagePoll()"),
        ("                    if extra:\n                        continue", "                    if live_count:\n                        boards.fetch(api, inbox, selection, allowed - active, now)\n                    if extra:\n                        continue"),
        ('                if due or extra:\n', '                if not due and not extra and boards.probe_due(api, now):\n                    boards.fetch(api, inbox, selection, boards.missing & allowed, now)\n                if due or extra:\n'),
        ('                elif kind=="countries":', '                elif kind=="league_score":\n                    import placar_gol\n                    urgent_goal = placar_gol.advance(db,payload,now,started)\n                elif kind=="countries":'),
        ('if kind in ("live","detail","push","names","decisions","external","countries"', 'if kind in ("live","detail","push","names","decisions","external","league_score","countries"'),
        ('        if kind is not None:\n            with db:', '        urgent_goal = False\n        if kind is not None:\n            with db:'),
        ('                    for f in payload: ingest(db,f,now,started)', '                    for f in payload:\n                        urgent_goal = ingest(db,f,now,started) or urgent_goal'),
        ('                    ingest(db,f,now,started,f[', '                    urgent_goal = ingest(db,f,now,started,f['),
        ('                    ingest(db,f,now,started,not over', '                    urgent_goal = ingest(db,f,now,started,not over'),
        ('        if batch_size < 32 and not inbox.empty():','        if not urgent_goal and batch_size < 32 and not inbox.empty():'),
        ('    if any(str(fixture.get(k, "")).isdigit() is False for k in ("homeTeamScore","awayTeamScore")):\n        return',
         '    if any(str(fixture.get(k, "")).isdigit() is False for k in ("homeTeamScore","awayTeamScore")):\n        import placar_gol\n        placar_gol.fill_missing(db,fixture)\n        return'),
        ('    if official is None and stale:\n        remember_fixture', '    if official is None and stale:\n        import placar_gol\n        placar_gol.fill_missing(db,fixture)\n        remember_fixture'),
        ('(fixture["id"],version))\n\n\ndef refresh_names', '(fixture["id"],version))\n    return db.execute("SELECT 1 FROM goals WHERE id>? AND game=? AND NOT stats_only AND NOT cancelled LIMIT 1", (floor,fixture["id"])).fetchone() is not None\n\n\ndef refresh_names'),
        ('def request(url, headers=None, payload=None):', 'def request(url, headers=None, payload=None, timeout=18):'),
        ('with urlopen(req, timeout=18) as r:', 'with urlopen(req, timeout=timeout) as r:'),
        ('body, _ = request(self.base + method, payload=params)', 'body, _ = request(self.base + method, payload=params, timeout=3 if method=="editMessageText" else 18)'),
    ])



if __name__ == "__main__":
    path = Path("/app/bot.py")
    path.write_text(apply(path.read_text(encoding="utf-8")), encoding="utf-8")
    path = Path("/app/tempo_real.py")
    src = path.read_text(encoding="utf-8")
    src = changed(src, [
        ('    result["events"].extend(e for e in raw.get("events") or () if isinstance(e, dict)\n'
         '                            and e.get("type") and str(e["type"]).upper() != "GOAL")',
         '    for event in raw.get("events") or ():\n'
         '        if isinstance(event, dict) and event.get("type"):\n'
         '            normalized = {dest: event[key] for key, dest in EVENT_FIELDS.items() if key in event}\n'
         '            result["events"].append(dict(event, **normalized))'),
    ])
    path.write_text(src, encoding="utf-8")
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
        ('SELECT s.fixture,s.kickoff FROM selected_games s LEFT JOIN verified_results v',
         'SELECT s.fixture,s.kickoff,coalesce((SELECT cast(value AS INTEGER) FROM meta '
         'WHERE key=\'sites_resumed_at\'),0) FROM selected_games s LEFT JOIN verified_results v'),
        ('if not row or now-checked>60:', 'if not row or now-checked>60 or checked < row[2]:'),
        ('max(added,row["kickoff"]) <= created', 'max(added,row["kickoff"],row[2]) <= created'),
        ('not added<=created<=now+15', 'not max(added,row[2])<=created<=now+15'),
        ('max(added, now-lances.PENALTY_WINDOW) <= created', 'max(added, row[2], now-lances.PENALTY_WINDOW) <= created'),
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
