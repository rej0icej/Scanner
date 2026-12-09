#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LIVE-сканер v2: линия Фонбета каждые 2 секунды, своя база SQLite, сигналы в Telegram.
Без платных API и лимитов. Только стандартный Python 3 (a-Shell на iOS, Termux, ПК).

  python3 fonbet_scanner.py setup    — ввести токен Telegram и ключ Highlightly (один раз)
  python3 fonbet_scanner.py hl       — разведка Highlightly (сохранит hl_probe.json)
  python3 fonbet_scanner.py test     — проверка: видит ли матчи + тест Telegram
  python3 fonbet_scanner.py          — запуск сканера
  python3 fonbet_scanner.py report   — сколько сигналов зашло (по своей базе)

Сигналы: ГОЛ, УГЛОВЫЕ (серия угловых у не выигрывающей команды),
КЭФ (падение кэфа на победу без гола = букмекер видит давление),
ТБ (тотал больше: падает кэф на ТБ без гола), ТМ (пустая игра).
"""
import gzip, json, os, queue, re, sqlite3, sys, threading, time, urllib.error, urllib.parse, urllib.request
from collections import deque
from datetime import datetime

# ======================= НАСТРОЙКИ =======================
TG_TOKEN = ""            # токен бота от @BotFather (см. инструкцию). Пусто = без Telegram
INTERVAL = 2             # секунд между обновлениями
FULL_EVERY = 900         # раз в N секунд скачивать линию целиком (остальное — только изменения)
LEAGUE_FILTER = []       # части названий лиг, напр. ["Англия", "Испания"]; пусто = все
SKIP_WORDS = ["кибер", "esports", "fifa", "симуляция"]  # такие «лиги» пропускаем

CORNER_BURST, CORNER_WINDOW = 3, 600          # +3 угловых за 10 мин у команды, которая не выигрывает
ODDS_DROP, ODDS_WINDOW = 10, 180              # кэф на победу упал на 10% за 3 мин без гола
ODDS_RANGE = (1.30, 8.0)
TB_MIN, TB_MAX, TB_MAX_GOALS, TB_DROP, TB_WINDOW = 50, 80, 1, 8, 300   # кэф ТБ упал на 8% за 5 мин
TM_MIN, TM_MAX_GOALS, TM_MAX_CORNERS = 65, 1, 4
COOLDOWN = 600           # тот же сигнал по матчу не чаще раза в 10 мин
# =========================================================

DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(DIR, "fonbet.db")
CFG_FILE = os.path.join(DIR, "fonbet_cfg.json")
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1")
FALLBACK_HOSTS = ["https://line01i.bkfon-resources.com", "https://line02i.bkfon-resources.com",
                  "https://line52w.bk6bba-resources.com", "https://line11w.bkfon-resources.com"]
F_P1, F_X, F_P2 = 921, 922, 923
CYBER_NICK = re.compile(r"\([A-Za-z0-9_.\- ]{3,}\)")
TOTAL_PAIRS = [(930, 931), (1696, 1697), (1727, 1728), (1730, 1731), (1733, 1734)]
C = {"r": "\033[91m", "g": "\033[92m", "y": "\033[93m", "b": "\033[94m",
     "m": "\033[95m", "c": "\033[96m", "x": "\033[0m", "B": "\033[1m"}
KIND_COLOR = {"УДАЛЕНИЕ": "y", "ГОЛ": "g", "ТБ": "y", "ТМ": "b", "УГЛОВЫЕ": "r", "КЭФ": "c"}
EMOJI = {"УДАЛЕНИЕ": "🟥", "ГОЛ": "⚽", "ТБ": "📈", "ТМ": "📉", "УГЛОВЫЕ": "🚩", "КЭФ": "💥"}


def match_minute(m, now=None, start=None):
    """Минута матча из таймера Фонбета: timerSeconds на момент timerUpdateTimestampMsec."""
    now = time.time() if now is None else now
    comment = str(m.get("comment", "")).lower()
    if "перерыв" in comment:
        return 45
    sec, ts = m.get("timerSeconds"), m.get("timerUpdateTimestampMsec")
    if sec is not None and m.get("timerDirection") == 0:   # таймер остановлен
        if start and now - start < 40 * 60:
            return 0                            # матч ещё не начался
        return 45 if int(sec) < 2700 else min(int(sec) // 60, 98)   # перерыв / пауза
    if sec is not None and ts and m.get("timerDirection", 1) == 1:
        el = (int(sec) + max(0.0, now - ts / 1000)) / 60
        if int(sec) >= 2700 or el <= 50:      # таймер 2-го тайма или ещё 1-й тайм
            minute = int(el) + 1
        else:                                  # таймер идёт с начала матча: минус перерыв
            minute = max(46, int(el - 15) + 1)
        return min(minute, 98)
    if sec:
        return int(sec) // 60
    mm = re.search(r"(\d+)\s*(?:мин|')", comment)
    return int(mm.group(1)) if mm else 0


def load_cfg():
    try:
        with open(CFG_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cfg(cfg):
    with open(CFG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)


# ---------------------- сеть ----------------------
def http_get(url, timeout=15):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "application/json, text/plain, */*", "Accept-Encoding": "gzip",
        "Referer": "https://www.fonbet.ru/", "Origin": "https://www.fonbet.ru"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return raw.decode("utf-8", "replace")


def discover_hosts():
    hosts = []
    for u in ("https://www.fonbet.ru/urls.json", "https://fonbet.ru/urls.json"):
        try:
            d = json.loads(http_get(u))
            for k, v in d.items():
                for h in (v if isinstance(v, list) else [v]):
                    if isinstance(h, str) and "line" in (k + h).lower():
                        hosts.append(("https:" + h) if h.startswith("//") else h)
            if hosts:
                break
        except Exception:
            pass
    return list(dict.fromkeys(h.rstrip("/") for h in hosts + FALLBACK_HOSTS))


class Feed:
    PATHS = ["/events/list?lang=ru&scopeMarket=1600&version={v}", "/events/list?lang=ru&version={v}"]

    def __init__(self):
        self.hosts = discover_hosts()
        self.hi, self.pi = 0, 0
        self.version, self.last_full, self.data_kb = 0, 0, 0.0

    def fetch(self):
        full = self.version == 0 or time.time() - self.last_full > FULL_EVERY
        v = 0 if full else self.version
        for _ in range(len(self.hosts) * len(self.PATHS)):
            url = self.hosts[self.hi] + self.PATHS[self.pi].format(v=v)
            try:
                txt = http_get(url)
                d = json.loads(txt)
                self.data_kb += len(txt) / 1024
                if full:
                    self.last_full = time.time()
                self.version = d.get("packetVersion") or self.version
                return d, full
            except Exception as e:
                last = e
                self.pi += 1
                if self.pi >= len(self.PATHS):
                    self.pi, self.hi = 0, (self.hi + 1) % len(self.hosts)
        self.version = 0
        raise RuntimeError(f"Фонбет недоступен: {last}")


# ---------------------- модель линии ----------------------
class Line:
    def __init__(self):
        self.reset()

    def reset(self):
        self.sports, self.events, self.miscs, self.factors, self.blocks = {}, {}, {}, {}, {}

    def apply(self, d, full):
        if full:
            self.reset()
        for s in d.get("sports") or []:
            self.sports[s.get("id")] = s
        for e in d.get("events") or []:
            self.events[e["id"]] = {**self.events.get(e["id"], {}), **e}
        for m in d.get("eventMiscs") or []:
            self.miscs[m["id"]] = {**self.miscs.get(m["id"], {}), **m}
        for cf in d.get("customFactors") or []:
            fs = self.factors.setdefault(cf.get("e"), {})
            for f in cf.get("factors") or []:
                fs[f.get("f")] = f
        for b in d.get("eventBlocks") or []:
            self.blocks[b.get("eventId")] = b

    def football_segments(self):
        roots = {i for i, s in self.sports.items() if str(s.get("name", "")).strip().lower() == "футбол"}
        segs = {}
        for i, s in self.sports.items():
            if s.get("parentId") in roots:
                name = str(s.get("name", ""))
                low = name.lower()
                if any(w in low for w in SKIP_WORDS):
                    continue
                if LEAGUE_FILTER and not any(w.lower() in low for w in LEAGUE_FILTER):
                    continue
                segs[i] = name
        return segs

    def matches(self):
        segs = self.football_segments()
        children = {}
        for e in self.events.values():
            if e.get("parentId"):
                children.setdefault(e["parentId"], []).append(e)
        out = []
        for e in self.events.values():
            if e.get("parentId") or e.get("sportId") not in segs:
                continue
            if CYBER_NICK.search(str(e.get("team1", ""))) or CYBER_NICK.search(str(e.get("team2", ""))):
                continue   # киберфутбол: «Италия (Henry)»
            place = e.get("place")
            if place is not None and str(place).lower() != "live":
                continue
            m = self.miscs.get(e["id"])
            if not m:
                continue
            minute = match_minute(m, start=e.get("startTime"))
            c1 = c2 = None
            for ch in children.get(e["id"], []):
                if "углов" in str(ch.get("name", "")).lower():
                    cm = self.miscs.get(ch["id"]) or {}
                    c1, c2 = cm.get("score1"), cm.get("score2")
            fs = self.factors.get(e["id"], {})
            odd = lambda f: (fs.get(f) or {}).get("v")
            tline = tover = tunder = None
            best = 99
            for fo, fu in TOTAL_PAIRS:
                o, u = fs.get(fo), fs.get(fu)
                if o and u and o.get("v") and o.get("pt") is not None:
                    if abs(o["v"] - 1.9) < best:
                        best = abs(o["v"] - 1.9)
                        tline, tover, tunder = str(o["pt"]), o["v"], u.get("v")
            b = self.blocks.get(e["id"]) or {}
            out.append({
                "id": e["id"], "t1": e.get("team1") or "?", "t2": e.get("team2") or "?",
                "league": segs[e["sportId"]], "minute": minute,
                "s1": int(m.get("score1") or 0), "s2": int(m.get("score2") or 0),
                "c1": c1, "c2": c2, "p1": odd(F_P1), "x": odd(F_X), "p2": odd(F_P2),
                "tline": tline, "tover": tover, "tunder": tunder,
                "blocked": str(b.get("state", "")).lower() == "blocked",
                "rc": str(m.get("rc") or ""),
            })
        return out


# ---------------------- база ----------------------
def db_open():
    db = sqlite3.connect(DB_FILE)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS matches(id INTEGER PRIMARY KEY, t1 TEXT, t2 TEXT, league TEXT,
        first_ts REAL, last_ts REAL, minute INT, s1 INT, s2 INT, c1 INT, c2 INT);
    CREATE TABLE IF NOT EXISTS ticks(ts REAL, id INT, minute INT, s1 INT, s2 INT, c1 INT, c2 INT,
        p1 REAL, x REAL, p2 REAL, tline TEXT, tover REAL, tunder REAL);
    CREATE INDEX IF NOT EXISTS ticks_id ON ticks(id, ts);
    CREATE TABLE IF NOT EXISTS signals(ts REAL, id INT, kind TEXT, side TEXT, minute INT,
        s1 INT, s2 INT, text TEXT);
    """)
    return db


