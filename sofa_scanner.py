#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LIVE-сканер v4 (value) на данных Sofascore: удары, xG, моменты, график давления, угловые, кэфы.
Обновляется с той же частотой, что и сам Sofascore (по его заголовкам Cache-Control).
Своя база SQLite, сигналы в Telegram. Только стандартный Python 3 (a-Shell на iOS).

  python3 sofa_scanner.py setup    — ввести токен Telegram и банк (один раз)
  python3 sofa_scanner.py test     — проверка: видит ли матчи и статистику + тест Telegram
  python3 sofa_scanner.py          — запуск
  python3 sofa_scanner.py report   — сколько сигналов зашло + ROI и CLV value-ставок

VALUE: модель считает вероятность голов/исхода по темпу xG, минуте и счёту,
смешивает с рынком и сообщает, когда кэф выше справедливого (EV > 0).
Каждая value-ставка автоматически пишется в журнал «на бумаге» и рассчитывается сама.
"""
import math
import gzip, json, os, queue, sqlite3, sys, threading, time, urllib.error, urllib.parse, urllib.request
from collections import deque
from datetime import datetime

# ======================= НАСТРОЙКИ =======================
TG_TOKEN = ""            # токен бота от @BotFather. Пусто = сигналы только на экране
MAX_RPS = 2.0            # не больше N запросов в секунду (выше — риск блокировки IP)
FLOOR = {"live": 3, "stats": 15, "graph": 20, "odds": 30}   # не чаще, даже если Sofascore разрешает
LEAGUE_FILTER = []       # части названий турниров/стран, напр. ["England", "Spain"]; пусто = все
SKIP_WORDS = ["esoccer", "cyber", "simulated", "e-football", "efootball", "virtual"]
WATCH_MIN, WATCH_MAX = 10, 88                  # подробную статистику смотрим в этом диапазоне минут

PRESS_AVG, PRESS_MIN = 30, 8     # ДАВЛЕНИЕ: средний momentum за последние 8 мин >= 30
XG_GAP = 1.2                     # НАЗРЕЛ: xG команды - её голы >= 1.2
XG_SURGE, XG_SURGE_WIN = 0.5, 600            # РЫВОК: +0.5 xG за 10 мин
TB_MIN, TB_MAX, TB_MAX_GOALS, TB_XG, TB_SOT = 50, 80, 1, 1.6, 8
TM_MIN, TM_MAX_GOALS, TM_XG, TM_SOT = 65, 1, 0.6, 3
ODDS_DROP, ODDS_WINDOW, ODDS_RANGE = 10, 240, (1.30, 8.0)
COOLDOWN = 600

# --- VALUE-модель ---
BANK = 10000             # ваш банк (для расчёта суммы ставки)
EV_MIN = 6               # сообщать, если ожидаемая доходность >= 6%
VALUE_ODDS = (1.40, 4.00)
VALUE_MIN, VALUE_MAX = 15, 85
BLEND = 0.5              # доля модели в оценке (остальное — рынок). Больше = смелее, рискованнее
PRIOR_GOALS = 2.6        # средний тотал за 90 мин (априори)
PRIOR_W = 30             # «вес» априори в минутах: чем меньше, тем быстрее верим xG матча
KELLY_FRAC, MAX_STAKE = 0.25, 0.02   # четверть Келли, не больше 2% банка
# =========================================================

API_HOSTS = ["https://www.sofascore.com/api/v1", "https://api.sofascore.com/api/v1"]
DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(DIR, "sofa.db")
CFG_FILE = os.path.join(DIR, "sofa_cfg.json")
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1")
C = {"r": "\033[91m", "g": "\033[92m", "y": "\033[93m", "b": "\033[94m",
     "m": "\033[95m", "c": "\033[96m", "x": "\033[0m", "B": "\033[1m"}
STYLE = {"ГОЛ": ("g", "⚽"), "ДАВЛЕНИЕ": ("r", "🔥"), "НАЗРЕЛ": ("m", "🎯"), "РЫВОК": ("m", "⚡"),
         "ТБ": ("y", "📈"), "ТМ": ("b", "📉"), "КЭФ": ("c", "💥"), "VALUE": ("g", "💰")}


# ---------------------- сеть ----------------------
class Blocked(Exception):
    pass


class NoData(Exception):
    pass


class Net:
    def __init__(self):
        self.last_req, self.pause_until, self.count, self.kb = 0.0, 0.0, 0, 0.0
        self.host = 0

    def get(self, path):
        """Пробует адреса Sofascore по очереди; при 403 переключается на следующий."""
        for attempt in range(len(API_HOSTS)):
            try:
                return self.get_one(API_HOSTS[self.host] + path)
            except Blocked:
                if attempt == len(API_HOSTS) - 1:
                    self.pause_until = time.time() + 60
                    raise Blocked("Sofascore ответил 403 на всех адресах — пауза 60 с")
                self.host = (self.host + 1) % len(API_HOSTS)

    def get_one(self, url):
        """-> (json, max_age). Соблюдает MAX_RPS и паузы после блокировок."""
        wait = max(self.pause_until - time.time(), self.last_req + 1 / MAX_RPS - time.time())
        if wait > 0:
            time.sleep(wait)
        self.last_req = time.time()
        req = urllib.request.Request(url, headers={
            "User-Agent": UA, "Accept": "application/json, text/plain, */*", "Accept-Encoding": "gzip",
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8", "Cache-Control": "no-cache",
            "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty",
            "Referer": "https://www.sofascore.com/", "Origin": "https://www.sofascore.com"})
        self.count += 1
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = r.read()
                cc = r.headers.get("Cache-Control", "")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise NoData(url)
            if e.code == 403:
                raise Blocked(url)
            if e.code == 429:
                self.pause_until = time.time() + 60
                raise Blocked("Sofascore: слишком часто (429) — пауза 60 с")
            raise
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        self.kb += len(raw) / 1024
        max_age = 0
        for part in cc.split(","):
            part = part.strip()
            if part.startswith("max-age="):
                try:
                    max_age = int(part.split("=")[1])
                except ValueError:
                    pass
        return json.loads(raw.decode("utf-8")), max_age


# ---------------------- разбор ----------------------
def parse_live(ev, now):
    cat = (ev.get("tournament") or {}).get("category") or {}
    league = f"{cat.get('name', '')}. {(ev.get('tournament') or {}).get('name', '')}".strip(". ")
    t = ev.get("time") or {}
    st = ev.get("status") or {}
    minute = None
    if st.get("type") == "inprogress":
        if st.get("code") == 31 or str(st.get("description", "")).lower() in ("halftime", "перерыв"):
            minute = 45
        elif t.get("currentPeriodStartTimestamp"):
            minute = int((t.get("initial") or 0) / 60 + (now - t["currentPeriodStartTimestamp"]) / 60) + 1
            cap = int((t.get("max") or 5400) / 60) + (t.get("extra") or 0) // 60 + 15
            minute = max(1, min(minute, cap))
    slug, cid = ev.get("slug"), ev.get("customId")
    return {
        "id": ev["id"], "t1": (ev.get("homeTeam") or {}).get("name", "?"),
        "t2": (ev.get("awayTeam") or {}).get("name", "?"), "league": league,
        "s1": int((ev.get("homeScore") or {}).get("current") or 0),
        "s2": int((ev.get("awayScore") or {}).get("current") or 0),
        "minute": minute, "status": st.get("description", ""),
        "url": f"https://www.sofascore.com/{slug}/{cid}#id:{ev['id']}" if slug and cid else "",
    }


STAT_KEYS = {"xg": ("expectedgoals", "expected goals"), "sot": ("shotsongoal", "shots on target"),
             "shots": ("totalshotsongoal", "total shots"), "corners": ("cornerkicks", "corner kicks"),
             "bigch": ("bigchancecreated", "big chances")}


def parse_stats(d):
    out = {}
    blocks = d.get("statistics") or []
    block = next((b for b in blocks if b.get("period") == "ALL"), blocks[0] if blocks else None)
    if not block:
        return None
    for g in block.get("groups") or []:
        for it in g.get("statisticsItems") or []:
            k, n = str(it.get("key", "")).lower(), str(it.get("name", "")).lower()
            for name, (key, label) in STAT_KEYS.items():
                if name not in out and (k == key or n == label):
                    def val(side):
                        v = it.get(side + "Value")
                        if v is None:
                            v = str(it.get(side, "0")).split("/")[0].split("(")[0].replace("%", "").strip()
                        try:
                            return float(v)
                        except (TypeError, ValueError):
                            return 0.0
                    out[name] = (val("home"), val("away"))
    return out or None


def parse_graph(d, minute):
    pts = [p for p in d.get("graphPoints") or [] if minute is None or p.get("minute", 0) <= minute]
    last = [p.get("value", 0) for p in pts[-PRESS_MIN:]]
    return (sum(last) / len(last)) if last else None


def frac(v):
    if v is None:
        return None
    try:
        if "/" in str(v):
            a, b = str(v).split("/")
            return round(float(a) / float(b) + 1, 2)
        return round(float(v), 2)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def parse_odds(d):
    o = {"p1": None, "x": None, "p2": None, "tline": None, "tover": None, "tunder": None}
    best = 99
    for m in d.get("markets") or []:
        name = str(m.get("marketName", "")).lower()
        ch = {str(c.get("name")): frac(c.get("fractionalValue") or c.get("decimalValue"))
              for c in m.get("choices") or [] if not c.get("suspended")}
        if m.get("marketId") == 1 or name in ("full time", "1x2"):
            o["p1"], o["x"], o["p2"] = ch.get("1"), ch.get("X"), ch.get("2")
        elif "goals" in name and m.get("choiceGroup") and ch.get("Over"):
            if abs(ch["Over"] - 1.9) < best:
                best = abs(ch["Over"] - 1.9)
                o["tline"], o["tover"], o["tunder"] = str(m["choiceGroup"]), ch["Over"], ch.get("Under")
    return o


# ---------------------- модель ----------------------
def pois(k, lam):
    return math.exp(-lam) * lam ** k / math.factorial(k)


def p_at_least(n, lam):
    if n <= 0:
        return 1.0
    return max(0.0, 1 - sum(pois(k, lam) for k in range(n)))


def model(m):
    """Ожидаемые оставшиеся голы хозяев/гостей по темпу xG (со сглаживанием априори)."""
    st, minute = m.get("st") or {}, m["minute"] or 0
    if "xg" in st:
        xh, xa = st["xg"]
    elif "sot" in st:   # нет xG в лиге — грубая оценка по ударам
        sh = st.get("shots", st["sot"])
        xh = st["sot"][0] * 0.3 + max(0, sh[0] - st["sot"][0]) * 0.05
        xa = st["sot"][1] * 0.3 + max(0, sh[1] - st["sot"][1]) * 0.05
    else:
        return None
    rate = (PRIOR_GOALS / 90 * PRIOR_W + xh + xa) / (PRIOR_W + minute)
    if minute >= 60:
        rate *= 1.1                     # в концовке голов в среднем больше
    lam = rate * max(1, 94 - minute)
    share = (0.53 * 1.0 + xh) / (1.0 + xh + xa)
    return lam * share, lam * (1 - share)


def p_1x2(s1, s2, lh, la):
    ph = pd = pa = 0.0
    for i in range(11):
        for j in range(11):
            p = pois(i, lh) * pois(j, la)
            a, b = s1 + i, s2 + j
            if a > b:
                ph += p
            elif a == b:
                pd += p
            else:
                pa += p
    return ph, pd, pa


def devig(odds):
    inv = [1 / o for o in odds]
    return [i / sum(inv) for i in inv]


def value_bets(m):
    """-> список (market, selection, line, odd, p_model, p_mkt, p, ev)."""
    o, lams = m.get("odds") or {}, model(m)
    if not lams or not o:
        return []
    lh, la = lams
    out = []
    if o.get("p1") and o.get("x") and o.get("p2"):
        pm = p_1x2(m["s1"], m["s2"], lh, la)
        mk = devig([o["p1"], o["x"], o["p2"]])
        for sel, odd, a, b in (("П1", o["p1"], pm[0], mk[0]), ("X", o["x"], pm[1], mk[1]),
                               ("П2", o["p2"], pm[2], mk[2])):
            out.append(("1X2", sel, "", odd, a, b))
    line = o.get("tline")
    if line and o.get("tover") and o.get("tunder"):
        try:
            L = float(line)
        except ValueError:
            L = None
        if L is not None and L % 1 == 0.5:
            need = int(L - (m["s1"] + m["s2"]) + 0.5)
            if need > 0:
                po = p_at_least(need, lh + la)
                mk = devig([o["tover"], o["tunder"]])
                out.append(("Тотал", "ТБ", line, o["tover"], po, mk[0]))
                out.append(("Тотал", "ТМ", line, o["tunder"], 1 - po, mk[1]))
    res = []
    for market, sel, line, odd, pmod, pmkt in out:
        p = BLEND * pmod + (1 - BLEND) * pmkt
        res.append((market, sel, line, odd, pmod, pmkt, p, (p * odd - 1) * 100))
    return res


# ---------------------- база ----------------------
def db_open():
    db = sqlite3.connect(DB_FILE)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS matches(id INTEGER PRIMARY KEY, t1 TEXT, t2 TEXT, league TEXT,
        first_ts REAL, last_ts REAL, minute INT, s1 INT, s2 INT, status TEXT);
    CREATE TABLE IF NOT EXISTS stats(ts REAL, id INT, minute INT, s1 INT, s2 INT, xg1 REAL, xg2 REAL,
        sot1 INT, sot2 INT, sh1 INT, sh2 INT, c1 INT, c2 INT, bc1 INT, bc2 INT, mom REAL);
    CREATE TABLE IF NOT EXISTS odds(ts REAL, id INT, minute INT, s1 INT, s2 INT,
        p1 REAL, x REAL, p2 REAL, tline TEXT, tover REAL, tunder REAL);
    CREATE INDEX IF NOT EXISTS stats_id ON stats(id, ts);
    CREATE INDEX IF NOT EXISTS odds_id ON odds(id, ts);
    CREATE TABLE IF NOT EXISTS signals(ts REAL, id INT, kind TEXT, side TEXT, minute INT,
        s1 INT, s2 INT, text TEXT);
    CREATE TABLE IF NOT EXISTS bets(ts REAL, id INT, match TEXT, market TEXT, sel TEXT, line TEXT,
        odd REAL, p REAL, ev REAL, stake REAL, minute INT, s1 INT, s2 INT,
        close_odd REAL, fs1 INT, fs2 INT, result TEXT, pnl REAL, UNIQUE(id, market, sel, line));
    """)
    return db


