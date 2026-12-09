"""Plantão de gols restrito às partidas da seleção autorizada."""
import datetime as dt
import fcntl
import json
import logging
import os
import queue
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import unicodedata
from urllib.parse import urlencode
from pathlib import Path
from zoneinfo import ZoneInfo

import recibos
import ws_recuperacao
from legenda_canal import fase_partida, legenda

BASE = Path(__file__).parent
DB = Path(os.getenv("PLANTAO_DB", "/state/gols.sqlite3"))
CHANNEL = "legendaskwkwkek"
CHAT = -1003298645936
DAY = os.getenv("PLANTAO_DAY", "2026-12-02")
EXPECTED_FIXTURES = int(os.getenv("PLANTAO_FIXTURES", "24"))
BRT = ZoneInfo("America/Sao_Paulo")
LOG = logging.getLogger("plantao")
LEAGUES = {
    "Premier League": ("Premier League", "🏴\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f"),
    "La Liga": ("LaLiga", "🇪🇸"), "DFB Pokal": ("Copa da Alemanha", "🇩🇪"),
    "Serie A": ("Brasileirão Série A", "🇧🇷"), "Copa Argentina": ("Copa Argentina", "🇦🇷"),
    "Bundesliga": ("Bundesliga", "🇩🇪"), "Ligue 1": ("Ligue 1", "🇫🇷"),
    "Primeira Liga": ("Liga Portugal", "🇵🇹"), "Saudi League": ("Sauditão", "🇸🇦"),
    "Copa do Brasil U20": ("Copa do Brasil Sub-20", "🇧🇷"),
    "Coppa Italia": ("Coppa Italia", "🇮🇹"),
}
CLUBS = {"Sao Paulo":"São Paulo","Gremio":"Grêmio","Vitoria":"Vitória","Atletico-MG":"Atlético-MG",
         "Botafogo RJ":"Botafogo","Flamengo RJ":"Flamengo","Chapecoense-SC":"Chapecoense",
         "Bragantino":"RB Bragantino","Atl. Madrid":"Atlético de Madrid","Hull":"Hull City",
         "Nottingham":"Nottingham Forest","Leeds":"Leeds United","Manchester Utd":"Manchester United",
         "Bayern Munich":"Bayern de Munique", "AS Roma":"Roma", "Alaves":"Alavés", "Sporting CP":"Sporting",
         "Maritimo":"Marítimo", "Atletico-MG U20":"Atlético-MG", "Palmeiras U20":"Palmeiras",
         "Al Nassr":"Al-Nassr", "Al Qadsiah":"Al-Qadsiah",
         "Dortmund":"Borussia Dortmund"}
END = {"FINISHED","CANCELLED","ABANDONED","POSTPONED"}
ACTIVE = {"LIVE","FINISHED","HALF_TIME","BREAK","EXTRA_TIME","IN_PLAY"}

class Remote(Exception):
    def __init__(self, code, retry=0, description=""):
        self.code, self.retry, self.description = code, retry, description

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None

def request(url, headers=None, data=None):
    headers = dict(headers or {})
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, headers=headers, data=None if data is None else json.dumps(data).encode())
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=8) as res:
            return json.load(res)
    except urllib.error.HTTPError as exc:
        try:
            problem = json.loads(exc.read(2048))
        except ValueError:
            problem = {}
        retry = (problem.get("parameters") or {}).get("retry_after") or exc.headers.get("Retry-After")
        raise Remote(exc.code, int(retry) if str(retry).isdigit() else 0, str(problem.get("description",""))) from None
    except (OSError, ValueError) as exc:
        raise Remote(0) from None

def stamp(raw):
    try:
        if isinstance(raw,(float,int)) or str(raw).isdigit():
            value=float(raw)
            return value/1000 if value>1e11 else value
        return dt.datetime.fromisoformat(raw.replace("Z","+00:00")).timestamp()
    except (TypeError,ValueError,AttributeError):
        return 0

def connect(path):
    db = sqlite3.connect(path,timeout=10)
    db.row_factory = sqlite3.Row
    return db