# ---------------------- Telegram ----------------------
class Telegram:
    def __init__(self, cfg):
        self.cfg, self.q, self.ok = cfg, queue.Queue(), bool(TG_TOKEN)
        if self.ok:
            threading.Thread(target=self.worker, daemon=True).start()

    def api(self, method, **params):
        data = urllib.parse.urlencode(params).encode()
        url = f"https://api.telegram.org/bot{TG_TOKEN}/{method}"
        with urllib.request.urlopen(url, data=data, timeout=20) as r:
            return json.loads(r.read().decode())

    def chat_id(self):
        if self.cfg.get("chat_id"):
            return self.cfg["chat_id"]
        res = self.api("getUpdates").get("result") or []
        for u in reversed(res):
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
                        print(f"{C['y']}Telegram: напишите боту любое сообщение, чтобы он узнал ваш чат{C['x']}")
                        warned = True
                    continue
                self.api("sendMessage", chat_id=cid, text=text, disable_web_page_preview="true")
                time.sleep(1.1)
            except Exception as e:
                print(f"{C['y']}Telegram: ошибка отправки ({e}){C['x']}")


# ---------------------- сигналы ----------------------
class Scanner:
    def __init__(self, db, tg):
        self.db, self.tg = db, tg
        self.hist = {}      # id -> deque[(ts, snapshot)]
        self.last = {}      # id -> последний снимок
        self.cool = {}
        self.goal_ts = {}   # id -> время последнего гола

    def signal(self, m, kind, text, side=""):
        key = (m["id"], kind, side)
        if time.time() - self.cool.get(key, 0) < COOLDOWN:
            return
        self.cool[key] = time.time()
        score = f"{m['s1']}:{m['s2']}"
        corners = f" | угл {m['c1']}-{m['c2']}" if m["c1"] is not None else ""
        head = f"{m['t1']} {score} {m['t2']}"
        col = C[KIND_COLOR.get(kind, "x")]
        print(f"\a{col}{C['B']}[{kind}] {m['minute']}'{C['x']} {head}{corners}\n"
              f"      {C['x']}{m['league']}\n      {col}{text}{C['x']}")
        odds = (f"\nП1 {m['p1'] or '-'} · X {m['x'] or '-'} · П2 {m['p2'] or '-'}"
                + (f" · ТБ{m['tline']} {m['tover']} / ТМ {m['tunder']}" if m["tline"] else ""))
        self.tg.send(f"{EMOJI.get(kind, '')} {kind} · {m['minute']}'\n{head}{corners}\n{m['league']}\n{text}{odds}")
        self.db.execute("INSERT INTO signals VALUES(?,?,?,?,?,?,?,?)",
                        (time.time(), m["id"], kind, side, m["minute"], m["s1"], m["s2"], text))

    @staticmethod
    def ago(h, seconds):
        """Снимок примерно `seconds` назад (самый старый в окне)."""
        now = time.time()
        for ts, snap in h:
            if now - ts <= seconds:
                return ts, snap
        return None, None

    def process(self, matches):
        now = time.time()
        for m in matches:
            mid, prev = m["id"], self.last.get(m["id"])
            h = self.hist.setdefault(mid, deque())

            # --- база ---
            tick = (m["minute"], m["s1"], m["s2"], m["c1"], m["c2"], m["p1"], m["x"], m["p2"],
                    m["tline"], m["tover"], m["tunder"])
            if not prev or tick != prev["tick"]:
                self.db.execute("INSERT INTO ticks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (now, mid) + tick)
            self.db.execute("""INSERT INTO matches VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET last_ts=excluded.last_ts, minute=excluded.minute,
                s1=excluded.s1, s2=excluded.s2, c1=excluded.c1, c2=excluded.c2""",
                            (mid, m["t1"], m["t2"], m["league"], now, now, m["minute"],
                             m["s1"], m["s2"], m["c1"], m["c2"]))
            m["tick"] = tick
            self.last[mid] = m

            # --- УДАЛЕНИЕ: кэфы после красной — с чистого листа ---
            if prev and m["rc"] != prev.get("rc", "") and m["rc"]:
                self.signal(m, "УДАЛЕНИЕ", f"Красные карточки: {m['rc']}", side=m["rc"])
                h.clear()

            # --- ГОЛ ---
            if prev and (m["s1"], m["s2"]) != (prev["s1"], prev["s2"]):
                if m["s1"] + m["s2"] > prev["s1"] + prev["s2"]:
                    who = m["t1"] if m["s1"] > prev["s1"] else m["t2"]
                    self.signal(m, "ГОЛ", f"Забил: {who}", side=f"{m['s1']}-{m['s2']}")
                self.goal_ts[mid] = now
                h.clear()   # после гола кэфы «переписываются» — начинаем окно заново
            if not h or now - h[-1][0] >= 10 or tick != h[-1][1]["tick"]:
                h.append((now, m))
            while h and now - h[0][0] > 900:
                h.popleft()
            if not prev or m["minute"] is None:
                continue
            minute, goals = m["minute"], m["s1"] + m["s2"]

            # --- УГЛОВЫЕ ---
            if m["c1"] is not None and 15 <= minute <= 85:
                _, old = self.ago(h, CORNER_WINDOW)
                if old and old["c1"] is not None:
                    for side, cm, co, me, op, name in (("home", "c1", "c1", m["s1"], m["s2"], m["t1"]),
                                                       ("away", "c2", "c2", m["s2"], m["s1"], m["t2"])):
                        d = (m[cm] or 0) - (old[co] or 0)
                        if d >= CORNER_BURST and me <= op:
                            self.signal(m, "УГЛОВЫЕ", f"{name}: +{d} угловых за "
                                        f"{max(1, round((now - _) / 60))} мин, не выигрывает", side)

            if m["blocked"]:
                continue

            # --- КЭФ: падение кэфа на победу без гола ---
            if minute >= 10:
                ts_old, old = self.ago(h, ODDS_WINDOW)
                if old and now - ts_old >= ODDS_WINDOW * 0.6:
                    for side, f, name in (("home", "p1", m["t1"]), ("away", "p2", m["t2"])):
                        a, b = old[f], m[f]
                        if a and b and ODDS_RANGE[0] <= b <= ODDS_RANGE[1]:
                            drop = (a - b) / a * 100
                            if drop >= ODDS_DROP:
                                self.signal(m, "КЭФ", f"Кэф на {name}: {a:.2f} → {b:.2f} (−{drop:.0f}%) "
                                            f"за {round((now - ts_old) / 60)} мин без гола", side)

            # --- ТБ: кэф на ТБ падает без гола (обычно он со временем растёт) ---
            if TB_MIN <= minute <= TB_MAX and goals <= TB_MAX_GOALS and m["tover"]:
                ts_old, old = self.ago(h, TB_WINDOW)
                if old and old["tline"] == m["tline"] and old["tover"] and now - ts_old >= TB_WINDOW * 0.6:
                    drop = (old["tover"] - m["tover"]) / old["tover"] * 100
                    if drop >= TB_DROP:
                        self.signal(m, "ТБ", f"ТБ{m['tline']}: {old['tover']:.2f} → {m['tover']:.2f} "
                                    f"(−{drop:.0f}%) без гола — ждут гол")

            # --- ТМ: поздно, голов мало, угловых почти нет ---
            if minute >= TM_MIN and goals <= TM_MAX_GOALS and m["c1"] is not None \
                    and (m["c1"] or 0) + (m["c2"] or 0) <= TM_MAX_CORNERS:
                self.signal(m, "ТМ", f"Пустая игра: голов {goals}, угловых {(m['c1'] or 0) + (m['c2'] or 0)}")

        # чистка ушедших матчей
        live_ids = {m["id"] for m in matches}
        for mid in [k for k in self.last if k not in live_ids]:
            gone = self.last[mid].setdefault("_gone", now)
            if now - gone > 600:
                self.last.pop(mid, None)
                self.hist.pop(mid, None)
        self.db.commit()


# ---------------------- режимы ----------------------
def run():
    cfg, db = load_cfg(), db_open()
    tg = Telegram(cfg)
    feed, line, sc = Feed(), Line(), Scanner(db, tg)
    print(f"{C['B']}Сканер Фонбета запущен. Обновление каждые {INTERVAL} с. Ctrl+C — выход.{C['x']}")
    tg.send("✅ Сканер запущен")
    last_status, fails = 0, 0
    while True:
        t0 = time.time()
        try:
            d, full = feed.fetch()
            line.apply(d, full)
            matches = line.matches()
            sc.process(matches)
            fails = 0
            if time.time() - last_status > 60:
                last_status = time.time()
                print(f"— {datetime.now():%H:%M:%S} live-футбол: {len(matches)} матчей, "
                      f"трафик: {feed.data_kb / 1024:.1f} МБ")
        except KeyboardInterrupt:
            raise
        except Exception as e:
            fails += 1
            wait = min(60, 5 * fails)
            print(f"{C['y']}{e} — повтор через {wait} с{C['x']}")
            if fails == 6:
                tg.send(f"⚠️ Сканер: Фонбет не отвечает ({e})")
            time.sleep(wait)
            continue
        time.sleep(max(0, INTERVAL - (time.time() - t0)))


def test():
    print("1) Получаю линию Фонбета…")
    feed, line = Feed(), Line()
    d, full = feed.fetch()
    line.apply(d, full)
    print(f"   Источник: {feed.hosts[feed.hi]}  ({feed.data_kb:.0f} КБ)")
    print(f"   В ответе: sports={len(d.get('sports') or [])}, events={len(d.get('events') or [])}, "
          f"eventMiscs={len(d.get('eventMiscs') or [])}, customFactors={len(d.get('customFactors') or [])}")
    segs = line.football_segments()
    ms = line.matches()
    print(f"   Футбольных лиг: {len(segs)}, live-матчей: {len(ms)}")
    for m in ms[:5]:
        print(f"   • {m['minute']}' {m['t1']} {m['s1']}:{m['s2']} {m['t2']} | угл {m['c1']}-{m['c2']} | "
              f"П1 {m['p1']} X {m['x']} П2 {m['p2']} | ТБ{m['tline']} {m['tover']}")
    ok = len(ms) > 0 and any(m["p1"] for m in ms)
    if not ok:
        with open(os.path.join(DIR, "fonbet_probe.json"), "w", encoding="utf-8") as f:
            json.dump({"top": list(d.keys()), "sports": (d.get("sports") or [])[:40],
                       "events": (d.get("events") or [])[:40], "eventMiscs": (d.get("eventMiscs") or [])[:40],
                       "customFactors": (d.get("customFactors") or [])[:15]}, f, ensure_ascii=False)
        print(f"{C['y']}   Формат отличается от ожидаемого. Пришлите в чат файл fonbet_probe.json{C['x']}")
    else:
        print(f"{C['g']}   Разбор линии работает.{C['x']}")
    print("2) Telegram…")
    if not TG_TOKEN:
        print("   TG_TOKEN не задан — пропускаю (сигналы будут только на экране).")
    else:
        tg = Telegram(load_cfg())
        cid = tg.chat_id()
        if not cid:
            print(f"{C['y']}   Напишите своему боту любое сообщение и повторите test.{C['x']}")
        else:
            tg.api("sendMessage", chat_id=cid, text="✅ Тест: сканер Фонбета на связи")
            print(f"{C['g']}   Тестовое сообщение отправлено.{C['x']}")


def report():
    db = db_open()
    now = time.time()
    rows = db.execute("""SELECT s.kind, s.side, s.s1, s.s2, m.s1, m.s2 FROM signals s
                         JOIN matches m ON m.id = s.id
                         WHERE m.last_ts < ? AND s.kind != 'ГОЛ'""", (now - 900,)).fetchall()
    res = {}
    for kind, side, a1, a2, f1, f2 in rows:
        more = f1 + f2 > a1 + a2
        if kind == "ТМ":
            ok = not more
        elif kind == "ТБ":
            ok = more
        else:
            ok = (f1 > a1) if side == "home" else (f2 > a2)
        w, n = res.get(kind, (0, 0))
        res[kind] = (w + ok, n + 1)
    if not res:
        print("Пока нет завершённых матчей с сигналами.")
        return
    print("Сигнал       зашло / всего")
    for k, (w, n) in sorted(res.items()):
        print(f"{k:<12} {w} / {n}  ({w / n * 100:.0f}%)")
    print("ТБ — был ещё гол; ТМ — голов больше не было; УГЛОВЫЕ/КЭФ — забила эта команда.")
    print("Итоговый счёт берётся по последнему увиденному — держите сканер до конца матчей.")
    n = db.execute("SELECT COUNT(*) FROM ticks").fetchone()[0]
    print(f"В базе записей: {n}")


def setup():
    cfg = load_cfg()
    print("Настройка. Enter — оставить как есть.\n")
    t = input(f"Токен Telegram-бота{' (уже задан)' if cfg.get('token') else ''}: ").strip()
    if t:
        if ":" in t:
            cfg["token"] = t
            cfg.pop("chat_id", None)
        else:
            print(f"{C['y']}Это не похоже на токен бота (вид 123456:ABC...). Не сохраняю.{C['x']}")
    k = input(f"Ключ Highlightly{' (уже задан)' if cfg.get('hl_key') else ''}: ").strip()
    if k:
        cfg["hl_key"] = k
    save_cfg(cfg)
    print(f"{C['g']}Сохранено (только на этом телефоне, в fonbet_cfg.json).{C['x']}")


HL_BASE = "https://soccer.highlightly.net"


def hl_get(path, key):
    req = urllib.request.Request(HL_BASE + path, headers={
        "x-rapidapi-key": key, "Accept": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            hdr = {k: v for k, v in r.headers.items() if "limit" in k.lower() or "remaining" in k.lower()}
            return r.status, hdr, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, {}, e.read().decode("utf-8", "replace")[:2000]
    except Exception as e:
        return 0, {}, f"ошибка соединения: {e}"


def hl_probe():
    """Сохраняет образцы ответов Highlightly (без ключа) — чтобы точно написать разбор."""
    key = load_cfg().get("hl_key")
    if not key:
        print("Сначала: python3 fonbet_scanner.py setup  (ввести ключ Highlightly)")
        return
    today = datetime.now().strftime("%Y-%m-%d")
    out, match_id = {}, None
    for path in (f"/matches?date={today}&limit=5", f"/matches?date={today}&timezone=Europe/Moscow&limit=5"):
        code, hdr, body = hl_get(path, key)
        print(f"  {path} → {code}  {hdr}")
        out[path] = {"code": code, "headers": hdr, "body": body[:20000]}
        if code == 200 and not match_id:
            try:
                d = json.loads(body)
                items = d.get("data", d) if isinstance(d, dict) else d
                match_id = items[0].get("id") if items else None
            except Exception:
                pass
    if match_id:
        for path in (f"/matches/{match_id}", f"/statistics/{match_id}"):
            code, hdr, body = hl_get(path, key)
            print(f"  {path} → {code}  {hdr}")
            out[path] = {"code": code, "headers": hdr, "body": body[:20000]}
    with open(os.path.join(DIR, "hl_probe.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"Потрачено запросов: {len(out)}. Сохранено в hl_probe.json")
    print("Покажите начало файла командой:  head -c 2500 hl_probe.json")


def dump():
    """Показывает сырые данные нескольких live-матчей — чтобы найти поле с минутой."""
    feed, line = Feed(), Line()
    d, full = feed.fetch()
    line.apply(d, full)
    ms = line.matches()[:4]
    out = []
    for m in ms:
        e = line.events.get(m["id"], {})
        mi = line.miscs.get(m["id"], {})
        kids = [(k.get("name"), line.miscs.get(k["id"])) for k in line.events.values() if k.get("parentId") == m["id"]][:3]
        rec = {"event": {k: v for k, v in e.items() if k not in ("sortOrder",)}, "misc": mi, "kids": kids}
        out.append(rec)
        print(f"\n== {m['t1']} – {m['t2']}")
        print("misc:", json.dumps(mi, ensure_ascii=False))
        print("event:", json.dumps({k: e.get(k) for k in ("place", "level", "kind", "rootKind", "startTime", "name")}, ensure_ascii=False))
    with open(os.path.join(DIR, "fonbet_dump.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


def hl_probe2():
    """Разведка-2: пагинация списка и статистика сыгранного матча. Тратит 2 запроса."""
    from datetime import timedelta
    key = load_cfg().get("hl_key")
    if not key:
        print("Сначала: python3 fonbet_scanner.py setup")
        return
    day = (datetime.utcnow() - timedelta(days=1)).strftime("%Y-%m-%d")
    out = {}
    code, hdr, body = hl_get(f"/matches?date={day}&limit=100&offset=0", key)
    print(f"1) /matches {day} → {code}  {hdr}")
    out["matches"] = {"code": code, "headers": hdr, "body": body[:30000]}
    fid = None
    try:
        d = json.loads(body)
        meta = {k: v for k, v in d.items() if k != "data"} if isinstance(d, dict) else {}
        items = d.get("data", []) if isinstance(d, dict) else d
        print(f"   кроме data: {json.dumps(meta, ensure_ascii=False)[:400]}")
        print(f"   матчей в ответе: {len(items)}")
        for it in items:
            st = it.get("state") or {}
            if str(st.get("description", "")).lower() in ("finished", "finished after extra time", "ft"):
                fid = it.get("id")
                print(f"   сыгран: {it['homeTeam']['name']} – {it['awayTeam']['name']}  state={json.dumps(st, ensure_ascii=False)}")
                break
    except Exception as e:
        print(f"   не разобрал: {e}")
    if fid:
        code, hdr, body = hl_get(f"/statistics/{fid}", key)
        out["statistics"] = {"code": code, "headers": hdr, "body": body[:30000]}
        print(f"2) /statistics/{fid} → {code}")
        print("   " + body[:1400].replace("\\", ""))
    with open(os.path.join(DIR, "hl_probe2.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("Сохранено в hl_probe2.json")


def apply_cfg():
    global TG_TOKEN
    TG_TOKEN = load_cfg().get("token") or TG_TOKEN


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    apply_cfg()
    try:
        {"test": test, "report": report, "setup": setup, "hl": hl_probe, "hl2": hl_probe2, "dump": dump}.get(cmd, run)()
    except KeyboardInterrupt:
        print("\nВыход.")