def load_cfg():
    try:
        with open(CFG_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cfg(cfg):
    with open(CFG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)


# ---------------------- Telegram ----------------------
class Telegram:
    def __init__(self, cfg):
        self.cfg, self.q, self.ok = cfg, queue.Queue(), bool(TG_TOKEN)
        if self.ok:
            threading.Thread(target=self.worker, daemon=True).start()

    def api(self, method, **params):
        data = urllib.parse.urlencode(params).encode()
        with urllib.request.urlopen(f"https://api.telegram.org/bot{TG_TOKEN}/{method}",
                                    data=data, timeout=20) as r:
            return json.loads(r.read().decode())

    def chat_id(self):
        if self.cfg.get("chat_id"):
            return self.cfg["chat_id"]
        for u in reversed(self.api("getUpdates").get("result") or []):
            msg = u.get("message") or u.get("channel_post") or {}
            if msg.get("chat", {}).get("id"):
                self.cfg["chat_id"] = msg["chat"]["id"]
                save_cfg(self.cfg)
                return self.cfg["chat_id"]
        return None

    def send(self, text):
        if self.ok:
            self.q.put(text)

    def worker(self):
        warned = False
        while True:
            text = self.q.get()
            try:
                cid = self.chat_id()
                if not cid:
                    if not warned:
                        print(f"{C['y']}Telegram: напишите боту любое сообщение{C['x']}")
                        warned = True
                    continue
                self.api("sendMessage", chat_id=cid, text=text, disable_web_page_preview="true")
                time.sleep(1.1)
            except Exception as e:
                print(f"{C['y']}Telegram: ошибка ({e}){C['x']}")


# ---------------------- сканер ----------------------
class Scanner:
    def __init__(self, net, db, tg):
        self.net, self.db, self.tg = net, db, tg
        self.m = {}            # id -> матч (live + stats + odds)
        self.due = {}          # (id, kind) -> время следующего запроса
        self.nostats = {}      # id -> до какого времени не спрашивать (нет статистики)
        self.xg_hist = {}      # id -> deque[(ts, xg1, xg2)]
        self.odds_hist = {}    # id -> deque[(ts, odds)]
        self.cool = {}
        self.next_live = 0
        self.frozen = set()     # матчи, где после ставки был гол (CLV больше не обновляем)

    # --- сигналы ---
    def signal(self, m, kind, text, side=""):
        key = (m["id"], kind, side)
        if time.time() - self.cool.get(key, 0) < COOLDOWN:
            return
        self.cool[key] = time.time()
        col, emo = STYLE.get(kind, ("x", ""))
        st = m.get("st") or {}
        line = ""
        if st:
            g = lambda k: st.get(k, (0, 0))
            line = (f"xG {g('xg')[0]:.2f}-{g('xg')[1]:.2f} · удары {g('shots')[0]:.0f}-{g('shots')[1]:.0f} "
                    f"(в створ {g('sot')[0]:.0f}-{g('sot')[1]:.0f}) · угл {g('corners')[0]:.0f}-{g('corners')[1]:.0f}"
                    f" · моменты {g('bigch')[0]:.0f}-{g('bigch')[1]:.0f}")
        o = m.get("odds") or {}
        odds = ""
        if o.get("p1"):
            odds = f"П1 {o['p1']} · X {o['x']} · П2 {o['p2']}"
            if o.get("tline"):
                odds += f" · ТБ{o['tline']} {o['tover']} / ТМ {o['tunder']}"
        head = f"{m['t1']} {m['s1']}:{m['s2']} {m['t2']}"
        print(f"\a{C[col]}{C['B']}[{kind}] {m['minute']}'{C['x']} {head}  ({m['league']})\n"
              f"      {C[col]}{text}{C['x']}" + (f"\n      {line}" if line else "")
              + (f"\n      {odds}" if odds else ""))
        msg = f"{emo} {kind} · {m['minute']}'\n{head}\n{m['league']}\n{text}"
        msg += (f"\n{line}" if line else "") + (f"\n{odds}" if odds else "") + (f"\n{m['url']}" if m["url"] else "")
        self.tg.send(msg)
        self.db.execute("INSERT INTO signals VALUES(?,?,?,?,?,?,?,?)",
                        (time.time(), m["id"], kind, side, m["minute"], m["s1"], m["s2"], text))

    def wanted(self, m):
        low = m["league"].lower()
        if any(w in low for w in SKIP_WORDS):
            return False
        if LEAGUE_FILTER and not any(w.lower() in low for w in LEAGUE_FILTER):
            return False
        return True

    # --- live-список ---
    def poll_live(self):
        d, age = self.net.get("/sport/football/events/live")
        now = time.time()
        self.next_live = now + max(FLOOR["live"], age)
        seen = set()
        for ev in d.get("events") or []:
            try:
                new = parse_live(ev, now)
            except Exception:
                continue
            if not self.wanted(new):
                continue
            seen.add(new["id"])
            old = self.m.get(new["id"])
            if old:
                if new["s1"] + new["s2"] > old["s1"] + old["s2"]:
                    who = new["t1"] if new["s1"] > old["s1"] else new["t2"]
                    old.update(new)
                    self.signal(old, "ГОЛ", f"Забил: {who}", side=f"{new['s1']}-{new['s2']}")
                    self.odds_hist.pop(new["id"], None)       # кэфы после гола — с чистого листа
                    self.frozen.add(new["id"])
                    self.due[(new["id"], "stats")] = 0         # сразу обновить статистику
                old.update(new)
            else:
                self.m[new["id"]] = new
            self.db.execute("""INSERT INTO matches VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET last_ts=excluded.last_ts, minute=excluded.minute,
                s1=excluded.s1, s2=excluded.s2, status=excluded.status""",
                            (new["id"], new["t1"], new["t2"], new["league"], now, now,
                             new["minute"], new["s1"], new["s2"], new["status"]))
        for mid in [k for k in self.m if k not in seen]:
            self.settle(self.m[mid])
            self.m.pop(mid)
            self.frozen.discard(mid)
            for k in ("stats", "graph", "odds"):
                self.due.pop((mid, k), None)
            self.xg_hist.pop(mid, None)
            self.odds_hist.pop(mid, None)
        self.db.commit()
        return len(seen)

    # --- какой подробный запрос сделать следующим ---
    def next_task(self):
        now, best, best_score = time.time(), None, None
        for mid, m in self.m.items():
            if m["minute"] is None or not (WATCH_MIN <= m["minute"] <= WATCH_MAX):
                continue
            if self.nostats.get(mid, 0) > now:
                continue
            # приоритет: 2-й тайм, близкий счёт, мало голов
            prio = (m["minute"] >= 45) * 2 + (abs(m["s1"] - m["s2"]) <= 1) * 2 + (m["s1"] + m["s2"] <= 1)
            for kind in ("stats", "graph", "odds"):
                due = self.due.get((mid, kind), 0)
                if due > now:
                    continue
                score = (now - due if due else 1e6) + prio * 30
                if best_score is None or score > best_score:
                    best, best_score = (mid, kind), score
        return best

    def run_task(self, mid, kind):
        m = self.m[mid]
        path = {"stats": f"/event/{mid}/statistics", "graph": f"/event/{mid}/graph",
                "odds": f"/event/{mid}/odds/1/all"}[kind]
        try:
            d, age = self.net.get(path)
        except NoData:
            if kind == "stats":
                self.nostats[mid] = time.time() + 600      # в этой лиге статистики нет
            self.due[(mid, kind)] = time.time() + 300
            return
        self.due[(mid, kind)] = time.time() + max(FLOOR[kind], age)
        if kind == "stats":
            st = parse_stats(d)
            if st:
                m["st"] = st
                self.after_stats(m)
        elif kind == "graph":
            m["mom"] = parse_graph(d, m["minute"])
            self.after_graph(m)
        else:
            m["odds"] = parse_odds(d)
            self.after_odds(m)
        self.db.commit()

    def after_stats(self, m):
        now, st = time.time(), m["st"]
        g = lambda k: st.get(k, (0, 0))
        self.db.execute("INSERT INTO stats VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (now, m["id"], m["minute"], m["s1"], m["s2"], *g("xg"), *g("sot"), *g("shots"),
                         *g("corners"), *g("bigch"), m.get("mom")))
        minute, goals = m["minute"] or 0, m["s1"] + m["s2"]
        xg, sot, bc = g("xg"), g("sot"), g("bigch")
        sides = (("home", 0, m["t1"], m["s1"], m["s2"]), ("away", 1, m["t2"], m["s2"], m["s1"]))
        for side, i, name, mine, theirs in sides:
            if xg[i] - mine >= XG_GAP and mine <= theirs and minute <= 85:
                self.signal(m, "НАЗРЕЛ", f"{name}: xG {xg[i]:.2f}, а забито {mine} — гол назрел", side)
        h = self.xg_hist.setdefault(m["id"], deque())
        h.append((now, xg[0], xg[1]))
        while h and now - h[0][0] > XG_SURGE_WIN:
            h.popleft()
        if len(h) >= 2:
            for side, i, name, mine, theirs in sides:
                d = xg[i] - h[0][1 + i]
                if d >= XG_SURGE and mine <= theirs:
                    self.signal(m, "РЫВОК", f"{name}: +{d:.2f} xG за {max(1, round((now - h[0][0]) / 60))} мин", side)
        if TB_MIN <= minute <= TB_MAX and goals <= TB_MAX_GOALS and \
                (xg[0] + xg[1] >= TB_XG or sot[0] + sot[1] >= TB_SOT or bc[0] + bc[1] >= 3):
            self.signal(m, "ТБ", f"Голов {goals}, но xG {xg[0] + xg[1]:.2f}, в створ {sot[0] + sot[1]:.0f}, "
                                 f"моментов {bc[0] + bc[1]:.0f}")
        if minute >= TM_MIN and goals <= TM_MAX_GOALS and xg[0] + xg[1] <= TM_XG and sot[0] + sot[1] <= TM_SOT:
            self.signal(m, "ТМ", f"Пустая игра: xG {xg[0] + xg[1]:.2f}, в створ {sot[0] + sot[1]:.0f}")

    def after_graph(self, m):
        mom, minute = m.get("mom"), m["minute"] or 0
        if mom is None or not (20 <= minute <= 85):
            return
        for side, sign, name, mine, theirs in (("home", 1, m["t1"], m["s1"], m["s2"]),
                                               ("away", -1, m["t2"], m["s2"], m["s1"])):
            if mom * sign >= PRESS_AVG and mine <= theirs:
                self.signal(m, "ДАВЛЕНИЕ", f"{name} давит последние {PRESS_MIN} мин "
                                           f"(momentum {abs(mom):.0f}) и не выигрывает", side)

    def settle(self, m):
        rows = self.db.execute("SELECT rowid, market, sel, line, odd, stake FROM bets "
                               "WHERE id=? AND result IS NULL", (m["id"],)).fetchall()
        for rowid, market, sel, line, odd, stake in rows:
            f1, f2 = m["s1"], m["s2"]
            if market == "1X2":
                win = (sel == "П1" and f1 > f2) or (sel == "X" and f1 == f2) or (sel == "П2" and f1 < f2)
            else:
                win = (f1 + f2 > float(line)) == (sel == "ТБ")
            pnl = stake * (odd - 1) if win else -stake
            self.db.execute("UPDATE bets SET fs1=?, fs2=?, result=?, pnl=? WHERE rowid=?",
                            (f1, f2, "WIN" if win else "LOSE", round(pnl, 2), rowid))
            self.tg.send(f"{'✅' if win else '❌'} {m['t1']} {f1}:{f2} {m['t2']}\n"
                         f"{sel}{(' ' + line) if line else ''} @ {odd}: {pnl:+.0f}")
        self.db.commit()

    def check_value(self, m):
        o = m.get("odds") or {}
        cur = {("1X2", "П1", ""): o.get("p1"), ("1X2", "X", ""): o.get("x"), ("1X2", "П2", ""): o.get("p2"),
               ("Тотал", "ТБ", o.get("tline")): o.get("tover"), ("Тотал", "ТМ", o.get("tline")): o.get("tunder")}
        if m["id"] not in self.frozen:                       # CLV: последний кэф до гола/конца
            for (mk, sel, line), odd in cur.items():
                if odd:
                    self.db.execute("UPDATE bets SET close_odd=? WHERE id=? AND market=? AND sel=? "
                                    "AND line=? AND result IS NULL", (odd, m["id"], mk, sel, line or ""))
        minute = m["minute"] or 0
        if not (VALUE_MIN <= minute <= VALUE_MAX) or o.get("_stale"):
            return
        for market, sel, line, odd, pmod, pmkt, p, ev in value_bets(m):
            if ev < EV_MIN or not (VALUE_ODDS[0] <= odd <= VALUE_ODDS[1]):
                continue
            kelly = (p * odd - 1) / (odd - 1) * KELLY_FRAC
            stake = round(BANK * min(MAX_STAKE, max(0.0, kelly)), 0)
            cur = self.db.execute("INSERT OR IGNORE INTO bets VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (time.time(), m["id"], f"{m['t1']} - {m['t2']}", market, sel, line or "",
                                   odd, round(p, 4), round(ev, 1), stake, minute, m["s1"], m["s2"],
                                   odd, None, None, None, None))
            if cur.rowcount:
                min_odd = round((1 + EV_MIN / 100) / p, 2)
                self.cool.pop((m["id"], "VALUE", sel), None)
                self.signal(m, "VALUE", f"{sel}{(' ' + line) if line else ''} @ {odd} · "
                            f"наша вероятность {p * 100:.0f}% (модель {pmod * 100:.0f}%, рынок {pmkt * 100:.0f}%)\n"
                            f"EV +{ev:.0f}% · ставка {stake:.0f} ({stake / BANK * 100:.1f}% банка)\n"
                            f"На Фонбете брать, только если кэф ≥ {min_odd}", sel)

    def after_odds(self, m):
        now, o = time.time(), m["odds"]
        self.check_value(m)
        self.db.execute("INSERT INTO odds VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (now, m["id"], m["minute"], m["s1"], m["s2"], o["p1"], o["x"], o["p2"],
                         o["tline"], o["tover"], o["tunder"]))
        h = self.odds_hist.setdefault(m["id"], deque())
        h.append((now, o))
        while h and now - h[0][0] > ODDS_WINDOW:
            h.popleft()
        if len(h) < 2 or now - h[0][0] < ODDS_WINDOW * 0.5:
            return
        old = h[0][1]
        for side, f, name in (("home", "p1", m["t1"]), ("away", "p2", m["t2"])):
            a, b = old.get(f), o.get(f)
            if a and b and ODDS_RANGE[0] <= b <= ODDS_RANGE[1]:
                drop = (a - b) / a * 100
                if drop >= ODDS_DROP:
                    self.signal(m, "КЭФ", f"Кэф на {name}: {a} → {b} (−{drop:.0f}%) "
                                          f"за {round((now - h[0][0]) / 60)} мин без гола", side)

    def loop(self):
        last_status = 0
        while True:
            try:
                if time.time() >= self.next_live:
                    n = self.poll_live()
                    if time.time() - last_status > 60:
                        last_status = time.time()
                        watched = sum(1 for m in self.m.values() if m.get("st"))
                        print(f"— {datetime.now():%H:%M:%S} live: {n}, со статистикой: {watched}, "
                              f"запросов: {self.net.count}, трафик {self.net.kb / 1024:.1f} МБ")
                task = self.next_task()
                if task:
                    self.run_task(*task)
                else:
                    time.sleep(0.3)
            except Blocked as e:
                print(f"{C['y']}{e}{C['x']}")
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                print(f"{C['y']}Сеть: {e} — повтор через 10 с{C['x']}")
                time.sleep(10)
            except Exception as e:
                print(f"{C['y']}Сбой: {e!r}{C['x']}")
                time.sleep(2)