def meta(db,key,value):
    db.execute("insert or replace into meta values(?,?)",(key,str(value)))

def setup(db, agenda):
    fs=agenda["fixtures"]
    if agenda["day"]!=DAY or len(fs)!=EXPECTED_FIXTURES or len({f["id"] for f in fs})!=EXPECTED_FIXTURES or len({str(f["apiId"]) for f in fs})!=EXPECTED_FIXTURES:
        raise ValueError("Seleção incompatível")
    db.executescript("""
    pragma journal_mode=WAL;
    create table if not exists meta(key text primary key,value text);
    create table if not exists selected_games(game text primary key,api_id text unique,day text,kickoff integer,
        fixture text,h integer default 0,a integer default 0,version real default 0,status text default 'SCHEDULED',
        confirmed_final integer default 0);
    create table if not exists goals(id integer primary key,game text,h integer,a integer,side text,scorer text,
        assist text,penalty integer default 0,cancelled integer default 0,msg integer,sent text,uncertain integer default 0,
        attempted integer,attempt_text text,retry integer default 0,observed integer);
    create unique index if not exists goal_score on goals(game,h,a) where cancelled=0;
    create table if not exists players(game text,player_id text,name text,primary key(game,player_id));
    """)
    with db:
        if "own_goal" not in {r[1] for r in db.execute("pragma table_info(goals)")}:
            db.execute("alter table goals add column own_goal integer not null default 0")
        columns = {r[1] for r in db.execute("pragma table_info(goals)")}
        for role in ("scorer", "assist"):
            if role+"_key" not in columns:
                db.execute(f"alter table goals add column {role}_key text")
        for f in fs:
            kick=stamp(f["kickoffUtc"])
            if dt.datetime.fromtimestamp(kick,BRT).date().isoformat()!=DAY:
                raise ValueError("Data da seleção inválida")
            db.execute("insert or ignore into selected_games(game,api_id,day,kickoff,fixture) values(?,?,?,?,?)",
                       (f["id"],str(f["apiId"]),DAY,int(kick),json.dumps(f)))
        if {r[0] for r in db.execute("select game from selected_games")}!={f["id"] for f in fs}:
            raise ValueError("Banco contém outra seleção")
        meta(db,"bot_username","Nione_norficbot")
        meta(db,"destination",CHAT)
        meta(db,"ws_subscriptions",0)

def sane_name(name):
    return name.strip() if isinstance(name,str) and name.strip() not in ("","?","-") else None

def display_name(raw):
    name = sane_name(raw)
    if not name or "." in name or re.search(r"(?:^|\s)[A-ZÀ-ÖØ-Þ](?:\s|$)", name):
        return None
    return name

def event_key(event, side, role):
    key = event.get(side+role.title()+"Id") or event.get(side+"_"+role+"_id")
    return str(key) if key else None

def register_players(db,game,items):
    for p in items:
        pid=p.get("playerKey") or p.get("player_key")
        name=sane_name(p.get("lineupPlayer") or p.get("lineup_player"))
        if pid and display_name(name):
            db.execute("insert or replace into players values(?,?,?)",(game,str(pid),name))

def player(db,game,event,side,role):
    role_key=side+role.title()
    pid=event_key(event,side,role)
    name=sane_name(event.get(role_key) or event.get(side+"_"+role))
    if pid:
        found=db.execute("select name from players where game=? and player_id=?",(game,str(pid))).fetchone()
        if found and display_name(found[0]): return found[0]
    return name

