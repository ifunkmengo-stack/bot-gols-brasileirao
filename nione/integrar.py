"""Build-time integration with the live Nione image. Never modifies a running container."""
import ast
from pathlib import Path


def apply(source):
    before = '*(threading.Thread(target=fontes.worker,args=(path,source,LEAGUES,CLUB_NAMES,inbox),daemon=True)\n                 for source in (*fontes.MATCH_READERS,"espn_lances"))'
    patches = [
        ('    fontes.setup(db)\n', '    fontes.setup(db)\n    import recibos\n    recibos.setup(db)\n'),
        ('        info = self.call("getChat", chat_id=chat)\n',
         '        info = self.call("getChat", chat_id=chat)\n        self.channel_info = info\n'),
        ('    inbox=queue.Queue(maxsize=512)\n',
         '    inbox=queue.Queue(maxsize=512)\n    canal_publico.start(path,tg,chat,inbox)\n'),
        ('def deliver(db, tg, chat):\n', 'def deliver(db, tg, chat):\n    import recibos\n'),
        ('(table,row["id"],int(time.time())))\n        posted_at = None',
         '(table,row["id"],int(time.time())))\n                recibos.remember(db,table,row["id"],text)\n        posted_at = None'),
        ('if kind in ("live","detail","push","names","decisions","external"):',
         'if kind in ("live","detail","push","names","decisions","external","receipt_ready"):'),
        ("    from tempo_real import MatchStream\n",
         "    from tempo_real import MatchStream\n"
         "    import site_queue\n    import premier\n    import canal_publico\n"
         "    with db:\n        site_queue.setup(db)\n"
         '    premier.start(path, os.environ["GOAL_API_KEY"])\n'),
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
    for old, new in patches:
        if source.count(old) != 1:
            raise ValueError("Versão do bot incompatível com a integração: " + old.splitlines()[0])
        source = source.replace(old, new, 1)
    ast.parse(source)
    return source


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
    ast.parse(src)
    path.write_text(src, encoding="utf-8")