# ---------------------- режимы ----------------------
def run():
    cfg = load_cfg()
    tg = Telegram(cfg)
    sc = Scanner(Net(), db_open(), tg)
    print(f"{C['B']}Сканер Sofascore запущен (до {MAX_RPS} запр/с). Ctrl+C — выход.{C['x']}")
    tg.send("✅ Сканер Sofascore запущен")
    sc.loop()


def test():
    net, probe, ok = Net(), {}, True
    print("1) Live-матчи…")
    for h in API_HOSTS:
        try:
            net.get_one(h + "/sport/football/events/live")
            print(f"   {C['g']}{h} — доступен{C['x']}")
        except Blocked:
            print(f"   {C['y']}{h} — 403, не пускает{C['x']}")
        except Exception as e:
            print(f"   {C['y']}{h} — ошибка: {e}{C['x']}")
        time.sleep(1)
    try:
        d, age = net.get("/sport/football/events/live")
    except Exception as e:
        print(f"{C['r']}   Не получилось: {e}{C['x']}")
        print("   Откройте sofascore.com в Safari — сайт открывается? Напишите результат в чат.")
        return
    probe["live"] = (d.get("events") or [])[:3]
    now = time.time()
    ms = [parse_live(e, now) for e in d.get("events") or []]
    print(f"   Матчей: {len(ms)}, Sofascore разрешает обновлять раз в {age or '?'} с")
    for m in ms[:5]:
        print(f"   • {m['minute']}' {m['t1']} {m['s1']}:{m['s2']} {m['t2']}  ({m['league']})")
    cand = [m for m in ms if m["minute"] and m["minute"] >= 20 and not any(w in m["league"].lower() for w in SKIP_WORDS)]
    print("2) Статистика, график давления, кэфы…")
    for m in cand[:8]:
        try:
            st, a1 = net.get(f"/event/{m['id']}/statistics")
        except NoData:
            continue
        probe["stats"] = st
        s = parse_stats(st)
        print(f"   {m['t1']} – {m['t2']}: {s}  (обновление раз в {a1 or '?'} с)")
        try:
            gr, a2 = net.get(f"/event/{m['id']}/graph")
            probe["graph"] = gr
            print(f"   momentum за 8 мин: {parse_graph(gr, m['minute'])}  (раз в {a2 or '?'} с)")
        except NoData:
            print("   графика давления нет")
        try:
            od, a3 = net.get(f"/event/{m['id']}/odds/1/all")
            probe["odds"] = od
            print(f"   кэфы: {parse_odds(od)}  (раз в {a3 or '?'} с)")
        except NoData:
            print("   кэфов нет")
        ok = bool(s and "xg" in s or s and "shots" in s)
        break
    else:
        print("   Ни у одного матча нет статистики (бывает, если сейчас мало live-игр)")
        ok = False
    if not ok:
        with open(os.path.join(DIR, "sofa_probe.json"), "w", encoding="utf-8") as f:
            json.dump(probe, f, ensure_ascii=False)
        print(f"{C['y']}   Пришлите в чат файл sofa_probe.json{C['x']}")
    else:
        print(f"{C['g']}   Разбор работает.{C['x']}")
    print("3) Telegram…")
    if not TG_TOKEN:
        print("   TG_TOKEN не задан — пропускаю.")
        return
    tg = Telegram(load_cfg())
    cid = tg.chat_id()
    if not cid:
        print(f"{C['y']}   Напишите своему боту любое сообщение и повторите test.{C['x']}")
    else:
        tg.api("sendMessage", chat_id=cid, text="✅ Тест: сканер Sofascore на связи")
        print(f"{C['g']}   Тестовое сообщение отправлено.{C['x']}")