def ingest(db,f,now):
    old=db.execute("select * from selected_games where game=?",(f.get("id"),)).fetchone()
    if not old or now<old["kickoff"]-30: return
    game=old["game"]
    register_players(db,game,f.get("lineups") or [])
    period=str(f.get("matchPeriod") or "").upper()
    if period in ("PENALTIES","PENALTY_SHOOTOUT","SHOOTOUT"):return
    status=str(f.get("matchStatus") or "").upper()
    if status not in ACTIVE|END:return
    version=max(stamp(f.get("clockUpdatedAt")),stamp(f.get("updatedAt")),stamp(f.get("_stamp")))
    stale=bool(old["version"] and version and version<old["version"])
    score=tuple(f.get(k) for k in ("homeTeamScore","awayTeamScore"))
    valid=all(str(v).isdigit() for v in score)
    prev=(old["h"],old["a"])
    h,a=map(int,score) if valid and not stale else prev
    if not stale and valid:
        db.execute("update selected_games set h=?,a=?,version=max(version,?),status=? where game=?",
                   (h,a,version,status,game))
        if (h,a)!=prev:
            db.execute("update goals set cancelled=1 where game=? and (h>? or a>?) and cancelled=0",(game,h,a))
    events={}
    for e in f.get("events") or ():
        if not isinstance(e,dict) or str(e.get("type","")).upper()!="GOAL":continue
        if re.search(r"penalties|shoot.?out",str(e.get("scoreInfoTime") or e.get("score_info_time") or ""),re.I):continue
        if re.search(r"disallowed|cancelled|overturned|no goal",str(e.get("info") or "")+" "+str(e.get("state") or ""),re.I):continue
        m=re.fullmatch(r"\s*(\d+)\s*[-:x]\s*(\d+)\s*",str(e.get("score","")))
        if m:
            pair=tuple(map(int,m.groups()))
            if pair[0]<=h and pair[1]<=a and sum(pair):events[pair]=e
    if valid and not stale:
        if h>prev[0] and a==prev[1]:
            for n in range(prev[0]+1,h+1):events.setdefault((n,a),{})
        if a>prev[1] and h==prev[0]:
            for n in range(prev[1]+1,a+1):events.setdefault((h,n),{})
    earlier=(0,0)
    for (eh,ea),e in sorted(events.items(),key=lambda x:sum(x[0])):
        existing=db.execute("select * from goals where game=? and h=? and a=? and cancelled=0",(game,eh,ea)).fetchone()
        if stale and not existing:continue
        side=existing["side"] if existing else None
        if not side:
            if eh==0:side="away"
            elif ea==0:side="home"
            elif eh>prev[0] and ea==prev[1]:side="home"
            elif ea>prev[1] and eh==prev[0]:side="away"
            elif (eh-earlier[0],ea-earlier[1]) in ((1,0),(0,1)):
                side="home" if eh>earlier[0] else "away"
            else:
                for s in ("home","away"):
                    if player(db,game,e,s,"scorer") or str(e.get("info","")).lower()==s:side=s;break
        earlier=(eh,ea)
        if not side:continue
        scorer,assist=(player(db,game,e,side,role) for role in ("scorer","assist"))
        own_marker = r"\s*\((?:o\.?g\.?|own goal|gol contra)\)\s*$"
        raw_name = e.get(side+"Scorer") or e.get(side+"_scorer") or ""
        own = bool(re.search(own_marker, raw_name, re.I) or str(e.get("info")).casefold() in {"own goal","own_goal","gol contra"})
        if own and scorer:
            scorer = re.sub(own_marker, "", scorer, flags=re.I).strip() or None
        penalty=int(str(e.get("info") or "").lower() in ("penalty","penalty goal","penalty kick"))
        scorer_key,assist_key=(event_key(e,side,role) for role in ("scorer","assist"))
        if existing:
            if stale and scorer and existing["scorer"] and existing["scorer"]!=scorer:continue
            db.execute("update goals set scorer=coalesce(?,scorer),assist=coalesce(?,assist),penalty=max(penalty,?),own_goal=max(own_goal,?),scorer_key=coalesce(?,scorer_key),assist_key=coalesce(?,assist_key) where id=?",
                       (scorer,assist,penalty,own,scorer_key,assist_key,existing["id"]))
        else:
            db.execute("insert into goals(game,h,a,side,scorer,assist,penalty,own_goal,observed,scorer_key,assist_key) values(?,?,?,?,?,?,?,?,?,?,?)",
                       (game,eh,ea,side,scorer,assist,penalty,own,now,scorer_key,assist_key))
    if status in END and not stale and f.get("_detail") and valid and (h+a==0 or len(events)==h+a):
        db.execute("update selected_games set confirmed_final=1 where game=?",(game,))

def text_for(db,r):
    f=json.loads(r["fixture"])
    base,_,phase=f["leagueName"].partition(" - ")
    title,flag=LEAGUES[base]
    if f.get("leagueId")=="cmr77dvpd006yrx06zig7907g":
        title,flag="Serie A","🇮🇹"
    stage=fase_partida({"stageName":phase}) if phase else ""
    if title=="Brasileirão Série A":stage="38ª rodada"
    home,away=[CLUBS.get(f[k],f[k]) for k in ("homeTeamName","awayTeamName")]
    author=display_name(r["scorer"]) or "Autor a confirmar"
    if r["cancelled"]:
        return (f"{flag} GOL ANULADO DO {(home if r['side']=='home' else away).upper()}!\n"
                f"{author} 🚫 Motivo a confirmar\n{flag} {home} {r['current_h']}x{r['current_a']} {away} {flag}\n"
                f"🏆 {title}"+(f" | {stage}" if stage else "")+"\n\n📸 Reprodução\n🔔 Compartilhe e siga o canal !")
    helper=display_name(r["assist"])
    def count(role):
        return db.execute(f"select count(*) from goals where game=? and side=? and {role}=? and not own_goal and not cancelled and h+a<=?",
                          (r["game"],r["side"],r[role],r["h"]+r["a"])).fetchone()[0]
    n=count("scorer") if display_name(r["scorer"]) and not r["own_goal"] else 0
    if n>=2:author+=" "+{3:"🎩 HAT-TRICK",4:"🃏 PÔQUER",5:"🖐️ MANITA"}.get(n,f"({n})")
    n=count("assist") if helper else 0
    if n>=2:helper+=f" ({n})"
    return legenda({"hflag":flag,"aflag":flag,"side":r["side"],"h":r["h"],"a":r["a"],
                    "penalty_goal":r["penalty"], "own_goal":r["own_goal"], "sent":r["sent"]},home,away,author,helper,title,stage)

def status_event(db,key,val):
    with db:meta(db,key,val)

class Transport:
    def __init__(self,cfg):
        self.secret=cfg
    def goal(self,path,body=None):
        r=request("https://api.goal-api.com/v1/"+path,{"Authorization":"Bearer "+self.secret["goal"]},body)
        if not r.get("success"):raise Remote(503)
        return r["data"]
    def telegram(self,method,**args):
        r=request("https://api.telegram.org/bot"+self.secret["telegram"]+"/"+method,data=args)
        if not r.get("ok"):raise Remote(r.get("error_code",503))
        return r["result"]
    def validate(self):
        me=self.telegram("getMe")
        ch=self.telegram("getChat",chat_id="@"+CHANNEL)
        member=self.telegram("getChatMember",chat_id=ch["id"],user_id=me["id"])
        if me["username"].lower()!="nione_norficbot" or ch["id"]!=CHAT or member.get("can_post_messages")!=True:
            raise RuntimeError("Identidade ou permissão do canal incorreta")