def report_bets(db):
    rows = db.execute("SELECT market, sel, odd, close_odd, stake, result, pnl, ev FROM bets "
                      "WHERE result IS NOT NULL").fetchall()
    openn = db.execute("SELECT COUNT(*) FROM bets WHERE result IS NULL").fetchone()[0]
    print(f"\nVALUE-ставки (на бумаге): рассчитано {len(rows)}, в игре {openn}")
    if not rows:
        return
    groups = {}
    for market, sel, odd, close, stake, result, pnl, ev in rows:
        for key in ("ВСЕ", f"{market} {sel}"):
            g = groups.setdefault(key, [0, 0, 0.0, 0.0, [], []])
            g[0] += 1
            g[1] += result == "WIN"
            g[2] += stake
            g[3] += pnl
            g[4].append(odd / close - 1 if close else 0)
            g[5].append(ev)
    print(f"{'Рынок':<12}{'ставок':>7}{'заход':>7}{'ROI':>8}{'CLV':>7}{'ожид.EV':>9}")
    for k in sorted(groups, key=lambda x: (x != "ВСЕ", x)):
        n, w, st, pnl, clv, ev = groups[k]
        print(f"{k:<12}{n:>7}{w / n * 100:>6.0f}%{(pnl / st * 100 if st else 0):>+7.1f}%"
              f"{sum(clv) / n * 100:>+6.1f}%{sum(ev) / n:>+8.1f}%")
    print("CLV > 0 стабильно — главный признак, что модель обыгрывает рынок (видно раньше ROI).")
    print("Судить о ROI можно от ~300 ставок; на 30–50 ставках это в основном везение.")