class Stream:
    def __init__(self,net,agenda,inbox):
        self.net,self.inbox=net,inbox
        self.lock=threading.Lock()
        self.fixtures={str(f["apiId"]):f for f in sorted(agenda,key=lambda f:f["kickoffUtc"])}
    def get_token(self):
        return self.net.goal("ws/token",{})["token"]
    def listen(self,ws,limit):
        active=set(); pending={}; sent_status=None
        while True:
            with self.lock: target=dict(self.fixtures)
            wanted=set(list(target)[:limit])
            if not wanted:return
            if any(time.monotonic()-v>20 for v in pending.values()):raise TimeoutError()
            for mid in sorted(active-wanted-pending.keys()):
                ws.send(json.dumps({"type":"unsubscribe","resource":"match","matchId":mid}));pending[mid]=time.monotonic()
            for mid in sorted(wanted-active-pending.keys())[:max(0,limit-len(active)-len(pending))]:
                ws.send(json.dumps({"type":"subscribe","resource":"match","matchId":mid}));pending[mid]=time.monotonic()
            try:frame=json.loads(ws.recv(timeout=1))
            except TimeoutError:continue
            kind=frame.get("type"); raw=frame.get("data") or {}
            if kind in ("subscribe_response","unsubscribe_response"):
                mid=str(raw.get("matchId",""));pending.pop(mid,None)
                if frame.get("success") is False:raise ConnectionError("subscribe refused")
                if kind=="subscribe_response":active.add(mid)
                else:active.discard(mid)
                if len(active)!=sent_status:
                    sent_status=len(active);self.inbox.put(("stream_status",(1,sent_status,limit)))
            if kind=="error":raise ws_recuperacao.rejected(frame)
            if kind!="match_update":continue
            mid=str(raw.get("match_id",""))
            if mid not in target:continue
            clock=raw.get("clock") or {}; period=clock.get("period","")
            events=[e for e in raw.get("events",[]) if isinstance(e,dict)]
            events += [dict(e,type=e.get("type") or "GOAL") for e in raw.get("goalscorer") or () if isinstance(e,dict)]
            players=[p for group in (raw.get("lineup") or {}).values() if isinstance(group,dict) for kind in ("starting_lineups","substitutes") for p in group.get(kind) or () if isinstance(p,dict)]
            if period=="NOT_STARTED":continue
            f=dict(id=target[mid]["id"],homeTeamScore=raw.get("match_hometeam_score"),awayTeamScore=raw.get("match_awayteam_score"),
                   matchStatus="FINISHED" if period=="FINISHED" else "LIVE",matchPeriod=period,
                   clockUpdatedAt=clock.get("updatedAt"),_stamp=frame.get("timestamp"),events=events,lineups=players)
            self.inbox.put(("score",f))

def profile_names(net):
    # Name lookups have their own worker so the live score and Telegram queue can proceed.
    roster_checked = {}
    next_lookup = {}
    with connect(DB) as db:
        deadline = db.execute("select max(kickoff) from selected_games").fetchone()[0]+6*3600
        while time.time() < deadline:
            now = time.time()
            requests = {}
            for role in ("scorer", "assist"):
                rows = db.execute(f"select game,{role}_key,{role} from goals where {role}_key is not null")
                for game, key, raw in rows:
                    if raw and not display_name(raw) and now >= next_lookup.get((game,key),0):
                        requests[game,key] = raw
            for (game,key),raw in requests.items():
                next_lookup[game,key] = now + 300
                try:
                    if now >= roster_checked.get(game,0):
                        fixture = net.goal("fixtures/"+game)
                        if fixture.get("id") != game:
                            continue
                        for field in ("homeTeamId","awayTeamId"):
                            roster = net.goal("teams/"+fixture[field]+"/players")
                            with db:
                                db.executemany("insert or ignore into players values(?,?,?)", [
                                    (game,str(p["apiId"]),p["name"]) for p in roster
                                    if p.get("teamId")==fixture[field] and p.get("apiId") and display_name(p.get("name"))
                                ])
                        roster_checked[game] = now + 3600
                    cached = db.execute("select name from players where game=? and player_id=?",(game,key)).fetchone()
                    name = display_name(cached[0]) if cached else None
                    if not name:
                        query = unicodedata.normalize("NFKD",raw).encode("ascii","ignore").decode().strip()
                        if len(query)<2:
                            continue
                        for offset in (0,100,200):
                            results = net.goal("players?"+urlencode(dict(search=query,limit=100,offset=offset)))
                            name = next((p["name"] for p in results if str(p.get("apiId"))==key and display_name(p.get("name"))),None)
                            if name or len(results)<100:
                                break
                    if name:
                        with db:
                            db.execute("insert or replace into players values(?,?,?)",(game,key,name))
                            for role in ("scorer","assist"):
                                db.execute(f"update goals set {role}=? where game=? and {role}_key=? and {role}=?",(name,game,key,raw))
                except Remote as exc:
                    if exc.code in (401,403,429):
                        time.sleep(max(exc.retry,60))
                        break
            time.sleep(2)
        while True:
            time.sleep(3600)