def report():
    db = db_open()
    rows = db.execute("""SELECT s.kind, s.side, s.s1, s.s2, m.s1, m.s2 FROM signals s
                         JOIN matches m ON m.id = s.id
                         WHERE m.last_ts < ? AND s.kind NOT IN ('ГОЛ', 'VALUE')""", (time.time() - 900,)).fetchall()
    res = {}
    for kind, side, a1, a2, f1, f2 in rows:
        more = f1 + f2 > a1 + a2
        ok = (not more) if kind == "ТМ" else more if kind == "ТБ" else \
            ((f1 > a1) if side == "home" else (f2 > a2))
        w, n = res.get(kind, (0, 0))
        res[kind] = (w + ok, n + 1)
    if not res:
        print("Пока нет завершённых матчей с сигналами.")
        report_bets(db)
        return
    print("Сигнал       зашло / всего")
    for k, (w, n) in sorted(res.items()):
        print(f"{k:<12} {w} / {n}  ({w / n * 100:.0f}%)")
    print("ТБ — был ещё гол; ТМ — голов больше не было; остальные — забила указанная команда.")
    print("Итог берётся по последнему увиденному счёту — держите сканер до конца матчей.")
    report_bets(db)


def setup():
    cfg = load_cfg()
    print("Настройка. Enter — оставить как есть.\n")
    t = input(f"Токен Telegram-бота{' (уже задан)' if cfg.get('token') else ''}: ").strip()
    if t:
        if ":" not in t:
            print(f"{C['y']}Похоже, это не токен (должен быть вида 123456:ABC...). Не сохраняю.{C['x']}")
        else:
            cfg["token"] = t
            cfg.pop("chat_id", None)
    b = input(f"Ваш банк в рублях [{cfg.get('bank', BANK)}]: ").strip().replace(" ", "")
    if b:
        try:
            cfg["bank"] = float(b)
        except ValueError:
            print(f"{C['y']}Не число — банк не изменён.{C['x']}")
    save_cfg(cfg)
    print(f"{C['g']}Сохранено.{C['x']} Дальше: напишите боту любое сообщение и выполните "
          f"python3 sofa_scanner.py test")


def apply_cfg():
    global TG_TOKEN, BANK
    cfg = load_cfg()
    TG_TOKEN = cfg.get("token") or TG_TOKEN
    BANK = cfg.get("bank") or BANK


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    apply_cfg()
    try:
        {"test": test, "report": report, "setup": setup}.get(cmd, run)()
    except KeyboardInterrupt:
        print("\nВыход.")