def poll_rest(net,inbox):
    with connect(DB) as db:
        bulk_due=detail_due=blocked=0
        checked={}
        while True:
            now=int(time.time())
            rows=list(db.execute("""select s.*,exists(select 1 from goals g where g.game=s.game and
                not cancelled and (scorer is null or assist is null) and observed>?) needs
                from selected_games s where kickoff<=? and kickoff>? and not confirmed_final""",(now-900,now,now-6*3600)))
            if not rows or now<blocked:
                time.sleep(1);continue
            try:
                if now>=bulk_due:
                    bulk_due=now+60
                    live=net.goal("fixtures/live")
                    wanted={r["game"] for r in rows}
                    for f in live or []:
                        if f.get("id") in wanted:inbox.put(("score",f))
                    inbox.put(("rest",now))
                if now>=detail_due:
                    candidates=[r for r in rows if now-checked.get(r["game"],0)>=(60 if r["needs"] or r["status"] in END else 210)]
                    candidates.sort(key=lambda r:checked.get(r["game"],0))
                    if candidates:
                        g=candidates[0]["game"];checked[g]=now;detail_due=now+12
                        f=net.goal("fixtures/"+g)
                        if f and f.get("id")==g:
                            inbox.put(("score",dict(f,_detail=True)));inbox.put(("rest",now))
            except Remote as exc:
                blocked=now+max(exc.retry,60 if exc.code==429 else 300 if exc.code in (401,403) else 4)
                LOG.warning("Consulta GOAL HTTP %s",exc.code)
            time.sleep(0.5)

def public_result(r):
    # Read back the public channel before retrying an ambiguous Telegram POST.
    p,_=recibos.fetch("s/"+CHANNEL,CHANNEL)
    real={i:(t,ts) for i,(t,ts) in p.posts.items() if p.peers.get(i)==3298645936 and ts}
    matches=[i for i,(t,ts) in real.items() if t==r["attempt_text"] and ts>=r["attempted"]-5]
    if len(matches)==1:return matches[0]
    if len(matches)>1 or len(real)!=len(p.posts) or not real:return None
    # A recent complete public window spans the reservation. Check the tail as well.
    if time.time()-r["attempted"] < recibos.GRACE or min(ts for _,ts in real.values())>r["attempted"]-5:return None
    last=max(real)
    probe,_=recibos.fetch(f"{CHANNEL}/{last+1}?embed=1",CHANNEL)
    if not probe.posts and {s.strip() for s in probe.errors if s.strip()}=={"Post not found"}:return 0
    return None

def deliver(db,net):
    now=int(time.time())
    pause=db.execute("select value from meta where key='telegram_resume'").fetchone()
    if pause and now<int(pause[0]):return
    rows=db.execute("""select g.*,s.fixture,s.h current_h,s.a current_a from goals g join selected_games s on s.game=g.game
        where g.retry<=? and (g.msg is not null or g.uncertain or g.h+g.a>coalesce(json_extract(s.fixture,'$.goalsBeforeSelection'),0))
        and (not g.cancelled or g.msg is not null or g.uncertain)
        order by (g.msg is not null),g.uncertain,g.id""",(now,)).fetchall()
    for r in rows:
        key=r["id"];text=text_for(db,r)
        if r["uncertain"]:
            try: recovered=public_result(r)
            except Exception:recovered=None
            with db:
                if recovered:
                    db.execute("update goals set msg=?,sent=attempt_text,uncertain=0,retry=0 where id=?",(recovered,key))
                elif recovered==0:
                    db.execute("update goals set uncertain=0,retry=0 where id=?",(key,))
                else:db.execute("update goals set retry=? where id=?",(now+12,key))
            continue
        if text==r["sent"]:continue
        new=r["msg"] is None
        if new:
            with db:db.execute("update goals set uncertain=1,attempted=?,attempt_text=?,retry=? where id=?",(now,text,now+8,key))
        try:
            if new:
                result=net.telegram("sendMessage",chat_id=CHAT,text=text,link_preview_options={"is_disabled":True})
                mid=result.get("message_id")
                if not isinstance(mid,int) or mid<1:raise Remote(0)
            else:
                mid=r["msg"];net.telegram("editMessageText",chat_id=CHAT,message_id=mid,text=text,link_preview_options={"is_disabled":True})
        except Remote as error:
            if not new and error.code==400 and "message is not modified" in error.description.lower():
                pass
            else:
                delay=max(error.retry,60 if error.code in (401,403,429) else 8)
                with db:
                    db.execute("update goals set retry=?,uncertain=? where id=?",(now+delay,int(new and (error.code==0 or error.code>=500)),key))
                    if error.code in (401,403,429):meta(db,"telegram_resume",now+delay)
                LOG.warning("Telegram HTTP %s, gol %s",error.code,key)
                return
        with db:db.execute("update goals set msg=?,sent=?,uncertain=0,retry=0 where id=?",(mid,text,key))
        LOG.info("Gol %s %sx%s, mensagem %s",r["game"],r["h"],r["a"],mid)

def run():
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    agenda=json.loads((BASE/"agenda.json").read_text())
    cfg=json.loads(Path("/run/nione-config.json").read_text())
    lock=open(DB.parent/"sender.lock","a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    db=connect(DB);setup(db,agenda);net=Transport(cfg)
    finish_by=max(stamp(f["kickoffUtc"]) for f in agenda["fixtures"])+6*3600
    if time.time()>=finish_by:
        status_event(db,"status","encerrado")
        while True:time.sleep(3600)
    try:
        net.validate()
    except Remote as exc:
        verified=db.execute("select value from meta where key='channel_verified'").fetchone()
        if not verified or exc.code in (400,401,403,404):raise
        LOG.warning("Telegram temporariamente indisponível, canal já verificado")
    else:
        status_event(db,"channel_verified",int(time.time()))
    try:
        probe=net.goal("fixtures/"+agenda["fixtures"][0]["id"])
    except Remote as exc:
        if exc.code in (401,403):raise
        LOG.warning("Consulta inicial HTTP %s. Iniciando transmissão ao vivo.",exc.code)
    else:
        if probe.get("id")!=agenda["fixtures"][0]["id"]:raise RuntimeError("Partida de controle inválida")
        status_event(db,"last_success",int(time.time()))
    inbox=queue.Queue(1024)
    stream=Stream(net,agenda["fixtures"],inbox)
    all_games=stream.fixtures.copy()
    threads=[threading.Thread(target=ws_recuperacao.run,args=(stream,cfg["goal"]),daemon=True),
             threading.Thread(target=poll_rest,args=(net,inbox),daemon=True),
             threading.Thread(target=profile_names,args=(net,),daemon=True)]
    for t in threads:t.start()
    LOG.info("Seleção verificada: %d jogos, @Nione_norficbot autorizado em @%s.",len(all_games),CHANNEL)
    tick=watch=0
    while True:
        try:kind,value=inbox.get(timeout=1)
        except queue.Empty:kind,value=None,None
        now=int(time.time())
        if now>=finish_by:
            with stream.lock:stream.fixtures={}
            status_event(db,"status","encerrado")
            while True:time.sleep(3600)
        if not all(t.is_alive() for t in threads):raise RuntimeError("Coletor encerrado")
        with db:
            if kind=="stream_status":
                for key,v in zip(("ws_online","ws_subscriptions","ws_limit"),value):meta(db,key,v)
            if kind=="score":
                ingest(db,value,now);meta(db,"last_observed",now)
            if kind=="rest":meta(db,"last_success",value)
            if now>=tick:
                meta(db,"heartbeat",now);tick=now+10
        if now>=watch:
            wanted={r[0] for r in db.execute("select api_id from selected_games where not confirmed_final and kickoff>?",(now-6*3600,))}
            with stream.lock:stream.fixtures={mid:f for mid,f in all_games.items() if mid in wanted}
            watch=now+5
        deliver(db,net)

if __name__=="__main__":
    run()
