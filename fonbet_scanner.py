#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LIVE-сканер v7: линия Фонбета без перерыва (непрерывно) + статистика Highlightly (xG, удары) + value-модель.
Без платных API и лимитов. Только стандартный Python 3 (a-Shell на iOS, Termux, ПК).

  python3 fonbet_scanner.py setup    — ввести токен Telegram и ключ Highlightly (один раз)
  python3 fonbet_scanner.py hl       — разведка Highlightly (сохранит hl_probe.json)
  python3 fonbet_scanner.py test     — проверка: видит ли матчи + тест Telegram
  python3 fonbet_scanner.py          — запуск сканера
  python3 fonbet_scanner.py report   — заходы сигналов + ROI и CLV value-ставок (на бумаге)
  В Telegram «прогноз» — настольный теннис ДО начала: шансы на матч, сеты и вероятный счёт
  python3 fonbet_scanner.py tg       — проверка Telegram (если сигналы не приходят)
  python3 fonbet_scanner.py sets     — настольный теннис: чередование, «2 через 2», камбэки по своей базе
  В Telegram боту: «тт», «футбол» или имя игрока/команды — шансы прямо сейчас

Сигналы: ГОЛ, УГЛОВЫЕ (серия угловых у не выигрывающей команды),
КЭФ (падение кэфа на победу без гола = букмекер видит давление),
ТБ (тотал больше: падает кэф на ТБ без гола), ТМ (пустая игра), УДАЛЕНИЕ,
VALUE (модель по xG Highlightly считает, что кэф Фонбета выше справедливого).
Вероятности: футбол — кто забьёт следующий гол и гол за 10 мин; теннис — шанс взять сет и матч.
Живое табло на экране; в Telegram боту можно написать «тт», «футбол» или имя команды/игрока.
"""
import bisect, difflib, http.client, math, gzip, json, os, queue, re, sqlite3, sys, threading, time, urllib.error, urllib.parse, urllib.request
from collections import deque
from datetime import datetime, timezone

# ======================= НАСТРОЙКИ =======================
TG_TOKEN = ""            # токен бота от @BotFather (см. инструкцию). Пусто = без Telegram
INTERVAL = 0             # 0 = без перерыва: следующий запрос сразу после разбора предыдущего
IDLE_GAP = 0.2           # пауза, только если у Фонбета не было ничего нового (чтобы не забанили IP)
FULL_EVERY = 900         # раз в N секунд скачивать линию целиком (остальное — только изменения)
LEAGUE_FILTER = []       # части названий лиг, напр. ["Англия", "Испания"]; пусто = все
SKIP_WORDS = ["кибер", "esports", "fifa", "симуляция"]  # такие «лиги» пропускаем

CORNER_BURST, CORNER_WINDOW = 3, 600          # +3 угловых за 10 мин у команды, которая не выигрывает
ODDS_DROP, ODDS_WINDOW = 10, 180              # кэф на победу упал на 10% за 3 мин без гола
ODDS_RANGE = (1.30, 8.0)
TB_MIN, TB_MAX, TB_MAX_GOALS, TB_DROP, TB_WINDOW = 50, 80, 1, 8, 300   # кэф ТБ упал на 8% за 5 мин
TM_MIN, TM_MAX_GOALS, TM_MAX_CORNERS = 65, 1, 4
COOLDOWN = 600           # тот же сигнал по матчу не чаще раза в 10 мин

# --- Highlightly (статистика) ---
HL_DAILY = 90            # не больше N запросов в день (бесплатно 100)
AS_DAILY = 95            # API-Football / API-Hockey: не больше N запросов в день на каждый (бесплатно 100)
AS_BASE = {"football": "https://v3.football.api-sports.io", "hockey": "https://v1.hockey.api-sports.io"}
DOSSIER_LEAD = 45 * 60   # собирать досье матча за 45 мин до начала (в фоне, не мешая сканеру)
HL_STATS_GAP = 600       # статистику одного матча — не чаще раза в 10 мин (у них обновление раз в 5)
HL_SCAN_EVERY = 900      # раз в 15 мин сам смотрит самый интересный матч (если хватает лимита)

# --- VALUE-модель ---
BANK = 10000             # банк (меняется через setup)
EV_MIN = 6               # сообщать, если ожидаемая доходность >= 6%
VALUE_ODDS = (1.60, 4.00)
VALUE_MIN, VALUE_MAX = 15, 85
BLEND = 0.5              # доля модели в оценке, остальное — рынок
PRIOR_GOALS, PRIOR_W = 2.6, 30
KELLY_FRAC, MAX_STAKE = 0.25, 0.02

# --- Вероятности и «наблюдение как человек» ---
BOARD = True             # живое табло на экране (обновляется само); False — просто лента сигналов
BOARD_EVERY = 1          # перерисовывать табло раз в N секунд
# Режим нагрузки (выбирается в setup): макс — без перерыва; норма — раз в секунду; эконом — раз в 2 с, табло реже
LOAD_MODES = {"макс": (0, 0.2, 1), "норма": (1, 0.5, 3), "эконом": (2, 1.0, 10)}   # INTERVAL, IDLE_GAP, BOARD_EVERY
KEEP_DAYS = 7            # тики (поминутная история кэфов) старше 7 дней удаляются сами — база не разрастается
SHIFT_PP, SHIFT_WINDOW = 15, 300     # ПЕРЕВЕС: шанс забить следующий гол вырос на 15 п.п. за 5 мин без гола
GOAL_ALERT = 0.40        # ГОЛ НАЗРЕВАЕТ (обученный): шанс гола за 10 мин >= 40% ...
GOAL_EDGE = 0.07         # ... и выше, чем у букмекера, на 7 п.п.
GOAL_MIN_ROWS = 300      # обученная модель включается после стольких проверенных случаев
BREW_RATIO, BREW_MIN, BREW_WINDOW = 1.30, 0.22, 240   # ГОЛ НАЗРЕВАЕТ: шанс гола за 10 мин вырос в 1.3 раза (и >= 22%)
TT_SWING_FROM, TT_SWING_TO = 0.40, 0.65               # ПЕРЕЛОМ: шанс на сет был <= 40%, стал >= 65%

# --- Настольный теннис ---
TT_ON = True             # сканировать настольный теннис (те же данные Фонбета, без доп. трафика)
TT_EV_MIN = 8            # value по теннису — от +8% (модель проще, порог выше)
TT_ODDS = (1.60, 4.00)
TT_MIN_POINTS = 18       # не считать value, пока в матче сыграно меньше очков
TT_PRIOR = 60            # «вес» оценки рынка в очках: чем больше, тем осторожнее модель (подбирается сам по базе)
TT_PRIOR_GRID = (15, 25, 40, 60, 90, 130)
TT_LATE_SHIFT = 0.08     # поправка по ходу сета приходит, если прогноз на следующий сет сдвинулся на 8+ п.п.
TT_PRIOR_MIN = 300       # сыгранных сетов в базе, после которых вес подбирается автоматически
TT_RUN = 5               # СЕРИЯ: столько очков подряд
SPORTS_ON = {"hockey": True, "tennis": True}   # хоккей и большой теннис (бета)
# Большой теннис: только эти турниры (все покрытия, одиночки и пары). Пусто () — все турниры.
TENNIS_ONLY = ("atp", "wta", "challenger", "челлендж", "атп", "вта")
HOT_DROP_HOCKEY = 20      # 🔥 хоккей: кэф на победу упал на 20%+ без гола
HOT_DROP_TENNIS = 25      # 🔥 большой теннис: кэф упал на 25%+ без смены счёта по сетам
HOCKEY_EV_MIN = 8         # хоккей VALUE: ожидаемая доходность от 8%
HOCKEY_VALUE_MIN = (5, 56)  # минуты, в которые хоккейная модель ищет VALUE
HOCKEY_BREW = 1.3
HOCKEY_BREW_SOFT = 1.15   # обычный (без 🔥) ГОЛ НАЗРЕВАЕТ: темп вырос в 1.15 раза за 2–5 мин         # 🔥 хоккей ГОЛ НАЗРЕВАЕТ: темп голов по кэфам вырос в 1.3 раза за 5 мин без гола
TENNIS_UPSET = 2.2        # 🔥 большой теннис: сет взял игрок, у которого кэф на матч был ≥ 2.2
# Хоккей: без шорт-хоккея и мини-форматов («2x2», «3x5», «3x10», «Магнитка Опен», MNHL, «Дневной турнир №…»)
HOCKEY_SKIP_RE = re.compile(r"\d+\s*[xх×]\s*\d+|шорт|short|опен|open|mnhl|турнир\s*№|кибер|cyber|esport|"
                            r"симуляц|виртуал|virtual|3\s*на\s*3|2\s*на\s*2", re.I)
TENNIS_SKIP = ("itf", "итф", "utr", "exhibition", "выставоч")
ROUTE_NAMES = {"fb": "⚽ футбол", "tt": "🏓 настольный теннис", "hockey": "🏒 хоккей", "tennis": "🎾 большой теннис",
               "cyber": "🎮 киберфутбол",
               "hot": "🔥 только важное (копия)"}
SPORT_ROUTES = ("fb", "tt", "hockey", "tennis", "cyber")
BOT_ROUTES = SPORT_ROUTES + ("hot",)              # у каждого может быть свой бот (hot — копии важного 🔥)
ROUTE_CMDS = {"/football": "fb", "/tt": "tt", "/hockey": "hockey", "/tennis": "tennis", "/cyber": "cyber", "/hot": "hot"}
# В Telegram по настольному теннису — только весомое: прогноз ПЕРЕД сетом (кто возьмёт следующий сет, матч,
# тотал очков), прогноз до начала, высокий шанс камбэка, VALUE и отчёт обучения. Ход текущего сета — только табло.
TT_AHEAD_ONLY = True     # настольный теннис: только live и только НАПЕРЁД — следующие сеты и тотал очков (идущий сет не трогаем)
TT_TG_KINDS = ({"ПРОГНОЗ", "VALUE", "ОБУЧЕНИЕ"} if TT_AHEAD_ONLY
               else {"ПРОГНОЗ", "ВОЗМОЖЕН ПЕРЕЛОМ", "VALUE", "ОБУЧЕНИЕ"})
TT_CB_SEND_MIN = 0.35     # ВОЗМОЖЕН ПЕРЕЛОМ — только если шанс отстающего отыграть сет ≥ 35%
LEARN_MIN = 150           # самообучение включается, когда в базе столько проверенных прогнозов
LEARN_EVERY = 1800        # переобучение раз в 30 мин
LEARN_REPORT = 6 * 3600   # отчёт «📚 ОБУЧЕНИЕ» в Telegram раз в 6 часов
VALUE_MUTE_N, VALUE_MUTE_ROI = 40, -5   # VALUE-рынок в минусе (ROI < −5% после 40 ставок) — молчит в Telegram,
                                        # но продолжает ставить «на бумаге»; вернётся, когда выйдет в плюс
STAGE_LEARN = (1, 2, 3, 4, 5)   # своё обучение для каждого номера сета (свои веса поверх общих — только если точнее)
STAGE_MIN, STAGE_L2 = 300, 0.05
RT_ON = True              # свой рейтинг игроков по очкам — не зависит от Фонбета (в прогноз — только если точнее)
RT_DAYS = 21              # сколько дней истории берём для рейтинга
RT_V0, RT_Q, RT_RX = 0.012, 0.01, 0.01   # разброс сил новичка, «забывание» за сутки (форма), шум матча (подбираются сами)
RT_GAIN = 0.0003          # рейтинг включается, если на непроверенных прогнозах ошибка меньше хотя бы на столько
RT_BACKFILL_DAYS = 7      # признак рейтинга в старых прогнозах — за столько дней (обучение берёт последние дни)
RT_TUNE_EVERY = 6 * 3600  # раз в 6 часов сам подбирает настройки рейтинга по базе
LEARN_L2 = 0.02           # осторожность обучения (тянет веса к «модель и рынок пополам»)
TT_FIRE_ONLY = True      # в чат настольного тенниса — только 🔥 на 2-й и 3-й сет и их итоги; остальное считается молча
FIRE_RE = re.compile(r"^(✅ |❌ )?🔥 \d-й сет")
TT_SETTOT, TT_SETTOT_LINE, TT_SETTOT_MIN = True, 18.5, 0.60   # 🔥 тотал очков идущего сета (проба)
TT_FIRE_ODD = 1.45       # 🔥 только с кэфом от 1.45 (или пока кэфа нет — тогда «брать от»)
TT_FIRE_MIN = 0.55       # 🔥-сообщение — с шансом от 55% (цвет покажет, стоит ли ставить)
TT_FIRE_SETS = (2, 3)   # 🔥 по этим сетам — отдельное сообщение «кто выиграет сет»
HOT = {"VALUE", "ВОЗМОЖЕН ПЕРЕЛОМ", "ХОД СЕТОВ", "ГОЛ НАЗРЕВАЕТ"}   # 🔥 — важное (остальное — для сведения)
AHEAD_ONLY = True        # хоккей, большой теннис, футбол: только live, прогноз НАПЕРЁД (следующие периоды/сеты/тайм,
                         # исход и тотал) + итог по каждому прогнозу (✅/❌). Остальное — только в базу.
FB_GOALS_ONLY = True     # футбол: в Telegram только «БУДЕТ ГОЛ» (и итог ✅/❌), остальное — только в базу
FB_GOAL_BREW_MIN = 0.30  # в этом режиме сигнал по кэфам — только если шанс гола за 10 мин уже >= 30%
FB_GOAL_COOL = 900       # «БУДЕТ ГОЛ» по одному матчу не чаще раза в 15 мин
TT_PRE_OFF = True        # настольный теннис: ничего ДО начала матча в Telegram (прогнозы только пишутся для обучения)
TT_PRE_ALL = False       # настольный теннис до начала: False — только когда мы расходимся с рынком (⭐), True — все
FORECASTS = "all"        # прогнозы в Telegram: "all" — все, "hot" — только с 🔥, "off" — не слать
PRE_STAGES = (30, 20, 10, 5)   # прогноз ДО начала — за 30, 20, 10 и 5 мин (все виды спорта)
PRE_CHANGE = 0.04        # за 20 и 10 мин — только если шанс сдвинулся на 4 п.п.+ (за 30 и 5 — всегда)
FB_PRE_WINDOW = 1860     # футбол: прогноз до начала для матчей в ближайшие 30 мин
FB_PRE_SEND = 900        # ... слать за 15 мин до начала
FB_LIVE_FC = (15, 30, 45, 60, 75)   # футбол: прогноз по ходу матча на этих минутах (45 = перерыв)   # что слать в Telegram; СЕРИЯ и КАМБЭК — только на табло и в базу (это не ставки)
TT_PRE_WINDOW = 1860     # прогноз до начала: матчи, которые начнутся в ближайшие 30 мин
TT_PRE_SEND = 600        # слать ПРОГНОЗ в Telegram за 10 мин до начала (только если расходимся с рынком)
TT_PRE_EDGE = 0.08       # ...на 8 п.п. и больше по шансу на матч
TT_ELO_K, TT_ELO_MIN, TT_ELO_W = 12, 30, 60   # рейтинг игроков по своей базе: шаг, мин. сетов, «вес»
TT_CB_K = 25             # камбэки: «вес» модели против статистики (в ожидаемых победах) — защита от случайностей
TT_CB_MIN_N = 20         # камбэки игрока учитываем, только если у него в базе от 20 таких сетов
TT_CB_EARLY = 0.08       # ВОЗМОЖЕН ПЕРЕЛОМ: статистика поднимает шанс отстающего на 8 п.п. и больше
TT_CB_MAX_PTS = 7        # ...и в сете ещё не больше 7 очков у лидера (заранее, а не в концовке)
TT_CB_CHECK = 4          # статистика камбэков: шанс фиксируем в момент, когда у лидера 4 очка (честная точка)
TT_HIST_K = 40           # ход сетов: «вес» модели против статистики базы (больше = осторожнее)
TT_HIST_MIN = 25         # учитывать закономерность, только если в базе столько похожих случаев
TT_HIST_MAX_ADJ = 0.15   # ход сетов меняет шанс на сет не больше чем на 15 п.п.
TT_HIST_SIGNAL = 0.08    # сообщать «ХОД СЕТОВ», если поправка от 8 п.п.
TT_RISKY = ["лига про", "setka", "tt cup", "win cup", "tt elite", "pro league", "кубок"]
# =========================================================

DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(DIR, "fonbet.db")          # старая общая база (переносится автоматически)


def db_path(name):
    return os.path.join(DIR, f"fonbet_{name}.db")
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
KIND_COLOR = {"ПЕРЕВЕС": "m", "ГОЛ НАЗРЕВАЕТ": "y", "VALUE": "g", "УДАЛЕНИЕ": "y", "ГОЛ": "g", "ТБ": "y", "ТМ": "b", "УГЛОВЫЕ": "r", "КЭФ": "c"}
EMOJI = {"ПЕРЕВЕС": "🎯", "ГОЛ НАЗРЕВАЕТ": "⏰", "VALUE": "💰", "УДАЛЕНИЕ": "🟥", "ГОЛ": "⚽", "ТБ": "📈", "ТМ": "📉", "УГЛОВЫЕ": "🚩", "КЭФ": "💥"}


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
def tg_base(cfg):
    """Адрес Telegram Bot API. Если с сервера api.telegram.org недоступен,
    можно задать свой прокси-адрес: python3 fonbet_scanner.py tgapi https://..."""
    b = (cfg or {}).get("tg_api") or os.environ.get("TG_API") or "https://api.telegram.org"
    return b.rstrip("/")


def tg_request(cfg, token, method, params):
    """Адрес и тело запроса к Telegram. Через Google Apps Script путь передаётся параметром tg_path
    (адреса вида /exec/bot…/метод Google иногда не пропускает)."""
    base = tg_base(cfg)
    params = dict(params)
    if "script.google" in base:
        params["tg_path"] = f"bot{token}/{method}"
        return base, urllib.parse.urlencode(params).encode()
    return f"{base}/bot{token}/{method}", urllib.parse.urlencode(params).encode()


def tg_poll_timeout(cfg):
    """Через Google Apps Script каждый запрос расходует суточный лимит, поэтому ждём сообщений дольше."""
    return 45 if "script.google" in tg_base(cfg) else 25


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


def result_html(text):
    """Итоги прогнозов и ставок — заметно: плашка ЗАШЛО / НЕ ЗАШЛО сверху, жирный заголовок и решение."""
    import html as _h
    lines = text.splitlines()
    if not lines:
        return None
    first = lines[0]
    is_res = "ИТОГ" in first or (first[:1] in "✅❌" and "Решение было" in text)
    if not is_res:
        return None
    if "ИТОГ МАТЧА" in first:
        banner = "━━━━━ 🏁 ИТОГ МАТЧА ━━━━━"
    elif first.startswith("✅"):
        banner = "✅✅✅  ЗАШЛО  ✅✅✅"
    elif first.startswith("❌"):
        banner = "❌❌❌  НЕ ЗАШЛО  ❌❌❌"
    else:
        banner = "━━━━━ ИТОГ ━━━━━"
    out = [f"<b>{_h.escape(banner)}</b>", f"<b>{_h.escape(first)}</b>"]
    for x in lines[1:]:
        e = _h.escape(x)
        out.append(f"<b>{e}</b>" if x.startswith(("Решение", "Точность решений", "Правила")) else e)
    return "\n".join(out)


ERRJ = {}      # журнал ошибок для автопилота: «вид ошибки» -> [сколько раз, последний текст, первый раз, последний раз]


class _Log(deque):
    """Последние события для табло; на сервере (без табло) предупреждения ⚠️ ещё и печатаются в журнал."""
    def append(self, x):
        super().append(x)
        if "⚠️" in str(x):
            sig = re.sub(r"\d+", "#", str(x)[6:])[:70]
            e = ERRJ.setdefault(sig, [0, "", time.time(), 0])
            e[0] += 1
            e[1], e[3] = str(x), time.time()
        if not globals().get("BOARD", True) and "⚠️" in str(x):
            print(x, flush=True)


LOG = _Log(maxlen=8)      # последние события для табло
TG_REF = []               # Telegram для строки статуса на табло
MAINQ = queue.Queue()      # команды бота → главный поток (базы открыты там; из другого потока sqlite не пускает)


def main_call(fn, timeout=180):
    """Выполнить fn в главном потоке и дождаться результата (для ответов бота)."""
    if threading.current_thread() is threading.main_thread():
        return fn()
    box, ev = {}, threading.Event()
    MAINQ.put((fn, box, ev))
    if not ev.wait(timeout):
        return "⏳ Сканер сейчас занят — повторите команду через минуту."
    if "err" in box:
        raise box["err"]
    return box.get("res")


def main_jobs():
    """Главный цикл: выполнить накопившиеся команды бота."""
    while True:
        try:
            fn, box, ev = MAINQ.get_nowait()
        except queue.Empty:
            return
        try:
            box["res"] = fn()
        except Exception as e:
            box["err"] = e
        ev.set()


OTHERS = []               # хоккей / большой теннис — для табло и ответов бота


def emit(text):
    """Сигнал на экран: при табло — в его ленту (со звуком), иначе обычной печатью."""
    if BOARD:
        LOG.append(f"{datetime.now():%H:%M} {text}")
        print("\a", end="", flush=True)
    else:
        print(("\a" if sys.stdout.isatty() else "") + text)   # в журнале сервера без звукового символа


def pct(x):
    return f"{x * 100:.0f}%"


class Feed:
    PATHS = ["/events/list?lang=ru&scopeMarket=1600&version={v}", "/events/list?lang=ru&version={v}"]

    def __init__(self):
        self.hosts = discover_hosts()
        self.hi, self.pi = 0, 0
        self.version, self.last_full, self.data_kb = 0, 0, 0.0
        self.changed, self.conn, self.conn_host, self.rps, self._n, self._t = True, None, None, 0.0, 0, time.time()

    def get(self, host, path):
        """Постоянное соединение (без нового TLS на каждый запрос) — быстрее при работе без перерыва."""
        try:
            if self.conn is None or self.conn_host != host:
                if self.conn:
                    self.conn.close()
                self.conn = http.client.HTTPSConnection(host.split("://", 1)[-1], timeout=15)
                self.conn_host = host
            self.conn.request("GET", path, headers={
                "User-Agent": UA, "Accept": "application/json, text/plain, */*", "Accept-Encoding": "gzip",
                "Referer": "https://www.fonbet.ru/", "Origin": "https://www.fonbet.ru", "Connection": "keep-alive"})
            r = self.conn.getresponse()
            raw = r.read()
            if r.status != 200:
                raise RuntimeError(f"HTTP {r.status}")
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return raw.decode("utf-8", "replace")
        except Exception:
            if self.conn:
                self.conn.close()
            self.conn = None
            return http_get(host + path)      # запасной путь

    def fetch(self):
        full = self.version == 0 or time.time() - self.last_full > FULL_EVERY
        v = 0 if full else self.version
        for _ in range(len(self.hosts) * len(self.PATHS)):
            url = self.hosts[self.hi] + self.PATHS[self.pi].format(v=v)
            try:
                txt = self.get(self.hosts[self.hi], self.PATHS[self.pi].format(v=v))
                d = json.loads(txt)
                self.data_kb += len(txt) / 1024
                if full:
                    self.last_full = time.time()
                newv = d.get("packetVersion") or self.version
                self.changed = full or newv != self.version
                self.version = newv
                self._n += 1
                if time.time() - self._t >= 10:
                    self.rps, self._n, self._t = self._n / (time.time() - self._t), 0, time.time()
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

    def matches(self, upcoming=False):
        segs = self.football_segments()
        now = time.time()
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
            live = place is None or str(place).lower() == "live"
            if upcoming:
                st = e.get("startTime") or 0
                if live or not (0 < st - now < FB_PRE_WINDOW):
                    continue
                m, minute = self.miscs.get(e["id"]) or {}, 0
            else:
                if not live:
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
                "start": e.get("startTime"),
            })
        return out


    def cyber_matches(self):
        """Киберфутбол: матчи игроков с никами («Италия (Henry)»), live и ближайшие до начала."""
        sp = self.sports
        segs = {}
        for i, x in sp.items():
            par = sp.get(x.get("parentId"), {})
            low, plow = str(x.get("name", "")).lower(), str(par.get("name", "")).lower()
            if "футбол" in plow or "футбол" in low or "fifa" in low or "fc 2" in low:
                if "симуляц" in low or "виртуал" in low or "virtual" in low:
                    continue
                segs[i] = str(x.get("name", ""))
        now, out = time.time(), []
        for e in self.events.values():
            if e.get("parentId") or e.get("sportId") not in segs:
                continue
            t1, t2 = str(e.get("team1", "")), str(e.get("team2", ""))
            n1, n2 = CYBER_NICK.search(t1), CYBER_NICK.search(t2)
            if not (n1 and n2):
                continue
            live = str(e.get("place", "")).lower() == "live"
            st = e.get("startTime") or 0
            if not live and not (0 < st - now < 20 * 60):
                continue
            m = self.miscs.get(e["id"]) or {}
            fs = self.factors.get(e["id"], {})
            odd = lambda f: (fs.get(f) or {}).get("v")
            tline = tover = tunder = None
            best = 99
            for fo, fu in TOTAL_PAIRS:
                o, u = fs.get(fo), fs.get(fu)
                if o and u and o.get("v") and o.get("pt") is not None and abs(o["v"] - 1.9) < best:
                    best = abs(o["v"] - 1.9)
                    tline, tover, tunder = float(o["pt"]), o["v"], u.get("v")
            sec, ts = m.get("timerSeconds"), m.get("timerUpdateTimestampMsec")
            el = None
            if sec is not None:
                el = int(sec) / 60
                if ts and m.get("timerDirection", 1) == 1:
                    el += max(0.0, now - ts / 1000) / 60
            out.append({"id": e["id"], "t1": t1, "t2": t2,
                        "n1": n1.group(0).strip("() "), "n2": n2.group(0).strip("() "),
                        "league": segs[e["sportId"]], "live": live, "start": st, "el": el,
                        "comment": str(m.get("comment", "")),
                        "s1": int(m.get("score1") or 0), "s2": int(m.get("score2") or 0),
                        "p1": odd(F_P1), "x": odd(F_X), "p2": odd(F_P2),
                        "tline": tline, "tover": tover, "tunder": tunder})
        return out


# ---------------------- база ----------------------
def db_open(name="football"):
    """Своя база на каждый вид спорта: fonbet_football.db, fonbet_tt.db, fonbet_hockey.db, fonbet_tennis.db."""
    path = db_path(name)
    if not os.path.exists(path) and name in ("football", "tt") and os.path.exists(DB_FILE):
        import shutil
        shutil.copyfile(DB_FILE, path)      # перенос старой общей базы
    db = sqlite3.connect(path)
    try:
        # WAL: запись не ждёт диск (на HDD каждое сохранение по старинке — десятки мс, а их несколько в секунду);
        # при сбое теряются максимум последние секунды, база не портится; отчёт читает, не мешая сканеру
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.Error:
        pass
    db.executescript("""
    CREATE TABLE IF NOT EXISTS matches(id INTEGER PRIMARY KEY, t1 TEXT, t2 TEXT, league TEXT,
        first_ts REAL, last_ts REAL, minute INT, s1 INT, s2 INT, c1 INT, c2 INT);
    CREATE TABLE IF NOT EXISTS ticks(ts REAL, id INT, minute INT, s1 INT, s2 INT, c1 INT, c2 INT,
        p1 REAL, x REAL, p2 REAL, tline TEXT, tover REAL, tunder REAL);
    CREATE INDEX IF NOT EXISTS ticks_id ON ticks(id, ts);
    CREATE TABLE IF NOT EXISTS signals(ts REAL, id INT, kind TEXT, side TEXT, minute INT,
        s1 INT, s2 INT, text TEXT);
    CREATE TABLE IF NOT EXISTS hlstats(ts REAL, id INT, minute INT, s1 INT, s2 INT, xg1 REAL, xg2 REAL,
        sot1 INT, sot2 INT, sh1 INT, sh2 INT, c1 INT, c2 INT, bc1 INT, bc2 INT);
    CREATE TABLE IF NOT EXISTS tt_hist(id INTEGER PRIMARY KEY, ts REAL, league TEXT, risky INT,
        t1 TEXT, t2 TEXT, seq TEXT, sets TEXT);
    CREATE TABLE IF NOT EXISTS tt_cb2(ts REAL, id INT, setno INT, risky INT, player TEXT, opp TEXT,
        minp REAL, won INT);
    CREATE TABLE IF NOT EXISTS fb_obs(ts REAL, id INT, minute INT, s1 INT, s2 INT, g10 REAL, rate REAL,
        corners REAL, odrop REAL, rc INT, goal10 INT);
    CREATE INDEX IF NOT EXISTS fb_obs_id ON fb_obs(id, ts);
    CREATE TABLE IF NOT EXISTS hk_anchor(id INT PRIMARY KEY, lh REAL, la REAL, src TEXT, ts REAL);
    CREATE TABLE IF NOT EXISTS bets(ts REAL, id INT, match TEXT, market TEXT, sel TEXT, line TEXT,
        odd REAL, p REAL, ev REAL, stake REAL, minute INT, s1 INT, s2 INT,
        close_odd REAL, fs1 INT, fs2 INT, result TEXT, pnl REAL, UNIQUE(id, market, sel, line));
    """)
    return db


# ---------------------- Telegram ----------------------
class Telegram:
    def __init__(self, cfg, token=None, routes=None, main=True, name="основной"):
        self.token = TG_TOKEN if token is None else token
        self.routes = set(routes) if routes is not None else set(ROUTE_NAMES) | {"hot"}
        self.main, self.name = main, name
        self.cfg, self.q, self.ok = cfg, queue.Queue(), bool(self.token)
        self.sent, self.err, self.polling, self.wait = 0, "" if self.token else "токен не задан (setup)", False, []
        if self.ok:
            threading.Thread(target=self.worker, daemon=True).start()

    def api(self, method, **params):
        url, data = tg_request(self.cfg, self.token, method, params)
        with urllib.request.urlopen(url, data=data, timeout=40) as r:
            body = r.read()
        res = json.loads(body.decode())
        # через посредника (Google Apps Script) ошибки Telegram приходят с кодом 200 — превращаем их в обычную ошибку
        if isinstance(res, dict) and res.get("ok") is False:
            import io
            raise urllib.error.HTTPError(url, int(res.get("error_code") or 400), str(res.get("description")), None, io.BytesIO(body))
        return res

    def status(self):
        if not self.ok:
            return f"{C['y']}TG: выкл ({self.err}){C['x']}"
        if self.err:
            return f"{C['r']}TG: ✗ {self.err[:60]}{C['x']}"
        return f"{C['g']}TG: ✓ {self.sent}{C['x']}"

    def chat_id(self):
        if self.cfg.get("chat_id"):
            return self.cfg["chat_id"]
        if self.polling:
            return None          # чат узнает приёмник сообщений, как только вы напишете боту
        res = self.api("getUpdates").get("result") or []
        for u in reversed(res):
            msg = u.get("message") or u.get("channel_post") or {}
            if msg.get("chat", {}).get("id"):
                self.cfg["chat_id"] = msg["chat"]["id"]
                save_cfg(self.cfg)
                return self.cfg["chat_id"]
        return None

    def send(self, text, route=None, chat=None):
        """route: fb / tt / hockey / tennis — в свой чат (если назначен командой), иначе в личный."""
        if self.ok:
            self.q.put((text, route, chat))

    def target(self, route, chat):
        if chat:
            return chat
        return (self.cfg.get("chats") or {}).get(route) or self.cfg.get("chat_id")

    def owner(self):
        o = self.cfg.get("owner")
        if o:
            return o
        c = self.cfg.get("chat_id")
        return c if c and c > 0 else None

    def command(self, cmd, cid):
        chats = self.cfg.setdefault("chats", {})
        if cmd in ROUTE_CMDS:
            r = ROUTE_CMDS[cmd]
            if r not in self.routes:
                return (f"⚠️ {ROUTE_NAMES[r]} отправляет другой бот. Добавьте в эту группу его "
                        f"и отправьте {cmd} ему. Этот бот отвечает за: "
                        + ", ".join(ROUTE_NAMES[x] for x in ROUTE_NAMES if x in self.routes))
            chats[r] = cid
            save_cfg(self.cfg)
            return f"✅ Теперь сюда: {ROUTE_NAMES[r]}"
        if cmd == "/reset":
            for r in [r for r, c in chats.items() if c == cid]:
                chats.pop(r)
            save_cfg(self.cfg)
            return "✅ Этот чат больше ничего не получает (всё — в личный чат с ботом)"
        if cmd == "/where":
            return "Куда что приходит:\n" + "\n".join(
                f"{ROUTE_NAMES[r]}: {'отдельный чат' if chats.get(r) else 'личный чат'}"
                + (" ← этот" if chats.get(r) == cid else "") for r in ROUTE_NAMES)
        return None

    def listen(self, handler):
        """Отвечать на сообщения владельца: «тт», «футбол», имя команды/игрока."""
        if self.ok:
            threading.Thread(target=self._poll, args=(handler,), daemon=True).start()

    def _poll(self, handler):
        self.polling = True
        offset = None
        try:      # старые сообщения пропускаем
            res = self.api("getUpdates", offset=-1).get("result") or []
            if res:
                offset = res[-1]["update_id"] + 1
        except Exception:
            pass
        while True:
            try:
                params = {"timeout": tg_poll_timeout(self.cfg)}
                if offset:
                    params["offset"] = offset
                url, data = tg_request(self.cfg, self.token, "getUpdates", params)
                with urllib.request.urlopen(url, data=data, timeout=tg_poll_timeout(self.cfg) + 30) as r:
                    res = json.loads(r.read().decode()).get("result") or []
                for u in res:
                    offset = u["update_id"] + 1
                    msg = u.get("message") or {}
                    chat = msg.get("chat", {})
                    cid, text, frm = chat.get("id"), msg.get("text"), (msg.get("from") or {}).get("id")
                    if not cid or not text:
                        continue
                    if not self.cfg.get("chat_id") and chat.get("type") == "private":
                        self.cfg["chat_id"], self.cfg["owner"] = cid, frm
                        save_cfg(self.cfg)
                        self.q.put(("✅ Чат найден, теперь сигналы будут приходить сюда.", None, cid))
                    if not frm or frm != self.owner():
                        continue          # чужим не отвечаем (и в группах — только вам)
                    cmd = text.strip().split()[0].split("@")[0].lower()
                    try:
                        ans = self.command(cmd, cid) or handler(text)
                    except Exception as e:
                        ans = f"Ошибка: {e!r}"
                    self.q.put((ans[:4000], None, cid))
            except urllib.error.HTTPError as e:
                if e.code == 409:          # другой экземпляр сканера тоже слушает бота
                    self.err = "409: сканер запущен дважды? Закройте лишний"
                    if time.time() - getattr(self, "warn409", 0) > 3600 and self.cfg.get("chat_id"):
                        self.warn409 = time.time()
                        try:
                            self.api("sendMessage", chat_id=self.cfg["chat_id"],
                                     text="⚠️ Сканер запущен ДВАЖДЫ (например, ещё и на iPhone в a-Shell) — "
                                          "поэтому сообщения приходят по два раза. Остановите лишний.")
                        except Exception:
                            pass
                time.sleep(10)
            except Exception:
                time.sleep(5)

    def worker(self):
        while True:
            try:
                item = self.q.get(timeout=5)
                if isinstance(item, str):
                    item = (item, None, None)
            except queue.Empty:
                item = None
            try:
                own = self.chat_id()
            except Exception as e:
                own, self.err = None, f"нет связи: {e}"
            batch = self.wait + ([item] if item else [])
            self.wait = []
            sends = []
            for text, route, chat in batch:
                tgt = self.target(route, chat) if own or chat or (self.cfg.get("chats") or {}).get(route) else None
                if not tgt:
                    self.wait = (self.wait + [(text, route, chat)])[-20:]   # отправим, когда узнаем чат
                    continue
                sends.append((tgt, text))
            if self.wait and not own and not self.err.startswith("нет связи"):
                self.err = "напишите боту любое сообщение" if self.main else "нажмите Start в этом боте"
            for cid, msg in sends:
                for attempt in range(3):
                    try:
                        html = result_html(msg) if attempt == 0 else None
                        if html:
                            res = self.api("sendMessage", chat_id=cid, text=html[:4000], parse_mode="HTML",
                                           disable_web_page_preview="true")
                        else:
                            res = self.api("sendMessage", chat_id=cid, text=msg[:4000], disable_web_page_preview="true")
                        if not res.get("ok"):
                            raise RuntimeError(res.get("description"))
                        self.sent += 1
                        self.err = ""
                        break
                    except urllib.error.HTTPError as e:
                        try:
                            desc = json.loads(e.read().decode()).get("description", "")
                        except Exception:
                            desc = ""
                        self.err = f"{e.code} {desc}"
                        if e.code == 429:
                            time.sleep(5)
                        elif e.code == 400 and attempt == 0 and "parse" in desc.lower():
                            continue                    # разметка не понравилась Telegram — шлём обычным текстом
                        elif e.code in (400, 403):      # чат неверный/бот заблокирован — узнаем чат заново
                            if "chat not found" in desc or e.code == 403:
                                chats = self.cfg.get("chats") or {}
                                if cid == self.cfg.get("chat_id"):
                                    if self.main:
                                        self.cfg.pop("chat_id", None)
                                    else:          # личный чат общий для всех ботов — не трогаем
                                        self.err = f"{self.name}: нажмите Start в этом боте"
                                for r in [r for r, c in chats.items() if c == cid and r in self.routes]:
                                    chats.pop(r)          # бота убрали из группы — шлём в личный чат
                                save_cfg(self.cfg)
                            break
                    except Exception as e:
                        self.err = f"нет связи: {e}"
                        time.sleep(3)
                if self.err:
                    LOG.append(f"{datetime.now():%H:%M} ⚠️ Telegram: {self.err[:70]}")
                time.sleep(1.1)


class TGRouter:
    """Несколько ботов: cfg["bots"] = {"fb": токен, "tt": токен, ...}. Без своего бота — основной."""
    ICON = {"fb": "⚽", "tt": "🏓", "hockey": "🏒", "tennis": "🎾", "hot": "🔥"}

    def __init__(self, cfg):
        self.cfg = cfg
        own = {r: t for r, t in (cfg.get("bots") or {}).items() if t and t != TG_TOKEN and r in BOT_ROUTES}
        self.main = Telegram(cfg, TG_TOKEN, routes=set(ROUTE_NAMES) - set(own))
        self.bots, by_tok = [self.main], {}
        for r, t in own.items():
            by_tok.setdefault(t, []).append(r)
        self.by_route = {}
        for t, rs in by_tok.items():
            b = Telegram(cfg, t, routes=rs, main=False, name=" ".join(self.ICON[r] for r in rs))
            self.bots.append(b)
            for r in rs:
                self.by_route[r] = b
        self.ok = any(b.ok for b in self.bots)

    @property
    def sent(self):
        return sum(b.sent for b in self.bots)

    @property
    def err(self):
        return next((b.err for b in self.bots if b.ok and b.err), "")

    def bot(self, route):
        return self.by_route.get(route, self.main)

    def send(self, text, route=None, chat=None):
        if route == "tt" and chat is None and TT_FIRE_ONLY and not FIRE_RE.match(text or ""):
            if not globals().get("BOARD", True):
                first = next((x for x in text.splitlines() if x.strip()), "")[:60]
                print(f"→ TG[tt] (тихо, только в базу) {first}", flush=True)
            return
        b = self.bot(route)
        b.send(text, route, chat)
        if not globals().get("BOARD", True):      # на сервере — строка в журнал о каждой отправке
            first = next((x for x in text.splitlines() if x.strip()), "")[:70]
            itog = " ИТОГ" if "ИТОГ" in text and "ИТОГ" not in first else ""
            print(f"→ TG[{route or 'осн'}]{itog} {first}", flush=True)
        chats = self.cfg.get("chats") or {}
        hot = chats.get("hot")
        tgt = chat or chats.get(route) or self.cfg.get("chat_id")
        hb = self.bot("hot")
        if hot and hot != tgt and text.startswith("🔥") and hb.ok:
            hb.send(text, "hot", hot)

    def chat_id(self):
        return self.main.chat_id() if self.main.ok else next((b.chat_id() for b in self.bots if b.ok), None)

    def api(self, method, **params):
        return (self.main if self.main.ok else next(b for b in self.bots if b.ok)).api(method, **params)

    def status(self):
        if len(self.bots) == 1:
            return self.main.status()
        parts = []
        for b in self.bots:
            nm = "осн" if b.main else b.name
            if not b.ok:
                parts.append(f"{C['y']}{nm} выкл{C['x']}")
            elif b.err:
                parts.append(f"{C['r']}{nm} ✗ {b.err[:30]}{C['x']}")
            else:
                parts.append(f"{C['g']}{nm} ✓{b.sent}{C['x']}")
        return "TG: " + " · ".join(parts)

    def listen(self, handler):
        for b in self.bots:
            b.listen(handler)


# ---------------------- Highlightly ----------------------
TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r",
                     "s", "t", "u", "f", "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))
NAME_NOISE = {"fc", "cf", "sc", "ac", "fk", "cd", "ca", "club", "de", "the", "afc", "ud", "sd", "rc",
              "фк", "ск", "клуб"}


def norm_name(n):
    n = str(n).lower()
    women = "(ж)" in n or "women" in n or "fem" in n
    reserve = "(р)" in n or " ii" in n or "reserve" in n or " b " in (n + " ")
    n = re.sub(r"\(.*?\)", " ", n)
    n = "".join(TRANSLIT.get(ch, ch) for ch in n)
    n = n.replace("j", "h").replace("x", "h").replace("w", "v").replace("ll", "l").replace("ia", "ya")
    words = [w for w in re.split(r"[^a-z0-9]+", n) if w and w not in NAME_NOISE]
    return " ".join(words), women, reserve


def name_sim(a, b):
    (na, wa, ra), (nb, wb, rb) = norm_name(a), norm_name(b)
    if wa != wb:
        return 0.0
    best = difflib.SequenceMatcher(None, na, nb).ratio()
    for x in na.split():           # совпадение по самому длинному слову («universitario»)
        for y in nb.split():
            if len(x) >= 4 and len(y) >= 4:
                best = max(best, difflib.SequenceMatcher(None, x, y).ratio() * 0.95)
    return best - (0.15 if ra != rb else 0)


def iso_ts(s):
    try:
        return datetime.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


HL_STAT_NAMES = {"expected goals": "xg", "shots on target": "sot", "total shots": "shots", "shots": "shots",
                 "shots total": "shots", "corners": "corners", "corner kicks": "corners",
                 "big chances created": "bigch", "big chances": "bigch"}


def as_get(sport, path, key, params=None):
    url = AS_BASE[sport] + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"x-apisports-key": key, "User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def pct_num(v):
    try:
        return float(str(v).strip("% ")) / 100
    except (TypeError, ValueError):
        return None


class Dossier:
    """Досье матча из API-Football / API-Hockey: форма, очные встречи, травмы, мнение аналитиков.
    Собирается в фоне за ~45 мин до начала, хранится в файле (перезапуск не тратит лимит)."""

    def __init__(self, cfg):
        self.cfg, self.key = cfg, cfg.get("as_key")
        self.lock, self.q, self.busy, self.days, self.err = threading.Lock(), queue.Queue(), set(), {}, {}
        self.path = os.path.join(DIR, "dossier_cache.json")
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
            self.data = {tuple(k.split("|", 1)): v for k, v in raw.items() if time.time() - v.get("ts", 0) < 2 * 86400}
        except (OSError, ValueError):
            self.data = {}
        threading.Thread(target=self.worker, daemon=True).start()

    def left(self, sport):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self.lock:
            u = self.cfg.setdefault("as_used", {}).setdefault(sport, {"date": today, "n": 0})
            if u.get("date") != today:
                u.update(date=today, n=0)
            return AS_DAILY - u["n"] if self.key else 0

    def call(self, sport, path, **params):
        if self.left(sport) <= 0:
            self.err[sport] = "лимит запросов на сегодня исчерпан"
            return None
        with self.lock:
            self.cfg["as_used"][sport]["n"] += 1
            save_cfg(self.cfg)
        try:
            d = as_get(sport, path, self.key, params)
        except Exception as e:
            self.err[sport] = f"{path}: {e}"[:120]
            return None
        er = d.get("errors")
        if er:
            self.err[sport] = f"{path}: {er}"[:160]
            return None
        self.err.pop(sport, None)
        return d.get("response")

    def want(self, m, sport):
        k = (sport, str(m["id"]))
        if not self.key or not m.get("start") or k in self.data or k in self.busy:
            return
        self.busy.add(k)
        self.q.put((sport, dict(m)))

    def get(self, sport, mid):
        d = self.data.get((sport, str(mid)))
        return d if d and d.get("text") else None

    def worker(self):
        while True:
            sport, m = self.q.get()
            k = (sport, str(m["id"]))
            try:
                res = self.build(sport, m)
            except Exception as e:
                res, self.err[sport] = None, f"досье: {e!r}"[:120]
            if res is not None:
                res["ts"] = time.time()
                self.data[k] = res
                try:
                    with open(self.path, "w", encoding="utf-8") as f:
                        json.dump({"|".join(kk): v for kk, v in self.data.items()}, f, ensure_ascii=False)
                except OSError:
                    pass
            self.busy.discard(k)

    def day(self, sport, date):
        if (sport, date) in self.days:
            return self.days[(sport, date)]
        path = os.path.join(DIR, f"as_{sport}_{date}.json")
        try:
            if time.time() - os.path.getmtime(path) < 6 * 3600:
                with open(path, encoding="utf-8") as f:
                    self.days[(sport, date)] = json.load(f)
                    return self.days[(sport, date)]
        except OSError:
            pass
        r = self.call(sport, "/fixtures" if sport == "football" else "/games", date=date)
        if r is None:
            return []
        items = []
        for x in r:
            fx = x.get("fixture") or x
            ts = fx.get("timestamp")
            items.append({"id": fx.get("id"), "ts": ts, "h": x["teams"]["home"]["name"], "a": x["teams"]["away"]["name"],
                          "hid": x["teams"]["home"]["id"], "aid": x["teams"]["away"]["id"]})
        with open(path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
        self.days[(sport, date)] = items
        return items

    def find(self, sport, m):
        date = datetime.fromtimestamp(m["start"], timezone.utc).strftime("%Y-%m-%d")
        best, second = (0.0, None), 0.0
        for it in self.day(sport, date):
            if not it["ts"] or abs(it["ts"] - m["start"]) > 1800:
                continue
            sc = (self.sim(m["t1"], it["h"]) + self.sim(m["t2"], it["a"])) / 2
            if sc > best[0]:
                best, second = (sc, it), best[0]
            elif sc > second:
                second = sc
        return best[1] if best[0] >= 0.5 and best[0] - second >= 0.08 else None

    @staticmethod
    def sim(a, b):
        """Как name_sim, но «СКА» = «SKA St. Petersburg»: все слова короткого названия есть в длинном."""
        base = name_sim(a, b)
        (na, wa, _), (nb, wb, _) = norm_name(a), norm_name(b)
        if wa != wb or not na or not nb:
            return base
        xa, xb = na.split(), nb.split()
        short, long_ = (xa, xb) if len(xa) <= len(xb) else (xb, xa)
        if all(w in long_ for w in short):
            return max(base, 0.85)
        return base

    @staticmethod
    def h2h_counts(games, hid):
        w = d = l = 0
        for hg, ag, home_id in games[:10]:
            if hg is None or ag is None:
                continue
            ours, theirs = (hg, ag) if home_id == hid else (ag, hg)
            w, d, l = w + (ours > theirs), d + (ours == theirs), l + (ours < theirs)
        return (w, d, l) if w + d + l else None

    @staticmethod
    def h2h_line(games, hid, t1, t2, unit):
        w = d = l = goals = n = 0
        for hg, ag, home_id in games[:10]:
            if hg is None or ag is None:
                continue
            ours, theirs = (hg, ag) if home_id == hid else (ag, hg)
            w, d, l = w + (ours > theirs), d + (ours == theirs), l + (ours < theirs)
            goals += hg + ag
            n += 1
        if not n:
            return None
        return f"Очные (посл. {n}): {t1} {w} · ничьих {d} · {t2} {l}; в среднем {goals / n:.1f} {unit} за игру"

    def build(self, sport, m):
        it = self.find(sport, m)
        if not it:
            return {"text": None, "miss": True}
        t1, t2 = m["t1"], m["t2"]
        lines, pick, form, h2h = [], None, None, None
        if sport == "football":
            pr = self.call("football", "/predictions", fixture=it["id"])
            if pr:
                p = pr[0]
                th, ta = (p.get("teams") or {}).get("home") or {}, (p.get("teams") or {}).get("away") or {}
                fh, fa = (th.get("last_5") or {}).get("form"), (ta.get("last_5") or {}).get("form")
                if pct_num(fh) is not None and pct_num(fa) is not None:
                    form = (pct_num(fh), pct_num(fa))
                sh, sa = (th.get("league") or {}).get("form") or "", (ta.get("league") or {}).get("form") or ""
                if fh or sa:
                    lines.append(f"Форма (посл. 5): {t1} {fh or '-'} ({sh[-5:] or '-'}) · {t2} {fa or '-'} ({sa[-5:] or '-'})")
                gh, ga = (th.get("last_5") or {}).get("goals") or {}, (ta.get("last_5") or {}).get("goals") or {}
                try:
                    lines.append(f"Голы за 5 игр (забито/пропущено в среднем): {t1} {gh['for']['average']}/{gh['against']['average']}"
                                 f" · {t2} {ga['for']['average']}/{ga['against']['average']}")
                except (KeyError, TypeError):
                    pass
                raw = sorted((g for g in (p.get("h2h") or [])
                              if ((g.get("fixture") or {}).get("status") or {}).get("short") in ("FT", "AET", "PEN")),
                             key=lambda g: -((g.get("fixture") or {}).get("timestamp") or 0))
                games = [((g.get("goals") or {}).get("home"), (g.get("goals") or {}).get("away"),
                          g["teams"]["home"]["id"]) for g in raw]
                hl = self.h2h_line(games, it["hid"], t1, t2, "гола")
                h2h = self.h2h_counts(games, it["hid"])
                if hl:
                    lines.append(hl)
                pp = (p.get("predictions") or {})
                per = pp.get("percent") or {}
                ph, pd, pa = pct_num(per.get("home")), pct_num(per.get("draw")), pct_num(per.get("away"))
                if ph is not None and pa is not None:
                    pick = (ph, pd or 0.0, pa)
                adv = pp.get("advice")
                if adv or pick:
                    lines.append("Мнение API-Football: " + (adv or "")
                                 + (f" ({t1} {pct(ph)} · ничья {pct(pd or 0)} · {t2} {pct(pa)})" if pick else ""))
            inj = self.call("football", "/injuries", fixture=it["id"])
            if inj is not None:
                by = {}
                for x in inj:
                    by.setdefault(x["team"]["id"], []).append(f"{x['player']['name']} ({x['player'].get('reason') or x['player'].get('type') or '?'})")
                parts = []
                for tid, name in ((it["hid"], t1), (it["aid"], t2)):
                    ps = by.get(tid) or []
                    parts.append(f"{name}: " + (", ".join(ps[:5]) + (f" и ещё {len(ps) - 5}" if len(ps) > 5 else "") if ps else "нет"))
                lines.append("Травмы и дисквалификации — " + "; ".join(parts))
        else:
            r = self.call("hockey", "/games/h2h", h2h=f"{it['hid']}-{it['aid']}")
            if r:
                fin = [g for g in r if (g.get("status") or {}).get("short") in ("FT", "AOT", "AP")]
                fin.sort(key=lambda g: -(g.get("timestamp") or 0))
                games = [((g.get("scores") or {}).get("home"), (g.get("scores") or {}).get("away"),
                          g["teams"]["home"]["id"]) for g in fin]
                hl = self.h2h_line(games, it["hid"], t1, t2, "шайбы")
                h2h = self.h2h_counts(games, it["hid"])
                if hl:
                    lines.append(hl)
        src = "API-Football" if sport == "football" else "API-Hockey"
        return {"text": f"📋 Досье ({src}):\n" + "\n".join(lines) if lines else None, "pick": pick,
                "form": form, "h2h": h2h}


class Highlightly:
    def __init__(self, cfg):
        self.cfg, self.key = cfg, cfg.get("hl_key")
        self.days, self.map, self.last_stats, self.stats = {}, {}, {}, {}

    # --- лимит ---
    def left(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        u = self.cfg.setdefault("hl_used", {"date": today, "n": 0})
        if u.get("date") != today:
            u.update(date=today, n=0)
        return HL_DAILY - u["n"] if self.key else 0

    def call(self, path):
        if self.left() <= 0:
            return None
        self.cfg["hl_used"]["n"] += 1
        save_cfg(self.cfg)
        code, hdr, body = hl_get(path, self.key)
        if code != 200:
            print(f"{C['y']}Highlightly {path}: {code} {body[:120]}{C['x']}")
            return None
        try:
            return json.loads(body)
        except ValueError:
            return None

    # --- список матчей дня (кэшируется в файл, чтобы не тратить лимит при перезапуске) ---
    def day(self, date):
        if date in self.days:
            return self.days[date]
        path = os.path.join(DIR, f"hl_day_{date}.json")
        try:
            if time.time() - os.path.getmtime(path) < 6 * 3600:
                with open(path, encoding="utf-8") as f:
                    self.days[date] = json.load(f)
                    return self.days[date]
        except OSError:
            pass
        items, offset = [], 0
        for _ in range(15):
            d = self.call(f"/matches?date={date}&limit=100&offset={offset}")
            if d is None:
                break
            page = d.get("data", []) if isinstance(d, dict) else d
            items += [{"id": it.get("id"), "ts": iso_ts(it.get("date")),
                       "h": (it.get("homeTeam") or {}).get("name", ""), "a": (it.get("awayTeam") or {}).get("name", ""),
                       "hid": (it.get("homeTeam") or {}).get("id")} for it in page]
            total = ((d.get("pagination") or {}).get("totalCount") if isinstance(d, dict) else None) or 0
            offset += 100
            if len(page) < 100 or (total and offset >= total):
                break
        if items:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(items, f)
        self.days[date] = items
        return items

    def find(self, m):
        if m["id"] in self.map:
            return self.map[m["id"]]
        if not m.get("start") or not self.key:
            return None
        date = datetime.fromtimestamp(m["start"], timezone.utc).strftime("%Y-%m-%d")
        best, second = (0.0, None), 0.0
        for it in self.day(date):
            if not it["ts"] or abs(it["ts"] - m["start"]) > 900:
                continue
            sc = (name_sim(m["t1"], it["h"]) + name_sim(m["t2"], it["a"])) / 2
            if sc > best[0]:
                best, second = (sc, it), best[0]
            elif sc > second:
                second = sc
        hit = best[1] if best[0] >= 0.5 and best[0] - second >= 0.08 else None
        self.map[m["id"]] = hit
        return hit

    def get_stats(self, m, force=False):
        """Статистика матча {'xg': (h, a), 'sot':..., ...} или None. Учитывает лимит и паузу."""
        if not force and time.time() - self.last_stats.get(m["id"], 0) < HL_STATS_GAP:
            return self.stats.get(m["id"])
        it = self.find(m)
        if not it:
            return None
        self.last_stats[m["id"]] = time.time()
        d = self.call(f"/statistics/{it['id']}")
        blocks = d.get("data", d) if isinstance(d, dict) else (d or [])
        if not isinstance(blocks, list) or len(blocks) < 2:
            return self.stats.get(m["id"])
        out = {}
        for i, b in enumerate(blocks[:2]):
            team = b.get("team") or {}
            side = 0 if (team.get("id") == it.get("hid") if team.get("id") and it.get("hid") else i == 0) else 1
            for s in b.get("statistics") or []:
                k = HL_STAT_NAMES.get(str(s.get("displayName", "")).strip().lower())
                if k:
                    try:
                        v = float(s.get("value") or 0)
                    except (TypeError, ValueError):
                        v = 0.0
                    out.setdefault(k, [0.0, 0.0])[side] = v
        if out:
            self.stats[m["id"]] = {k: tuple(v) for k, v in out.items()}
        return self.stats.get(m["id"])


def stats_line(st):
    if not st:
        return ""
    g = lambda k: st.get(k, (0, 0))
    return (f"xG {g('xg')[0]:.2f}-{g('xg')[1]:.2f} · в створ {g('sot')[0]:.0f}-{g('sot')[1]:.0f}"
            + (f" · удары {g('shots')[0]:.0f}-{g('shots')[1]:.0f}" if "shots" in st else "")
            + f" · моменты {g('bigch')[0]:.0f}-{g('bigch')[1]:.0f}")


# ---------------------- value-модель ----------------------
def pois(k, lam):
    return math.exp(-lam) * lam ** k / math.factorial(k)


def p_at_least(n, lam):
    return 1.0 if n <= 0 else max(0.0, 1 - sum(pois(k, lam) for k in range(n)))


def model(m, st):
    minute = m["minute"] or 0
    if "xg" in st and sum(st["xg"]) > 0:
        xh, xa = st["xg"]
    elif "sot" in st:
        xh, xa = st["sot"][0] * 0.3, st["sot"][1] * 0.3
    else:
        return None
    if m["rc"]:
        return None            # после удалений модель по xG врёт
    rate = (PRIOR_GOALS / 90 * PRIOR_W + xh + xa) / (PRIOR_W + minute)
    if minute >= 60:
        rate *= 1.1
    lam = rate * max(1, 94 - minute)
    share = (0.53 + xh) / (1.0 + xh + xa)
    return lam * share, lam * (1 - share)


def value_bets(m, st):
    lams = model(m, st)
    if not lams:
        return []
    lh, la = lams
    out = []
    if m["p1"] and m["x"] and m["p2"]:
        ph = pd = pa = 0.0
        for i in range(11):
            for j in range(11):
                p = pois(i, lh) * pois(j, la)
                a, b = m["s1"] + i, m["s2"] + j
                ph, pd, pa = ph + p * (a > b), pd + p * (a == b), pa + p * (a < b)
        inv = [1 / m["p1"], 1 / m["x"], 1 / m["p2"]]
        mk = [i / sum(inv) for i in inv]
        out += [("1X2", "П1", "", m["p1"], ph, mk[0]), ("1X2", "X", "", m["x"], pd, mk[1]),
                ("1X2", "П2", "", m["p2"], pa, mk[2])]
    if m["tline"] and m["tover"] and m["tunder"]:
        try:
            L = float(m["tline"])
        except ValueError:
            L = None
        if L is not None and L % 1 == 0.5:
            need = int(L - (m["s1"] + m["s2"]) + 0.5)
            if need > 0:
                po = p_at_least(need, lh + la)
                inv = [1 / m["tover"], 1 / m["tunder"]]
                out += [("Тотал", "ТБ", m["tline"], m["tover"], po, inv[0] / sum(inv)),
                        ("Тотал", "ТМ", m["tline"], m["tunder"], 1 - po, inv[1] / sum(inv))]
    res = []
    for market, sel, line, odd, pmod, pmkt in out:
        p = BLEND * pmod + (1 - BLEND) * pmkt
        res.append((market, sel, line, odd, pmod, pmkt, p, (p * odd - 1) * 100))
    return res


def pois_list(lam, n=11):
    out, v = [], math.exp(-lam)
    for k in range(n):
        out.append(v)
        v *= lam / (k + 1)
    return out


def outcome(s1, s2, lh, la):
    ah, aa = pois_list(lh), pois_list(la)
    ph = pd = pa = 0.0
    for i, x in enumerate(ah):
        for j, y in enumerate(aa):
            d = (s1 + i) - (s2 + j)
            if d > 0:
                ph += x * y
            elif d == 0:
                pd += x * y
            else:
                pa += x * y
    return ph, pd, pa


def lam_from_total(line, goals, p_over):
    need = int(line - goals + 0.5)
    if need <= 0 or not 0.01 < p_over < 0.99:
        return None
    lo, hi = 0.001, 8.0
    for _ in range(40):
        mid = (lo + hi) / 2
        if p_at_least(need, mid) < p_over:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def fb_probs(m, st=None, full=94):
    """Сколько ещё голов ждать и кто забьёт следующий: по кэфам Фонбета (+ xG Highlightly, если есть)."""
    minute = m["minute"]
    if minute is None:
        return None
    rem = max(0.5, full - minute)
    lam, src = None, "по кэфам"
    if m["tline"] and m["tover"] and m["tunder"]:
        try:
            inv = [1 / m["tover"], 1 / m["tunder"]]
            lam = lam_from_total(float(m["tline"]), m["s1"] + m["s2"], inv[0] / sum(inv))
        except (ValueError, ZeroDivisionError):
            lam = None
    if lam is None:
        lam, src = (PRIOR_GOALS / 90 if full > 70 else 5.5 / 60) * rem, "по среднему"
    share = 0.5
    if m["p1"] and m["x"] and m["p2"]:
        inv = [1 / m["p1"], 1 / m["x"], 1 / m["p2"]]
        mk = [i / sum(inv) for i in inv]
        target = mk[0] - mk[2]
        lo, hi = 0.02, 0.98
        for _ in range(22):
            mid = (lo + hi) / 2
            ph, _, pa = outcome(m["s1"], m["s2"], lam * mid, lam * (1 - mid))
            if ph - pa < target:
                lo = mid
            else:
                hi = mid
        share = (lo + hi) / 2
    xg = model(m, st) if st else None
    if xg and sum(xg) > 0:
        lam = 0.5 * lam + 0.5 * sum(xg)
        share = 0.5 * share + 0.5 * xg[0] / sum(xg)
        src += " + xG"
    anyg = 1 - math.exp(-lam)
    return {"lam": lam, "share": share, "home": share * anyg, "away": (1 - share) * anyg,
            "none": 1 - anyg, "g10": 1 - math.exp(-lam * min(10.0, rem) / rem), "src": src}


def missed_goal(db, mid, m, now):
    """Сканер только что запустился (или матч вернулся в линию): был ли гол, пока мы не смотрели?
    Сравниваем со счётом, сохранённым в базе за последние 15 минут."""
    row = db.execute("SELECT s1, s2, last_ts FROM matches WHERE id=?", (mid,)).fetchone()
    if not row or row[0] is None or now - (row[2] or 0) > 900:
        return None
    o1, o2 = row[0], row[1]
    if m["s1"] + m["s2"] <= o1 + o2:
        return None
    who = m["t1"] if m["s1"] > o1 and m["s2"] <= o2 else (m["t2"] if m["s2"] > o2 and m["s1"] <= o1 else None)
    return f"Забил: {who}" if who else f"Было {o1}:{o2}"


def pre_stage(left):
    """Этап предматча: 30/20/10/5 — ближайший, в который уже попали (None — рано или уже начался)."""
    st = [x for x in PRE_STAGES if 0 < left <= x * 60 + 30]
    return min(st) if st else None


def pre_gate(store, mid, stage, p):
    """Слать ли прогноз этого этапа: каждый этап один раз; промежуточные — только если шанс заметно сдвинулся."""
    d = store.setdefault(mid, {"sent": set(), "p": None})
    if len(store) > 5000:
        store.clear()
        d = store.setdefault(mid, {"sent": set(), "p": None})
    if stage in d["sent"]:
        return False
    d["sent"].add(stage)
    if stage in (max(PRE_STAGES), min(PRE_STAGES)) or d["p"] is None or p is None or abs(p - d["p"]) >= PRE_CHANGE:
        d["p"] = p
        return True
    return False


def logit(p):
    p = min(0.999, max(0.001, p))
    return math.log(p / (1 - p))


def sigm(z):
    return 1 / (1 + math.exp(-max(-30, min(30, z))))


class GoalModel:
    """Сам учится предсказывать гол в ближайшие 10 мин по своей базе:
    шанс букмекера + ускорение темпа по кэфам + угловые за 10 мин + падение кэфа фаворита + минута + удаления."""
    PRIOR = [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0]     # старт = ровно как букмекер

    def __init__(self, db):
        self.db, self.w, self.n, self.last_fit = db, list(self.PRIOR), 0, 0
        self.fit()

    @staticmethod
    def x(g10, rate, corners, drop, minute, rc):
        return [1.0, logit(g10), max(-1, min(2, rate - 1)), min(6, corners) / 3, max(-0.3, min(0.5, drop)) * 5,
                (minute or 0) / 90, float(rc)]

    def fit(self):
        rows = self.db.execute("SELECT g10, rate, corners, odrop, minute, rc, goal10 FROM fb_obs "
                               "WHERE goal10 IS NOT NULL ORDER BY ts DESC LIMIT 30000").fetchall()
        self.n, self.last_fit = len(rows), time.time()
        if self.n < GOAL_MIN_ROWS:
            return
        w = list(self.PRIOR)
        data = [(self.x(*r[:6]), r[6]) for r in rows]
        lr, lam = 0.05, 0.002
        for ep in range(4):
            random_order = data[ep::4] + data[:ep:4] if ep else data
            for xv, y in random_order:
                g = sigm(sum(a * b for a, b in zip(w, xv))) - y
                for i in range(len(w)):
                    w[i] -= lr * (g * xv[i] + lam * (w[i] - self.PRIOR[i]))
            lr *= 0.6
        self.w = w

    def ready(self):
        return self.n >= GOAL_MIN_ROWS

    def predict(self, *args):
        return sigm(sum(a * b for a, b in zip(self.w, self.x(*args))))


def horizon(p10, minutes, rem):
    """Шанс гола за `minutes` из шанса за 10 мин (постоянный темп), не дальше конца матча."""
    hz = -math.log(max(1e-6, 1 - p10)) / 10
    return 1 - math.exp(-hz * min(minutes, rem))


def fb_scores(s1, s2, lh, la, k=3):
    ah, aa = pois_list(lh), pois_list(la)
    d = {}
    for i, x in enumerate(ah):
        for j, y in enumerate(aa):
            key = f"{s1 + i}:{s2 + j}"
            d[key] = d.get(key, 0) + x * y
    return sorted(d.items(), key=lambda kv: -kv[1])[:k]


def fb_forecast_text(m, title, full=94):
    """Прогноз вперёд по матчу: исход, голы, первый/следующий гол, тотал, вероятный счёт."""
    pr = m.get("pr") or fb_probs(m, full=full)
    if not pr:
        return None
    lh, la = pr["lam"] * pr["share"], pr["lam"] * (1 - pr["share"])
    ph, pd, pa = outcome(m["s1"], m["s2"], lh, la)
    rem = max(0.5, full - (m["minute"] or 0))
    nxt = "Первый гол" if m["s1"] + m["s2"] == 0 else "Следующий гол"
    lines = [f"Исход: {m['t1']} {pct(ph)} · ничья {pct(pd)} · {m['t2']} {pct(pa)}",
             f"Ждём ещё ~{pr['lam']:.1f} гола. {nxt}: {m['t1']} {pct(pr['home'])} · {m['t2']} {pct(pr['away'])}"
             f" · не будет {pct(pr['none'])}"]
    g = pr.get("goal")
    p10 = g["p10"] if g else pr["g10"]
    if full < 70:
        p10 = 1 - math.exp(-pr["lam"] * min(10.0, rem) / rem)
        lines.append(f"Гол за 5 мин: {pct(horizon(p10, 5, rem))} · за 10 мин: {pct(p10)}")
    else:
        lines.append(f"Гол за 10 мин: {pct(p10)} · за 15 мин: {pct(horizon(p10, 15, rem))}" + (" 🧠" if g else ""))
    goals = m["s1"] + m["s2"]
    try:
        L = float(m["tline"]) if m.get("tline") else goals + math.floor(pr["lam"]) + 0.5
    except ValueError:
        L = goals + math.floor(pr["lam"]) + 0.5
    need = int(L - goals + 0.5)
    if need > 0:
        po = p_at_least(need, pr["lam"])
        lines.append(f"Тотал {L:g}: ТБ {pct(po)} · ТМ {pct(1 - po)}")
    if m["s1"] == 0 or m["s2"] == 0:
        b1 = 1.0 if m["s1"] else 1 - math.exp(-lh)
        b2 = 1.0 if m["s2"] else 1 - math.exp(-la)
        lines.append(f"Обе забьют: {pct(b1 * b2)}")
    lines.append("Вероятный итоговый счёт: " + " · ".join(f"{k} {pct(v)}" for k, v in fb_scores(m["s1"], m["s2"], lh, la)))
    lines.append(f"(расчёт {pr['src']})")
    return "\n".join(lines)


def fb_prob_line(m):
    pr = m.get("pr")
    if not pr:
        return ""
    g = pr.get("goal")
    learn = ""
    if g:
        learn = (f"\nПо обучению ({g['n']} случаев): гол за 5 мин {pct(g['p5'])} · 10 мин {pct(g['p10'])} · "
                 f"15 мин {pct(g['p15'])} (букмекер за 10 мин: {pct(pr['g10'])})")
    return (f"След. гол: {m['t1']} {pct(pr['home'])} · {m['t2']} {pct(pr['away'])} · "
            f"не будет {pct(pr['none'])}\nГол в ближайшие 10 мин: {pct(pr['g10'])} "
            f"(ждём ещё {pr['lam']:.1f} гола, {pr['src']})" + learn)


# ---------------------- настольный теннис ----------------------
def _fit_lr(X, Y, prior, l2, w0=None, iters=12):
    """Логистическая регрессия методом Ньютона, веса тянутся к prior. Считает по столбцам (без numpy) —
    в десятки раз быстрее градиентного спуска и даёт тот же ответ: обучение не тормозит сканер."""
    from operator import mul, add, sub
    from itertools import repeat
    n, k = len(X), len(prior)
    if not n:
        return list(prior)
    cols = [list(c) for c in zip(*X)]
    Y = [float(y) for y in Y]
    w = list(w0 if w0 is not None and len(w0) == k else prior)
    exp, log1p = math.exp, math.log1p

    def loss(w):
        z = [0.0] * n
        for j in range(k):
            if w[j]:
                z = list(map(add, z, map(mul, cols[j], repeat(w[j], n))))
        tot = 0.0
        for zi, yi in zip(z, Y):
            tot += (zi if zi > 0 else 0.0) + log1p(exp(-abs(zi))) - yi * zi
        return tot / n + 0.5 * l2 * sum((a - b) ** 2 for a, b in zip(w, prior)), z
    cur, z = loss(w)
    for _ in range(iters):
        pr = [1 / (1 + exp(-zi)) if zi >= 0 else exp(zi) / (1 + exp(zi)) for zi in z]
        r = list(map(sub, pr, Y))
        sw = [x * (1 - x) for x in pr]
        g = [sum(map(mul, r, cols[j])) / n + l2 * (w[j] - prior[j]) for j in range(k)]
        sc = [list(map(mul, sw, cols[j])) for j in range(k)]
        M = [[0.0] * (k + 1) for _ in range(k)]
        for a in range(k):
            for b in range(a, k):
                v = sum(map(mul, sc[a], cols[b])) / n
                M[a][b] = M[b][a] = v
            M[a][a] += l2
            M[a][k] = g[a]
        for c in range(k):                      # Гаусс с выбором главного элемента
            piv = max(range(c, k), key=lambda i: abs(M[i][c]))
            if abs(M[piv][c]) < 1e-12:
                return w
            M[c], M[piv] = M[piv], M[c]
            for i in range(c + 1, k):
                f = M[i][c] / M[c][c]
                if f:
                    M[i] = [a - f * b for a, b in zip(M[i], M[c])]
        d = [0.0] * k
        for i in range(k - 1, -1, -1):
            d[i] = (M[i][k] - sum(M[i][j] * d[j] for j in range(i + 1, k))) / M[i][i]
        step = 1.0
        while True:
            w2 = [a - step * b for a, b in zip(w, d)]
            new, z2 = loss(w2)
            if new <= cur + 1e-12 or step < 1e-3:
                break
            step /= 2
        done = cur - new < 1e-10
        if new > cur:
            break
        w, cur, z = w2, new, z2
        if done:
            break
    return w


def tt_set_prob(a, b, p):
    """Вероятность выиграть сет (до 11, разница 2) из счёта a:b при вероятности очка p."""
    q = 1 - p
    deuce = p * p / (p * p + q * q)
    memo = {}

    def f(x, y):
        if x >= 11 and x - y >= 2:
            return 1.0
        if y >= 11 and y - x >= 2:
            return 0.0
        if x >= 10 and y >= 10:
            if x == y:
                return deuce
            return p + q * deuce if x > y else p * deuce
        if (x, y) not in memo:
            memo[(x, y)] = p * f(x + 1, y) + q * f(x, y + 1)
        return memo[(x, y)]
    return f(a, b)


def tt_set_total_over(a, b, p, line):
    """Шанс, что в сете (до 11, разница 2) из счёта a:b будет очков больше line; p — шанс 1-го взять очко."""
    q = 1 - p
    memo = {}

    def f(x, y):
        tot = x + y
        if (x >= 11 or y >= 11) and abs(x - y) >= 2:
            return 1.0 if tot > line else 0.0
        if x >= 10 and y >= 10 and x == y:
            # «больше-меньше»: каждые 2 очка сет кончается с шансом p²+q², иначе снова ровно
            end = p * p + q * q
            # сет кончится на tot+2+2k очках; нужно tot+2+2k > line
            k = 0
            while tot + 2 + 2 * k <= line:
                k += 1
            return (1 - end) ** k
        if (x, y) not in memo:
            memo[(x, y)] = p * f(x + 1, y) + q * f(x, y + 1)
        return memo[(x, y)]
    return f(a, b)


def tt_set_dist(a, b, p, cap=34):
    """Распределение итогового числа очков в сете (до 11, разница 2) из счёта a:b; p — шанс 1-го взять очко."""
    q = 1 - p
    dist, frontier = {}, {(a, b): 1.0}
    while frontier:
        nxt = {}
        for (x, y), pr in frontier.items():
            if (x >= 11 or y >= 11) and abs(x - y) >= 2:
                dist[x + y] = dist.get(x + y, 0.0) + pr
            elif x >= 10 and y >= 10 and x == y:
                e, tot, rem = p * p + q * q, x + y + 2, pr        # «больше-меньше»: конец через 2 очка с шансом e
                while tot < cap:
                    dist[tot] = dist.get(tot, 0.0) + rem * e
                    rem *= 1 - e
                    tot += 2
                dist[tot] = dist.get(tot, 0.0) + rem
            else:
                nxt[(x + 1, y)] = nxt.get((x + 1, y), 0.0) + pr * p
                nxt[(x, y + 1)] = nxt.get((x, y + 1), 0.0) + pr * q
        frontier = nxt
    return dist


def tt_point_p(P, a=0, b=0):
    """Обратная к tt_set_prob: какой шанс взять очко даёт шанс P взять сет из счёта a:b."""
    P = min(0.985, max(0.015, P))
    lo, hi = 0.2, 0.8
    for _ in range(28):
        mid = (lo + hi) / 2
        if tt_set_prob(a, b, mid) < P:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ---- Тотал очков сета: обучение на всех законченных сетах базы ----
SETTOT_STEP = 0.0025                     # сетка «перевеса в очке» 0…0.2
SETTOT_S = [round(0.2 + 0.1 * i, 2) for i in range(13)]       # сжатие перевеса 0.2…1.4
SETTOT_MIN, SETTOT_FAM_MIN = 600, 500
_SETTOT = {}


def _settot_tab():
    if not _SETTOT:
        dists = [tt_set_dist(0, 0, 0.5 + i * SETTOT_STEP) for i in range(81)]
        _SETTOT["log"] = [{T: math.log(max(v, 1e-9)) for T, v in ds.items()} for ds in dists]
        _SETTOT["over"] = [sum(v for T, v in ds.items() if T > 18.5) for ds in dists]
        grid = [0.2 + i * 0.001 for i in range(601)]
        _SETTOT["inv"] = (grid, [tt_set_prob(0, 0, x) for x in grid])
    return _SETTOT


def _pp0(P):
    grid, sp = _settot_tab()["inv"]
    return grid[min(len(grid) - 1, bisect.bisect_left(sp, P))]


def _didx(d):
    return min(80, int(abs(d) / SETTOT_STEP + 0.5))


def settot_rows(db, limit=12000):
    """Законченные сеты с кэфом Фонбета и нашей моделью на начало сета: (очков, перевес по рынку, по модели,
    прошлый сет: 1 — «больше-меньше»/11:9, 2 — разгром до 15 очков, 0 — иначе, лига)."""
    try:
        rows = db.execute("SELECT h.league, h.sets, p.stage, p.pk, p.pm FROM tt_hist h JOIN tt_pred p "
                          "ON p.id = h.id AND p.kind = 'set' WHERE p.pk IS NOT NULL AND p.pm IS NOT NULL "
                          "AND p.stage BETWEEN 1 AND 7 ORDER BY h.ts DESC LIMIT ?", (limit,)).fetchall()[::-1]
    except sqlite3.Error:
        return None
    out = []
    for lg, sets, k, pk, pm in rows:
        sc, k = (sets or "").split(), int(k)
        if len(sc) < k:
            continue
        try:
            a, b = (int(x) for x in sc[k - 1].split("-"))
            prev = sum(int(x) for x in sc[k - 2].split("-")) if k >= 2 else None
        except ValueError:
            continue
        if max(a, b) < 11 or abs(a - b) < 2:
            continue
        cat = 0 if prev is None else 1 if prev >= 20 else 2 if prev <= 15 else 0
        fam = league_family(league_key(lg)) or league_key(lg)
        out.append((a + b, _pp0(pk) - 0.5, _pp0(pm) - 0.5, cat, fam))
    return out


def _settot_d(dm, dd, cat, P, fam=None):
    s = (P.get("fam") or {}).get(fam, P["s"])
    f = P["cc"] if cat == 1 else P["cb"] if cat == 2 else 1.0
    w = P["w"] if dm is not None else 0.0
    return s * f * (w * (dm or 0.0) + (1 - w) * dd)


def _settot_ll(rows, P):
    tab = _settot_tab()["log"]
    return sum(tab[_didx(_settot_d(dm, dd, cat, P, fam))].get(T, -20.7) for T, dm, dd, cat, fam in rows) / len(rows)


def _settot_brier(rows, P):
    ov = _settot_tab()["over"]
    return sum((ov[_didx(_settot_d(dm, dd, cat, P, fam))] - (T > 18.5)) ** 2 for T, dm, dd, cat, fam in rows) / len(rows)


def _settot_grid(rows):
    best = None
    for sv in SETTOT_S:
        for w in (0.0, 0.25, 0.5, 0.75, 1.0):
            P = {"s": sv, "w": w, "cc": 1.0, "cb": 1.0}
            ll = _settot_ll(rows, P)
            if best is None or ll > best[0]:
                best = (ll, P)
    P = best[1]
    for cc in (0.7, 0.85, 1.0, 1.15, 1.3):
        for cb in (0.7, 0.85, 1.0, 1.15, 1.3):
            Q = dict(P, cc=cc, cb=cb)
            ll = _settot_ll(rows, Q)
            if ll > best[0]:
                best = (ll, Q)
    return best[1]


def settot_fit(db):
    """Учится по всем законченным сетам: насколько сеты на деле ближе/дальше, чем говорит кэф Фонбета и наша модель,
    сколько верить рынку, а сколько своей модели, и как влияет прошлый сет («больше-меньше» или разгром).
    Включается, только если на свежих сетах, которых обучение не видело, точнее, чем без обучения."""
    rows = settot_rows(db)
    if rows is None:
        return None                     # базу не прочитать — оставляем прошлое обучение
    n = len(rows)
    info = {"n": n, "ok": False, "ts": time.time()}
    if n < SETTOT_MIN:
        return info
    cut = int(n * 0.75)
    tr, te = rows[:cut], rows[cut:]
    P = _settot_grid(tr)
    mkt = {"s": 1.0, "w": 1.0, "cc": 1.0, "cb": 1.0}      # без обучения: перевес как в кэфе Фонбета
    mod = {"s": 1.0, "w": 0.0, "cc": 1.0, "cb": 1.0}      # без обучения: перевес по нашей модели
    rate = sum(T > 18.5 for T, *_ in tr) / len(tr)
    info.update(over=sum(T > 18.5 for T, *_ in rows) / n, deuce=sum(T >= 22 for T, *_ in rows) / n,
                ll=(_settot_ll(te, mkt), _settot_ll(te, mod), _settot_ll(te, P)),
                brier=(sum((rate - (T > 18.5)) ** 2 for T, *_ in te) / len(te), _settot_brier(te, mkt),
                       _settot_brier(te, mod), _settot_brier(te, P)))
    info["dflt"] = "mkt" if info["ll"][0] >= info["ll"][1] else "mod"     # что точнее без обучения
    if info["ll"][2] <= max(info["ll"][0], info["ll"][1]) + 0.001:
        return info                     # обучение не точнее — остаёмся на расчёте как есть
    P = _settot_grid(rows)
    fams = {}
    for T, dm, dd, cat, fam in rows:
        fams.setdefault(fam, []).append((T, dm, dd, cat, fam))
    fs = {}
    for fam, rs in fams.items():
        if len(rs) < SETTOT_FAM_MIN:
            continue
        bf = max(SETTOT_S, key=lambda sv: _settot_ll(rs, dict(P, fam={fam: sv})))
        fs[fam] = round((len(rs) * bf + SETTOT_FAM_MIN * P["s"]) / (len(rs) + SETTOT_FAM_MIN), 3)
    P["fam"] = fs
    info.update(P, ok=True)
    return info


def settot_report(st=None):
    st = st or AUTO.get("settot") or {}
    if not st:
        return "🎯 Тотал очков сета: обучение ещё не запускалось"
    if st["n"] < SETTOT_MIN:
        return f"🎯 Тотал очков сета: копит законченные сеты ({st['n']} из {SETTOT_MIN})"
    ll, br = st["ll"], st["brier"]
    out = [f"🎯 Тотал очков сета: обучено на {st['n']} сетах · больше 18.5 очков было в {st['over']:.0%}, "
           f"«больше-меньше» (22+) — в {st['deuce']:.0%}",
           f"  ошибка на свежих сетах (меньше — лучше): просто доля ТБ {br[0]:.3f} · по кэфу Фонбета {br[1]:.3f} · "
           f"по нашей модели {br[2]:.3f} · после обучения {br[3]:.3f}"
           + (" → обучение включено ✅" if st["ok"] else " → обучение не точнее, считаю без него")]
    if st["ok"]:
        sh = st["s"]
        out.append(f"  выучил: перевес в очке ×{sh:.2f} ({'сеты на деле ровнее, чем в кэфах' if sh < 0.95 else 'сеты на деле с бо́льшим перевесом' if sh > 1.05 else 'как в кэфах'}) · "
                   f"вес рынка {st['w']:.0%} · после «больше-меньше» ×{st['cc']:.2f} · после разгрома ×{st['cb']:.2f}"
                   + (f" · своё по {len(st['fam'])} лигам" if st.get("fam") else ""))
    lc = st.get("live")
    if lc:
        out.append(f"  прогнозы по ходу сета: {lc[0]} проверено, угадано {lc[1]:.0%}"
                   + (" · калибровка по ним включена" if st.get("cal") else ""))
    return "\n".join(out)


def settot_live_cal(db, st):
    """Вторая ступень: калибровка прогнозов по ходу сета на их же итогах (когда накопится 300+)."""
    try:
        rows = db.execute("SELECT pover, yo, ok FROM settot_log WHERE pover IS NOT NULL AND yo IS NOT NULL "
                          "ORDER BY ts DESC LIMIT 4000").fetchall()[::-1]
    except sqlite3.Error:
        return
    if rows:
        st["live"] = (len(rows), sum(r[2] for r in rows) / len(rows))
    if len(rows) < 300:
        return
    cut = int(len(rows) * 0.75)

    def fit(data):
        a, b = 0.0, 1.0
        for _ in range(30):            # Ньютон для 2 параметров: y ~ sigm(a + b·logit(p))
            ga = gb = haa = hab = hbb = 0.0
            for p_, y, _ in data:
                x = logit(p_)
                z = sigm(a + b * x)
                ga += z - y
                gb += (z - y) * x
                h = z * (1 - z)
                haa += h
                hab += h * x
                hbb += h * x * x
            haa += 1e-3
            hbb += 1e-3
            det = haa * hbb - hab * hab
            if det <= 0:
                break
            a -= (hbb * ga - hab * gb) / det
            b -= (haa * gb - hab * ga) / det
        return a, b
    a, b = fit(rows[:cut])
    raw = sum((p_ - y) ** 2 for p_, y, _ in rows[cut:]) / (len(rows) - cut)
    cal = sum((sigm(a + b * logit(p_)) - y) ** 2 for p_, y, _ in rows[cut:]) / (len(rows) - cut)
    if cal < raw - 0.001:
        st["cal"] = fit(rows)


def tt_match_prob(sa, sb, cur_set_p, set_p, need=3):
    """Вероятность выиграть матч (до need сетов): текущий сет с вероятностью cur_set_p, дальше set_p."""
    memo = {}

    def g(x, y):
        if x >= need:
            return 1.0
        if y >= need:
            return 0.0
        if (x, y) not in memo:
            memo[(x, y)] = set_p * g(x + 1, y) + (1 - set_p) * g(x, y + 1)
        return memo[(x, y)]
    return cur_set_p * g(sa + 1, sb) + (1 - cur_set_p) * g(sa, sb + 1)


SET_RE = re.compile(r"(\d+)-(\d+)")


TT_BO7_LEAGUES = ("олимп", "чемпионат мира", "wtt champions", "wtt cup finals", "wtt finals", "grand smash")


def tt_parse(e, misc, kids, line):
    """-> dict матча: сеты, очки законченных сетов, текущий сет, кэфы матча/сетов."""
    comment = str(misc.get("comment", ""))
    inside = re.findall(r"\(([^)]*)\)", comment)
    pairs = [(int(a), int(b)) for a, b in SET_RE.findall(inside[0])] if inside else []
    done = [(a, b) for a, b in pairs if max(a, b) >= 11 and abs(a - b) >= 2]
    s1, s2 = int(misc.get("score1") or 0), int(misc.get("score2") or 0)
    cur_no = s1 + s2 + 1
    cur = (0, 0)
    sets_odds = {}
    set_tot = None
    for k in kids:
        mm = re.match(r"(\d+)", str(k.get("name", "")))
        if not mm or "сет" not in str(k.get("name", "")).lower():
            continue
        no = int(mm.group(1))
        fs = line.factors.get(k["id"], {})
        p1, p2 = (fs.get(921) or {}).get("v"), (fs.get(923) or {}).get("v")
        if p1 and p2:
            sets_odds[no] = (p1, p2)
        if no == cur_no:
            km = line.miscs.get(k["id"]) or {}
            cur = (int(km.get("score1") or 0), int(km.get("score2") or 0))
            bt = 99
            for fo, fu in TOTAL_PAIRS:         # тотал очков этого сета (если Фонбет его даёт)
                o, u = fs.get(fo), fs.get(fu)
                if o and u and o.get("v") and u.get("v") and o.get("pt") is not None and abs(o["v"] - 1.9) < bt:
                    bt, set_tot = abs(o["v"] - 1.9), (float(o["pt"]), o["v"], u["v"])
    if cur == (0, 0) and len(pairs) > len(done):      # текущий сет может быть последним в comment
        cur = pairs[-1]
    fs = line.factors.get(e["id"], {})
    tline = tover = tunder = None
    best = 99
    for fo, fu in TOTAL_PAIRS:             # тотал очков матча (если Фонбет его даёт)
        o, u = fs.get(fo), fs.get(fu)
        if o and u and o.get("v") and u.get("v") and o.get("pt") is not None and abs(o["v"] - 1.9) < best:
            best, tline, tover, tunder = abs(o["v"] - 1.9), str(o["pt"]), o["v"], u["v"]
    # до 4 побед (7 сетов): Фонбет даёт рынок 6-го/7-го сета, или сыграно больше 5 сетов,
    # или у кого-то уже 3 сета, а матч идёт дальше (есть очки в следующем сете / рынок на него)
    bo7 = (cur_no >= 6 or any(k >= 6 for k in sets_odds)
           or (max(s1, s2) >= 3 and (any(cur) or cur_no in sets_odds) and not misc.get("fin"))
           or bool(re.search(r"до 4|7 сет|best of 7|bo7", (comment + " " + str(e.get("name", ""))).lower())))
    return {"id": e["id"], "t1": e.get("team1", "?"), "t2": e.get("team2", "?"), "s1": s1, "s2": s2,
            "need": 4 if bo7 else 3, "tline": tline, "tover": tover, "tunder": tunder,
            "done": done, "cur_no": cur_no, "cur": cur, "fin": bool(misc.get("fin")),
            "started": bool(done or any(cur) or s1 or s2)
                       or (misc.get("st1") != "notStarted" and "не начался" not in comment.lower()),
            "p1": (fs.get(921) or {}).get("v"), "p2": (fs.get(923) or {}).get("v"), "sets_odds": sets_odds,
            "set_tot": set_tot}


def rel_seq(seq):
    """'2212' -> 'AABA': A — кто взял 1-й сет."""
    return "".join("A" if c == seq[0] else "B" for c in seq) if seq else ""


def pattern_name(rel):
    if len(rel) >= 3 and all(rel[i] != rel[i + 1] for i in range(len(rel) - 1)):
        return "чередование"
    if len(rel) >= 4 and rel[:4] in ("AABB",):
        return "2 через 2"
    if len(rel) >= 2 and len(set(rel)) == 1:
        return "серия сетов"
    return ""


class SetHistory:
    """Своя статистика хода сетов: закономерности (чередование, 2 через 2, камбэки) и привычки игроков."""

    def __init__(self, db):
        self.db = db
        self.pat = {}       # (risky, префикс) -> [следующий взял A, всего]
        self.base = {}      # (risky, длина) -> [A, всего] — «обычно» для сравнения
        self.pl = {}        # игрок -> {"W": [взял след., всего], "L": [...], "all": [сетов взял, всего]}
        self.h2h = {}       # (игрок, игрок) -> [побед 1-го, всего]
        self.parts = {}     # из чего сложилась последняя поправка: лига / игроки / очные (за 1-го игрока)
        self.ppat = {}      # (игрок, его ход последних сетов В/П) -> [взял следующий, всего] — лесенка игрока
        self.hpat = {}      # ((игрок, игрок), ход глазами 1-го по алфавиту) -> [1-й взял следующий, всего]
        self.hseq = {}      # (игрок, игрок) -> последние лесенки их очных матчей глазами 1-го
        self.n = 0
        self.elo, self.nsets = {}, {}
        self.lpat = {}      # (лига, префикс A/B) -> [следующий взял A, всего] — у каждой лиги своя статистика
        self.lbase = {}     # (лига, длина) -> [A, всего]
        self.lfull = {}     # (лига, весь ход сетов 1/2) -> матчей
        self.lfull_rel = {} # (лига, весь ход A/B) -> матчей
        self.ffull = {}     # (лига «все залы», весь ход 1/2) -> матчей
        for risky, t1, t2, seq, league in db.execute("SELECT risky, t1, t2, seq, league FROM tt_hist ORDER BY ts"):
            self._count(bool(risky), t1, t2, seq, league)
        self.cb_glob, self.cb_pl, self.cb_blown = {}, {}, {}
        for risky, player, opp, minp, won in db.execute("SELECT risky, player, opp, minp, won FROM tt_cb2"):
            self._cb(bool(risky), player, opp, minp, won)

    def _cb(self, risky, player, opp, minp, won):
        """Сет, где игрок был аутсайдером (шанс < 40%): отыгрался ли — против ожидаемого моделью."""
        if minp >= 0.4:
            return
        for d, k in ((self.cb_glob, risky), (self.cb_pl, player), (self.cb_blown, opp)):
            c = d.setdefault(k, [0, 0.0, 0])
            c[0] += won
            c[1] += minp
            c[2] += 1

    def add_set(self, t, setno, low, won1):
        if low[2] > 4:
            return               # видели сет не с начала — минимум шанса неточный
        for player, opp, minp, won in ((t["t1"], t["t2"], low[0], won1), (t["t2"], t["t1"], low[1], not won1)):
            self.db.execute("INSERT INTO tt_cb2 VALUES(?,?,?,?,?,?,?,?)", (time.time(), t["id"], setno,
                            int(t.get("risky", False)), player, opp, round(minp, 4), int(won)))
            self._cb(bool(t.get("risky", False)), player, opp, minp, int(won))

    def cb_factor(self, risky, trailing, leader):
        """Во сколько раз отстающий отыгрывается чаще (>1) или реже (<1), чем ждёт модель."""
        f, why, rg = 1.0, [], 1.0
        for d, k, text in ((self.cb_glob, risky, "в этих лигах отстающие отыгрывают сет"),
                           (self.cb_pl, trailing, f"{trailing} отыгрывает проигрышный сет"),
                           (self.cb_blown, leader, f"{leader} упускает выигрышный сет")):
            c = d.get(k)
            if not c or c[2] < (5 if d is self.cb_glob else TT_CB_MIN_N):
                continue
            r = (c[0] + TT_CB_K) / (c[1] + TT_CB_K)
            if d is self.cb_glob:
                rg = r
                f *= r
            else:
                f *= r / rg          # игрок — относительно лиги (лигу уже учли)
            if abs(r - 1) >= 0.1:
                why.append(f"{text}: {c[0]} раз из {c[2]} (модель ждала {c[1]:.0f}) → ×{r:.2f}")
        return max(0.6, min(1.8, f)), why

    def _elo(self, t1, t2, seq):
        for c in seq:
            r1, r2 = self.elo.get(t1, 1500.0), self.elo.get(t2, 1500.0)
            e1 = 1 / (1 + 10 ** ((r2 - r1) / 400))
            d = TT_ELO_K * ((c == "1") - e1)
            self.elo[t1], self.elo[t2] = r1 + d, r2 - d
            self.nsets[t1] = self.nsets.get(t1, 0) + 1
            self.nsets[t2] = self.nsets.get(t2, 0) + 1

    def elo_set(self, t1, t2):
        """Шанс 1-го взять сет по рейтингу + на скольких сетах он держится (меньший из двух)."""
        n = min(self.nsets.get(t1, 0), self.nsets.get(t2, 0))
        if n < TT_ELO_MIN:
            return None, n
        r1, r2 = self.elo.get(t1, 1500.0), self.elo.get(t2, 1500.0)
        return 1 / (1 + 10 ** ((r2 - r1) / 400)), n

    def _count(self, risky, t1, t2, seq, league=None):
        if len(seq) < 3:
            return
        self.n += 1
        self._elo(t1, t2, seq)
        rel = rel_seq(seq)
        lg = league_key(league)
        if lg:
            self.lfull[(lg, seq)] = self.lfull.get((lg, seq), 0) + 1
            self.lfull_rel[(lg, rel)] = self.lfull_rel.get((lg, rel), 0) + 1
            for g in (lg, league_family(lg)):           # и зал, и вся лига (все залы вместе)
                if not g:
                    continue
                if g != lg:
                    self.ffull[(g, seq)] = self.ffull.get((g, seq), 0) + 1
                for k in range(1, len(rel)):
                    c = self.lpat.setdefault((g, rel[:k]), [0, 0])
                    c[0] += rel[k] == "A"
                    c[1] += 1
                    b = self.lbase.setdefault((g, k), [0, 0])
                    b[0] += rel[k] == "A"
                    b[1] += 1
        for k in range(1, len(rel)):
            for key, nxt in (((risky, rel[:k]), rel[k]),):
                c = self.pat.setdefault(key, [0, 0])
                c[0] += nxt == "A"
                c[1] += 1
            b = self.base.setdefault((risky, k), [0, 0])
            b[0] += rel[k] == "A"
            b[1] += 1
        for name, me in ((t1, "1"), (t2, "2")):
            for i in range(1, len(seq)):                   # лесенка самого игрока: его В/П перед сетом
                mine = "".join("В" if c == me else "П" for c in seq[:i])
                for dep in range(1, min(PL_DEPTH, i) + 1):
                    r = self.ppat.setdefault((name, mine[-dep:]), [0, 0])
                    r[0] += seq[i] == me
                    r[1] += 1
            d = self.pl.setdefault(name, {"W": [0, 0], "L": [0, 0], "all": [0, 0]})
            for i, c in enumerate(seq):
                d["all"][0] += c == me
                d["all"][1] += 1
                if i:
                    r = d["W" if seq[i - 1] == me else "L"]
                    r[0] += c == me
                    r[1] += 1
        key = tuple(sorted((t1, t2)))
        me0 = "1" if t1 == key[0] else "2"             # очная лесенка — глазами 1-го по алфавиту
        mine0 = "".join("В" if c == me0 else "П" for c in seq)
        for i in range(1, len(seq)):
            for dep in range(1, min(PL_DEPTH, i) + 1):
                r = self.hpat.setdefault((key, mine0[:i][-dep:]), [0, 0])
                r[0] += seq[i] == me0
                r[1] += 1
        hs = self.hseq.setdefault(key, [])
        hs.append(mine0)
        del hs[:-6]
        h = self.h2h.setdefault(key, [0, 0])
        h[0] += (seq.count("1") > seq.count("2")) == (t1 == key[0])
        h[1] += 1

    def add(self, t, risky, league):
        """Законченный матч — в историю. -> True, если записан впервые."""
        seq = "".join("1" if a > b else "2" for a, b in t["done"])
        if len(seq) < 3 or max(seq.count("1"), seq.count("2")) < t.get("need", 3):
            return False
        cur = self.db.execute("INSERT OR IGNORE INTO tt_hist VALUES(?,?,?,?,?,?,?,?)",
                              (t["id"], time.time(), league, int(risky), t["t1"], t["t2"], seq,
                               " ".join(f"{a}-{b}" for a, b in t["done"])))
        if cur.rowcount:
            self._count(risky, t["t1"], t["t2"], seq, league)
            return True
        return False

    def adjust(self, t, risky):
        """Поправка к шансу 1-го игрока взять текущий сет + объяснения (по закономерностям базы)."""
        seq = "".join("1" if a > b else "2" for a, b in t["done"])
        if not seq:
            return 0.0, []
        adj, why = 0.0, []
        self.parts = {}
        rel = rel_seq(seq)
        lg = league_key(t.get("league"))
        lc, lb = self.lpat.get((lg, rel)), self.lbase.get((lg, len(rel)))
        fam = league_family(lg)
        if fam and not (lc and lc[1] >= TT_LEAGUE_MIN):     # в зале мало — берём всю лигу (все залы)
            fc_, fb_ = self.lpat.get((fam, rel)), self.lbase.get((fam, len(rel)))
            if fc_ and fc_[1] >= TT_LEAGUE_MIN:
                lg, lc, lb = fam, fc_, fb_
        where = "в базе"
        maxadj = TT_HIST_MAX_ADJ
        if lc and lb and lc[1] >= TT_LEAGUE_MIN and lb[1]:
            c, b, where = lc, lb, f"в лиге «{lg}»"          # своя лига — своя статистика
            if lc[1] >= TT_LEAGUE_STRONG:
                maxadj = TT_LEAGUE_MAX_ADJ
        else:
            c, b = self.pat.get((risky, rel)), self.base.get((risky, len(rel)))
        inlg = where != "в базе"
        if c and b and c[1] >= (TT_LEAGUE_MIN if inlg else TT_HIST_MIN) and b[1]:
            rate, usual = c[0] / c[1], (0.5 if inlg else b[0] / b[1])   # в лиге — против «50 на 50»
            w = c[1] / (c[1] + TT_HIST_K)
            d = (rate - usual) * w * (1 if seq[0] == "1" else -1)
            adj += d
            self.parts["лига"] = d
            who = t["t1"] if seq[0] == "1" else t["t2"]
            other = t["t2"] if seq[0] == "1" else t["t1"]
            pn = pattern_name(rel)
            sur = lambda n: str(n).split()[0]
            why.append(f"ход сетов {'-'.join(sur(t['t1']) if x == '1' else sur(t['t2']) for x in seq)}"
                       f"{' (' + pn + ')' if pn else ''}: {where} {c[1]} таких матчей, следующий сет брал "
                       f"{who} в {pct(rate)} (обычно {pct(usual)}), {other} — в {pct(1 - rate)}")
        last = seq[-1]
        padj, pwhy = self.player_ladder(t) if TT_PLAYER_LADDER else (0.0, [])
        adj += padj
        why += [f"лесенка игрока: {x}" for x in pwhy]
        done_pl = {x.split(" после")[0] for x in pwhy}
        for name, me, sign in ((t["t1"], "1", 1), (t["t2"], "2", -1)):
            d = self.pl.get(name)
            if not d or str(name).split()[0] in done_pl:     # своя лесенка уже учтена
                continue
            kind = "W" if last == me else "L"
            r, a = d[kind], d["all"]
            if r[1] >= TT_HIST_MIN // 2 and a[1]:
                rate, usual = r[0] / r[1], a[0] / a[1]
                w = r[1] / (r[1] + TT_HIST_K)
                adj += sign * (rate - usual) * w * 0.5     # половина: частично то же, что и ход сетов
                what = "после выигранного сета" if kind == "W" else "после проигранного сета (камбэк)"
                why.append(f"{name} {what} берёт следующий в {pct(rate)} (всего сетов берёт {pct(usual)}, "
                           f"случаев {r[1]})")
        h = self.h2h.get(tuple(sorted((t["t1"], t["t2"]))))
        if h and h[1] >= 5:      # 1–4 встречи — шум, не показываем
            first = tuple(sorted((t["t1"], t["t2"])))[0]
            why.append(f"личные встречи в базе: {first} выиграл {h[0]} из {h[1]}")
        return max(-maxadj, min(maxadj, adj)), why

    def player_pat(self, name, mine):
        """Самая длинная лесенка игрока (до PL_DEPTH сетов), по которой есть от PL_MIN его матчей."""
        for dep in range(min(PL_DEPTH, len(mine)), 0, -1):
            r = self.ppat.get((name, mine[-dep:]))
            if r and r[1] >= PL_MIN:
                return mine[-dep:], r
        return None, None

    def player_ladder(self, t):
        """По каждому игроку — его собственная история: после такого же своего хода сетов брал ли следующий."""
        seq = "".join("1" if a > b else "2" for a, b in t["done"])
        if not seq:
            return 0.0, []
        adj, out = 0.0, []
        self.parts.pop("игроки", None)
        self.parts.pop("очные", None)
        for name, me, sign in ((t["t1"], "1", 1), (t["t2"], "2", -1)):
            mine = "".join("В" if c == me else "П" for c in seq)
            pat, r = self.player_pat(name, mine)
            if not r:
                continue
            rate = r[0] / r[1]
            x = sign * (rate - 0.5) * r[1] / (r[1] + TT_HIST_K) * 0.5
            adj += x
            self.parts["игроки"] = self.parts.get("игроки", 0.0) + x
            out.append(f"{str(name).split()[0]} после своих {pat}: брал следующий {r[0]} из {r[1]} ({pct(rate)})")
        key = tuple(sorted((t["t1"], t["t2"])))          # их совместные (очные) матчи
        me0 = "1" if t["t1"] == key[0] else "2"
        mine0 = "".join("В" if c == me0 else "П" for c in seq)
        sur = lambda n: str(n).split()[0]
        for dep in range(min(PL_DEPTH, len(mine0)), 0, -1):
            r = self.hpat.get((key, mine0[-dep:]))
            if r and r[1] >= H2H_MIN:
                rate = r[0] / r[1]
                x = (1 if me0 == "1" else -1) * (rate - 0.5) * r[1] / (r[1] + TT_HIST_K) * 0.5
                adj += x
                self.parts["очные"] = x
                who, k_ = (key[0], r[0]) if rate >= 0.5 else (key[1], r[1] - r[0])
                out.append(f"очные {sur(key[0])}–{sur(key[1])}: после такого же хода ({mine0[-dep:]} у {sur(key[0])}) "
                           f"следующий брал {sur(who)} {k_} из {r[1]}")
                break
        hs = self.hseq.get(key)
        if hs and len(hs) >= 2:
            out.append(f"их прошлые матчи (глазами {sur(key[0])}): " + " · ".join(hs[-4:]))
        return max(-PL_MAX_ADJ, min(PL_MAX_ADJ, adj)), out

    def ladder(self, t):
        """Лесенка: после такого же хода сетов в этой лиге — кто брал следующий (для строки в прогнозе)."""
        seq = "".join("1" if a > b else "2" for a, b in t["done"])
        if not seq:
            return None
        rel = rel_seq(seq)
        lg = league_key(t.get("league"))
        c = self.lpat.get((lg, rel))
        fam = league_family(lg)
        if fam and (not c or c[1] < TT_LEAGUE_MIN) and (self.lpat.get((fam, rel)) or [0, 0])[1] >= TT_LEAGUE_MIN:
            lg, c = fam, self.lpat[(fam, rel)]
        if not c or c[1] < TT_LEAGUE_MIN:
            return None
        rate = c[0] / c[1]
        nxt = seq[0] if rate >= 0.5 else ("2" if seq[0] == "1" else "1")
        who = t["t1"] if nxt == "1" else t["t2"]
        sur = lambda n: str(n).split()[0]
        path = " ".join("П1" if x == "1" else "П2" for x in seq)
        return f"🪜 Лесенка «{lg}»: после {path} → следующий брал {'П1' if nxt == '1' else 'П2'} ({sur(who)}) в {pct(max(rate, 1 - rate))} ({c[1]} матчей)"

    def ladder_report(self, top=6):
        """По каждой лиге: самые частые полные лесенки и куда идёт следующий сет после каждого начала."""
        leagues = {}
        for (lg, seq), n in list(self.ffull.items()) + list(self.lfull.items()):   # сначала лиги целиком
            leagues.setdefault(lg, []).append((n, seq))
        out = []
        for lg, rows in sorted(leagues.items(), key=lambda x: -sum(n for n, _ in x[1])):
            tot = sum(n for n, _ in rows)
            if tot < TT_LEAGUE_MIN:
                continue
            out.append(f"\n🏓 {lg} — {tot} матчей")
            out.append("  частые лесенки: " + " · ".join(
                f"{' '.join('П1' if c == '1' else 'П2' for c in seq)} {n / tot:.0%}" for n, seq in sorted(rows, reverse=True)[:top]))
            nx = []
            for (l2, pre), (a, n) in self.lpat.items():
                if l2 == lg and n >= TT_LEAGUE_MIN and len(pre) >= 2:
                    r = a / n
                    if abs(r - 0.5) >= 0.12:
                        nx.append((abs(r - 0.5), f"{'-'.join(pre)} → {'A' if r >= 0.5 else 'B'} {max(r, 1 - r):.0%} ({n})"))
            if nx:
                out.append("  сильные продолжения (A — взявший 1-й сет): " + " · ".join(x for _, x in sorted(nx, reverse=True)[:top]))
        return ("🪜 ЛЕСЕНКИ СЕТОВ ПО ЛИГАМ" + "".join("\n" + x for x in out)) if out else \
            f"Лесенки: пока мало матчей в базе (нужно от {TT_LEAGUE_MIN} в лиге)."


TT_PLAYER_LADDER = False   # лесенки игроков и очных встреч — выключены (копятся, но в расчёт и чат не идут)
TT_FINAL_LADDER = False    # итоговая лесенка и строка «🧮 Итог» — выключены, вместо них «Вероятный ход»
PL_DEPTH, PL_MIN, PL_MAX_ADJ = 3, 8, 0.10
H2H_MIN = 4             # очная лесенка пары — от стольких их случаев   # лесенка игрока: до 3 прошлых сетов, от 8 его случаев
TT_LEAGUE_MIN = 20       # своя статистика лиги — от стольких матчей с таким же ходом сетов
TT_LEAGUE_STRONG = 60    # от стольких — лесенке лиги можно сильнее сдвигать шанс
TT_LEAGUE_MAX_ADJ = 0.25


def league_family(lg):
    """Все залы одной лиги вместе: «Россия. Лига Про А5. Москва» → «Россия. Лига Про (все залы)»,
    «Setka Cup. Прага» → «Setka Cup (все залы)». Нужна, когда в отдельном зале матчей ещё мало."""
    if not lg:
        return ""
    m = re.search(r"\s+[АA]\d+\b", lg)
    if m:
        return lg[:m.start()].rstrip(". ") + " (все залы)"
    head = lg.split(". ")[0]
    if head != lg and re.search(r"cup|лига|league|series", head, re.I):
        return head + " (все залы)"
    return ""


def league_key(league):
    """Лига как отдельный турнир: «Лига Про. Москва», «А4», «Setka Cup»… — без пола/даты в конце."""
    if not league:
        return ""
    s = re.sub(r"\s+", " ", str(league)).strip()
    s = re.sub(r"\.?\s*(мужчины|женщины|men|women)\s*$", "", s, flags=re.I)
    return s[:60]


def tt_set_points(a, b, p, cap=60):
    """Сет из счёта a:b: {всего очков в сете: вероятность} отдельно для победы 1-го и 2-го."""
    w1, w2, states = {}, {}, {(a, b): 1.0}
    while states:
        new = {}
        for (x, y), pr in states.items():
            for (nx, ny), q in (((x + 1, y), p), ((x, y + 1), 1 - p)):
                m, n = pr * q, nx + ny
                if nx >= 11 and nx - ny >= 2:
                    w1[n] = w1.get(n, 0) + m
                elif ny >= 11 and ny - nx >= 2:
                    w2[n] = w2.get(n, 0) + m
                elif n < cap:
                    new[(nx, ny)] = new.get((nx, ny), 0) + m
        states = new
    return w1, w2


_FRESH = {}


def tt_total_dist(t, p):
    """Распределение тотала очков всего матча (сыгранные очки + модель на оставшиеся)."""
    played = sum(a + b for a, b in t["done"])
    c1, c2 = tt_set_points(*t["cur"], p)
    key = round(p, 3)
    if key not in _FRESH:
        if len(_FRESH) > 500:
            _FRESH.clear()
        _FRESH[key] = tt_set_points(0, 0, p)
    f1, f2 = _FRESH[key]
    states = {}
    for dist, st in ((c1, (t["s1"] + 1, t["s2"])), (c2, (t["s1"], t["s2"] + 1))):
        d = states.setdefault(st, {})
        for n, pr in dist.items():
            d[n] = d.get(n, 0) + pr
    final = {}
    while states:
        new = {}
        for (sa, sb), d in states.items():
            if sa >= t.get("need", 3) or sb >= t.get("need", 3):
                for n, pr in d.items():
                    final[n + played] = final.get(n + played, 0) + pr
                continue
            for fd, st in ((f1, (sa + 1, sb)), (f2, (sa, sb + 1))):
                nd = new.setdefault(st, {})
                for n, pr in d.items():
                    for m, q in fd.items():
                        if pr * q > 1e-7:
                            nd[n + m] = nd.get(n + m, 0) + pr * q
        states = new
    return final


def market_point_p(o1, o2):
    """Вероятность очка, при которой модель даёт тот же шанс на матч, что и кэфы (бисекция)."""
    if not (o1 and o2):
        return 0.5
    target = (1 / o1) / (1 / o1 + 1 / o2)
    lo, hi = 0.30, 0.70
    for _ in range(30):
        mid = (lo + hi) / 2
        if tt_match_prob(0, 0, tt_set_prob(0, 0, mid), tt_set_prob(0, 0, mid)) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def score_dist(s):
    """Точный счёт матча до 3 побед при шансе на сет s: {'3:0': p, ..., '0:3': p}."""
    q = 1 - s
    return {"3:0": s ** 3, "3:1": 3 * s ** 3 * q, "3:2": 6 * s ** 3 * q * q,
            "0:3": q ** 3, "1:3": 3 * q ** 3 * s, "2:3": 6 * q ** 3 * s * s}


def p_for_set(target):
    lo, hi = 0.2, 0.8
    for _ in range(25):
        mid = (lo + hi) / 2
        if tt_set_prob(0, 0, mid) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def tt_prob_line(t):
    pr = t.get("pr")
    if not pr:
        return ""
    note = "" if pr["known"] else " (без кэфов до матча — грубее)"
    hist = ""
    if pr.get("adj"):
        hist = (f"\nХод сетов: модель {'+' if pr['adj'] > 0 else '−'}{abs(pr['adj']) * 100:.0f} п.п. "
                f"{t['t1']} (итог выше — вместе с кэфом Фонбета)")
    fut = ""
    for k, (pl, w, _) in (pr.get("future") or {}).items():
        will = "" if pl > 0.995 else f" (будет с вер. {pct(pl)})"
        fut += f"\n{k}-й сет{will}: {t['t1']} {pct(w)} · {t['t2']} {pct(1 - w)}"
    sc = pr.get("scores") or {}
    top = " · ".join(f"{k} {pct(v)}" for k, v in sorted(sc.items(), key=lambda kv: -kv[1])[:3])
    tot = ""
    if pr.get("total"):
        T = pr["total"]
        tot = (f"\nТотал очков матча: ждём ~{T['mean']:.0f}; ТБ {T['line']} — {pct(T['over'])}, "
               f"ТМ — {pct(1 - T['over'])}")
        if T["mkt"] is not None:
            tot += f" (Фонбет: ТБ {t['tover']} / ТМ {t['tunder']} → рынок ТБ {pct(T['mkt'])})"
    return (f"Шанс взять {t['cur_no']}-й сет: {t['t1']} {pct(pr['set'])} · {t['t2']} {pct(1 - pr['set'])}{fut}\n"
            f"Шанс выиграть матч: {t['t1']} {pct(pr['match'])} · {t['t2']} {pct(1 - pr['match'])}{note}"
            + (f"\nВероятный счёт: {top}" if top else "") + tot + hist
            + "".join("\n• " + w for w in (pr.get("cbwhy") or [])))


TT_SHORT = True          # настольный теннис: коротко — только «что выбрать» по следующему сету и тоталу
TT_NEXT_ONLY = True      # настольный теннис: только СЛЕДУЮЩИЙ сет (подробно) и тотал — без дальних сетов и матча


def tt_ahead_line(t):
    """Только наперёд: следующий сет (подробно) и тотал очков — без идущего сета, дальних сетов и исхода матча."""
    pr = t.get("pr")
    if not pr:
        return ""
    lines = []
    fut = sorted((pr.get("future") or {}).items())
    if TT_NEXT_ONLY:
        fut = [(k, v) for k, v in fut if k == t["cur_no"] + 1]
    for k, (pl, w, _) in fut:
        will = "" if pl > 0.995 else f" (будет с вер. {pct(pl)})"
        fav = t["t1"] if w >= 0.5 else t["t2"]
        lines.append(f"{k}-й сет{will}: {t['t1']} {pct(w)} · {t['t2']} {pct(1 - w)} → {fav}")
        for x in pr.get("next_detail") or []:
            lines.append("  " + x)
    if not TT_NEXT_ONLY:
        lines.append(f"Матч: {t['t1']} {pct(pr['match'])} · {t['t2']} {pct(1 - pr['match'])}"
                     + ("" if pr["known"] else " (без кэфов до матча — грубее)"))
        sc = pr.get("scores") or {}
        top = " · ".join(f"{k} {pct(v)}" for k, v in sorted(sc.items(), key=lambda kv: -kv[1])[:3])
        if top:
            lines.append(f"Вероятный счёт: {top}")
    if pr.get("total"):
        T = pr["total"]
        tot = f"Тотал очков матча: ждём ~{T['mean']:.0f}; ТБ {T['line']} — {pct(T['over'])}, ТМ — {pct(1 - T['over'])}"
        if T["mkt"] is not None:
            tot += f" (Фонбет ТБ {t['tover']} / ТМ {t['tunder']})"
        lines.append(tot)
    return "\n".join(lines)


def tt_fc_line(t):
    fc = t.get("fc")
    if not fc:
        return ""
    top = " · ".join(f"{k} {pct(v)}" for k, v in fc["dist"][:3])
    tot = ""
    if fc.get("tmean"):
        tot = f"\nТотал очков матча: ждём ~{fc['tmean']:.0f}; ТБ {fc['tline']} — {pct(fc['tover'])}, ТМ — {pct(1 - fc['tover'])}"
        if t.get("tover") and t.get("tunder"):
            tot += f" (Фонбет ТБ {t['tover']} / ТМ {t['tunder']})"
    return (f"Прогноз: матч {t['t1']} {pct(fc['match'])} · {t['t2']} {pct(1 - fc['match'])}\n"
            f"1-й сет: {t['t1']} {pct(fc['set'])} · {t['t2']} {pct(1 - fc['set'])} (и каждый следующий примерно так же)"
            f"\nВероятный счёт: {top}{tot}"
            + ("" if fc["elo"] else "\n(игроков ещё мало в базе — прогноз только по кэфам)"))


class TTRating:
    """Свой рейтинг игроков по очкам — не зависит от кэфов Фонбета. После каждого матча: сколько очков взял
    каждый против кого (а не только кто победил — так видно силу точнее). Свежие матчи весят больше старых
    (форма сегодня), у новичка рейтинг осторожный — около среднего. Настройки подбирает сам по базе."""

    def __init__(self, db):
        self.db = db
        self.v0, self.q, self.rx = RT_V0, RT_Q, RT_RX
        self.r, self.cache, self.info = {}, {}, {}
        self.tune_ts, self.nmatch = time.time() - RT_TUNE_EVERY + 600, 0     # первая настройка — через 10 мин
        try:
            db.execute("CREATE INDEX IF NOT EXISTS tt_hist_ts ON tt_hist(ts)")
            self.rebuild()
        except sqlite3.Error:
            pass

    @staticmethod
    def pts(sets):
        pa = pb = 0
        for x in str(sets or "").split():
            try:
                a, b = map(int, x.split("-"))
            except ValueError:
                return None
            pa, pb = pa + a, pb + b
        return pa, pb

    def history(self, db=None):
        out = []
        for mid, ts, t1, t2, sets in (db or self.db).execute(
                "SELECT id, ts, t1, t2, sets FROM tt_hist WHERE ts >= ? ORDER BY ts", (time.time() - RT_DAYS * 86400,)):
            pp = self.pts(sets)
            if pp and pp[0] + pp[1] >= 20 and t1 and t2:
                out.append((mid, ts, t1, t2, pp[0], pp[1], sets))
        return out

    @staticmethod
    def _upd(r, n1, n2, pa, pb, ts, v0, q, rx):
        """Фильтр Калмана на разницу сил: доля взятых очков в матче — наблюдение, чем больше очков — тем точнее."""
        A, B = r.get(n1), r.get(n2)
        if A is None:
            A = r[n1] = [0.0, v0, ts, 0]
        if B is None:
            B = r[n2] = [0.0, v0, ts, 0]
        for x in (A, B):
            x[1] = min(v0, x[1] + q * max(0.0, ts - x[2]) / 86400)     # давно не играл — меньше уверены в форме
            x[2] = ts
        n = pa + pb
        sh = (pa + 0.5) / (n + 1)
        R = 1 / (n * sh * (1 - sh)) + rx
        S = A[1] + B[1] + R
        y = math.log(sh / (1 - sh)) - (A[0] - B[0])
        ka, kb = A[1] / S, B[1] / S
        A[0] += ka * y
        B[0] -= kb * y
        A[1] -= ka * A[1]
        B[1] -= kb * B[1]
        A[3] += 1
        B[3] += 1

    def rebuild(self, db=None):
        r = {}
        hist = self.history(db)
        for _, ts, t1, t2, pa, pb, _ in hist:
            self._upd(r, t1, t2, pa, pb, ts, self.v0, self.q, self.rx)
        self.r, self.cache, self.nmatch = r, {}, len(hist)

    def add(self, t1, t2, sets, ts=None):
        pp = self.pts(sets)
        if pp and pp[0] + pp[1] >= 20:
            self._upd(self.r, t1, t2, pp[0], pp[1], ts or time.time(), self.v0, self.q, self.rx)
            self.nmatch += 1

    def diff(self, t1, t2):
        a, b = self.r.get(t1), self.r.get(t2)
        return (a[0] if a else 0.0) - (b[0] if b else 0.0)

    def _lg(self, d, cache):
        d = round(d, 3)
        v = cache.get(d)
        if v is None:
            if len(cache) > 5000:
                cache.clear()
            v = cache[d] = max(-3.0, min(3.0, logit(tt_set_prob(0, 0, sigm(d)))))
        return v

    def set_logit(self, t1, t2):
        """Шанс 1-го взять сет по нашему рейтингу (логит, ±3) — признак для самообучения."""
        return self._lg(self.diff(t1, t2), self.cache)

    def known(self, name, n=5):
        x = self.r.get(name)
        return bool(x and x[3] >= n)

    def score(self, hist, v0, q, rx):
        """Ошибка (Brier) рейтинга до матча на сетах второй половины истории — для подбора настроек."""
        r, cache, se, n = {}, {}, 0.0, 0
        half = hist[len(hist) // 2][1] if hist else 0
        for _, ts, t1, t2, pa, pb, sets in hist:
            if ts >= half:
                a, b = r.get(t1), r.get(t2)
                if a and b and a[3] >= 3 and b[3] >= 3:
                    p = sigm(self._lg(a[0] - b[0], cache))
                    for x in sets.split():
                        sa, sb = x.split("-")
                        se += (p - (1.0 if int(sa) > int(sb) else 0.0)) ** 2
                        n += 1
            self._upd(r, t1, t2, pa, pb, ts, v0, q, rx)
        return (se / n if n else None), n

    def tune(self):
        """Сам подбирает настройки рейтинга (разброс сил, как быстро меняется форма, шум матча) по своей базе.
        Меняет, только если так заметно точнее. -> True, если настройки поменялись."""
        self.tune_ts = time.time()
        hist = self.history()[-6000:]           # последние ~8 дней — хватает, и подбор занимает секунды
        if len(hist) < 400:
            self.info = {"n": len(hist)}
            return False
        cur, n = self.score(hist, self.v0, self.q, self.rx)
        best, bp = cur, (self.v0, self.q, self.rx)
        for v0 in (0.006, 0.012, 0.024):
            for q in (0.0, 0.01, 0.04):
                for rx in (0.0, 0.01, 0.03):
                    if (v0, q, rx) == (self.v0, self.q, self.rx):
                        continue
                    b, _ = self.score(hist, v0, q, rx)
                    if b is not None and best is not None and b < best - 0.0003:
                        best, bp = b, (v0, q, rx)
        changed = bp != (self.v0, self.q, self.rx)
        if changed:
            self.v0, self.q, self.rx = bp
            self.rebuild()
        self.info = {"n": len(hist), "sets": n, "brier": best}
        return changed

    def backfill(self, redo=False):
        """Старые прогнозы (до рейтинга) получают рейтинг на момент прогноза — только по матчам, сыгранным ДО него:
        будущее в обучение не подглядывает. Тогда проверить пользу рейтинга можно сразу, а не через сутки."""
        db = self.db
        lim = time.time() - RT_BACKFILL_DAYS * 86400
        if redo:
            db.execute("UPDATE tt_pred SET c11=NULL WHERE kind IN ('set','next') AND ts >= ?", (lim,))
        rows = db.execute("SELECT rowid, id, ts FROM tt_pred WHERE c11 IS NULL AND kind IN ('set','next') AND ts >= ?",
                          (lim,)).fetchall()
        if not rows:
            return 0
        hist = self.history()
        names = {mid: (t1, t2) for mid, _, t1, t2, *_ in hist}
        ev = [(ts, 1, t1, t2, pa, pb) for _, ts, t1, t2, pa, pb, _ in hist] + [(ts, 0, rowid, mid) for rowid, mid, ts in rows]
        ev.sort(key=lambda e: (e[0], e[1]))
        r, cache, upd = {}, {}, []
        for e in ev:
            if e[1] == 1:
                self._upd(r, e[2], e[3], e[4], e[5], e[0], self.v0, self.q, self.rx)
                continue
            nm = names.get(e[3])
            if not nm:
                upd.append((0.0, e[2]))
                continue
            a, b = r.get(nm[0]), r.get(nm[1])
            upd.append((self._lg((a[0] if a else 0.0) - (b[0] if b else 0.0), cache), e[2]))
        db.executemany("UPDATE tt_pred SET c11=? WHERE rowid=?", upd)
        db.commit()
        return len(upd)

    def report(self, learn=None):
        nk = sum(1 for x in self.r.values() if x[3] >= 10)
        out = [f"📈 Свой рейтинг игроков (по очкам, без Фонбета): {len(self.r)} игроков, у {nk} — 10+ матчей "
               f"(по {self.nmatch} матчам за {RT_DAYS} дн.)"]
        if self.info.get("brier") is not None:
            out.append(f"  сам по себе угадывает сеты с ошибкой {self.info['brier']:.4f} на {self.info['sets']} сетах "
                       f"(монетка 0.2500) · настройки: разброс {self.v0:g}, форма {self.q:g}/сутки, шум {self.rx:g}")
        for kind, nm in (("set", "сет в начале"), ("next", "следующий сет по ходу идущего")):
            v = (getattr(learn, "rt_info", {}) or {}).get(kind) if learn else None
            if not v:
                continue
            if v[1] is None:
                out.append(f"  {nm}: копит прогнозы с рейтингом ({v[0]} из 300)")
                continue
            out.append(f"  {nm}: без рейтинга {v[1]:.4f} → с рейтингом {v[2]:.4f}"
                       + (f" · Фонбет {v[3]:.4f}" if v[3] is not None else "")
                       + (f" · рейтинг один {v[6]:.4f}" if v[6] is not None else "")
                       + (" → учитываю ✅" if v[4] else " → пока не помогает — не учитываю"))
        return "\n".join(out)


class TTLearn:
    """Самообучение: каждый прогноз (следующий сет, матч, тотал очков) записывается, после матча сверяется
    с итогом, и раз в 30 мин сканер переучивается: насколько верить своей модели, а насколько — рынку,
    и на сколько очков он ошибается в тотале. Чем больше база — тем точнее."""

    def __init__(self, db, rating=None, backfill=True):
        self.db = db
        db.execute("""CREATE TABLE IF NOT EXISTS tt_pred(ts REAL, id INT, stage INT, kind TEXT, risky INT,
                      pm REAL, pk REAL, pf REAL, y REAL, PRIMARY KEY(id, stage, kind))""")
        for col in ("c1", "c2", "line", "c3", "c4", "c5", "c6", "c7", "c8", "c9", "c10"):
            try:
                db.execute(f"ALTER TABLE tt_pred ADD COLUMN {col} REAL DEFAULT 0")
            except sqlite3.Error:
                pass
        try:
            db.execute("ALTER TABLE tt_pred ADD COLUMN c11 REAL")       # свой рейтинг (NULL — ещё не посчитан)
        except sqlite3.Error:
            pass
        db.execute("CREATE INDEX IF NOT EXISTS tt_pred_kts ON tt_pred(kind, ts)")
        db.execute("CREATE TABLE IF NOT EXISTS tt_p0(id INTEGER PRIMARY KEY, ts REAL, p0 REAL, sets TEXT)")
        db.commit()
        self.w, self.n, self.bias, self.fit_ts, self.rep_ts = {}, {}, {}, 0, time.time()
        self.vroi = {}
        self.prior_info = None
        self.rating = rating
        self.rt_use, self.rt_info = {}, {}
        if rating and RT_ON and backfill:
            try:
                rating.backfill()
            except sqlite3.Error as e:
                LOG.append(f"⚠️ рейтинг: {e}")
        self.fit()

    def log_p0(self, t, p0):
        if p0 is None or not t.get("done"):
            return
        self.db.execute("INSERT OR IGNORE INTO tt_p0 VALUES(?,?,?,?)",
                        (t["id"], time.time(), round(p0, 5), " ".join(f"{a}-{b}" for a, b in t["done"])))

    def tune_prior(self):
        """Какой вес оценки до матча точнее угадывал следующий сет в прошлых матчах — тот и берём."""
        global TT_PRIOR
        rows = self.db.execute("SELECT p0, sets FROM tt_p0 ORDER BY ts DESC LIMIT 4000").fetchall()
        data = []
        for p0, sets in rows:
            try:
                sc = [tuple(map(int, x.split("-"))) for x in sets.split()]
            except ValueError:
                continue
            pa = pb = 0
            for a, b in sc:
                if pa + pb:
                    data.append((p0, pa, pb, 1.0 if a > b else 0.0))
                pa, pb = pa + a, pb + b
        if len(data) < TT_PRIOR_MIN:
            self.prior_info = (TT_PRIOR, len(data), None)
            return
        err = {}
        for w in TT_PRIOR_GRID:
            e = 0.0
            for p0, pa, pb, y in data:
                q = tt_set_prob(0, 0, (w * p0 + pa) / (w + pa + pb))
                e += (q - y) ** 2
            err[w] = e / len(data)
        best = min(err, key=err.get)
        if err[best] < err.get(TT_PRIOR, 9) - 0.0005:     # меняем, только если реально точнее
            if best != TT_PRIOR:
                print(f"🏓 вес оценки до матча: {TT_PRIOR} → {best} очков (по {len(data)} сетам)", flush=True)
            TT_PRIOR = best
        self.prior_info = (TT_PRIOR, len(data), err)

    @staticmethod
    def ctx(t):
        """Контекст для обучения (только для себя, в сообщения не идёт), всё — со стороны 1-го игрока:
        c1 — разница очков в прошлом сете (−1…1), c2 — был ли он на «больше-меньше» (10:10+),
        c3 — счёт по сетам (s1 − s2) / 3, c4 — кто взял прошлый сет (+1 / −1),
        c5 — серия сетов подряд у одного игрока (+ у 1-го, − у 2-го) / 3."""
        done = t.get("done") or []
        a0, b0 = t.get("cur") or (0, 0)
        c6 = max(-1.0, min(1.0, (a0 - b0) / 11)) if t.get("started") else 0.0     # счёт идущего сета
        d1, d2 = t.get("cdef") or (0, 0)        # самое большое отставание каждого в идущем сете
        c7 = 1.0 if d1 >= 4 and a0 >= b0 else -1.0 if d2 >= 4 and b0 >= a0 else 0.0   # камбэк по ходу сета
        l8, l9, l10 = t.get("lad3") or (0.0, 0.0, 0.0)   # лесенки: лиги, игроков, очных (поправка за 1-го)
        c11 = (t.get("rt") or 0.0) if RT_ON else 0.0      # свой рейтинг игроков: шанс 1-го на сет (логит)
        if not done:
            return 0.0, 0.0, 0.0, 0.0, 0.0, c6, c7, l8, l9, l10, c11
        a, b = done[-1]
        w = [1 if x > y else -1 for x, y in done]
        run = 0
        for v in reversed(w):
            if v != w[-1]:
                break
            run += v
        return (max(-1.0, min(1.0, (a - b) / 11)), 1.0 if min(a, b) >= 10 else 0.0,
                max(-1.0, min(1.0, sum(w) / 3)), float(w[-1]), max(-1.0, min(1.0, run / 3)), c6, c7, l8, l9, l10, c11)

    @staticmethod
    def feats(pm, pk, c1=0.0, c2=0.0, c3=0.0, c4=0.0, c5=0.0, c6=0.0, c7=0.0, c8=0.0, c9=0.0, c10=0.0, c11=0.0):
        lk = logit(pk if pk is not None else pm)
        sc = lambda v: max(-1.0, min(1.0, (v or 0.0) * 5))        # поправки лесенок ±0.2 → ±1
        return [1.0, logit(pm), lk, c1 or 0.0, (c2 or 0.0) * lk, c3 or 0.0, c4 or 0.0, c5 or 0.0, c6 or 0.0, c7 or 0.0,
                sc(c8), sc(c9), sc(c10), max(-3.0, min(3.0, c11 or 0.0))]

    def log(self, t, stage, kind, pm, pk, pf):
        c = self.ctx(t) if kind in ("set", "next") else (0.0,) * 11
        self.db.execute("INSERT OR IGNORE INTO tt_pred(ts, id, stage, kind, risky, pm, pk, pf, y, c1, c2, c3, c4, c5, c6, c7, "
                        "c8, c9, c10, c11) VALUES(?,?,?,?,?,?,?,?,NULL,?,?,?,?,?,?,?,?,?,?,?)",
                        (time.time(), t["id"], stage, kind, int(bool(t.get("risky"))), pm, pk, pf, *c))

    def resolve(self, mid, kind, y, stage=None):
        q = "UPDATE tt_pred SET y=? WHERE id=? AND kind=? AND y IS NULL"
        args = [y, mid, kind]
        if stage is not None:
            q += " AND stage=?"
            args.append(stage)
        self.db.execute(q, args)

    def log_tover(self, t, pm, pk, line):
        """Тотал очков: записываем шанс «больше» по модели и рынку на линии Фонбета — после матча сверим."""
        self.db.execute("INSERT OR IGNORE INTO tt_pred(ts, id, stage, kind, risky, pm, pk, pf, y, c1, c2, line) "
                        "VALUES(?,?,0,'tover',?,?,?,?,NULL,0,0,?)",
                        (time.time(), t["id"], int(bool(t.get("risky"))), pm, pk, self.combine("tover", pm, pk), line))

    def resolve_tover(self, mid, total):
        self.db.execute("UPDATE tt_pred SET y = CASE WHEN ? > line THEN 1 ELSE 0 END "
                        "WHERE id=? AND kind='tover' AND y IS NULL", (total, mid))

    def fit(self):
        try:
            self.tune_prior()
        except Exception as e:
            LOG.append(f"⚠️ подбор веса: {e}")
        rt = self.rating if RT_ON else None
        if rt and time.time() - rt.tune_ts > RT_TUNE_EVERY:
            try:
                if rt.tune():
                    rt.backfill(redo=True)          # настройки рейтинга поменялись — пересчитываем признак в базе
            except Exception as e:
                LOG.append(f"⚠️ настройка рейтинга: {e} {err_where(e)}")
        for kind in ("set", "next", "match", "tover"):
            rows = self.db.execute("SELECT pm, pk, y, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11 FROM tt_pred "
                                   "WHERE kind=? AND y IS NOT NULL ORDER BY ts DESC LIMIT ?",
                                   (kind, 12000 if kind in ("set", "next") else 6000)).fetchall()[::-1]
            self.n[kind] = len(rows)
            if len(rows) < LEARN_MIN:
                self.w.pop(kind, None)
                continue
            prior = [0.0, BLEND, 1 - BLEND] + [0.0] * 11
            w = list(self.w.get(kind, prior))
            if len(w) != len(prior):
                w = list(prior)
            X = [self.feats(pm, pk, *c) for pm, pk, _, *c in rows]
            Y = [r[2] for r in rows]
            use = False
            if rt and kind in ("set", "next"):
                try:
                    use = self._rt_gate(kind, rows, X, Y, prior)
                except Exception as e:
                    LOG.append(f"⚠️ проверка рейтинга: {e} {err_where(e)}")
            self.rt_use[kind] = use
            if not use:
                X = [x[:-1] + [0.0] for x in X]     # рейтинг не помогает (или ещё мало данных) — без него
            self.w[kind] = self._gd(X, Y, w, prior, LEARN_L2, 200)
        # калибровка: когда говорили «60–70%», как часто сбывалось на деле
        self.cal = {}
        for kind in ("set", "next", "match", "tover"):
            tab = {}
            for pf, y in self.db.execute("SELECT pf, y FROM tt_pred WHERE kind=? AND y IS NOT NULL AND pf IS NOT NULL "
                                         "ORDER BY ts DESC LIMIT 6000", (kind,)):
                f = max(pf, 1 - pf)
                b = min(9, max(5, int(f * 10)))
                v = tab.setdefault(b, [0, 0])
                v[0] += 1
                v[1] += (pf >= 0.5) == (y == 1)
            self.cal[kind] = tab
        for r in (0, 1):
            rows = self.db.execute("SELECT y - pm FROM tt_pred WHERE kind='total' AND risky=? AND y IS NOT NULL "
                                   "ORDER BY ts DESC LIMIT 1500", (r,)).fetchall()
            n = len(rows)
            self.n[f"total{r}"] = n
            xs = sorted(x for x, in rows)
            self.bias[r] = xs[n // 2] * n / (n + 50) if n else 0.0      # медиана ошибки, осторожно
        self.vroi = {}
        try:
            for m, pnl, st in self.db.execute("SELECT market, pnl, stake FROM bets WHERE result IS NOT NULL "
                                              "AND market LIKE 'ТТ %' AND stake > 0"):
                g = "ТТ Сет" if m.startswith("ТТ Сет") else m
                v = self.vroi.setdefault(g, [0, 0.0, 0.0])
                v[0] += 1
                v[1] += pnl
                v[2] += st
        except sqlite3.Error:
            pass
        try:
            self.fit_stages()            # после общих весов и калибровки — на них опирается
        except Exception as e:
            LOG.append(f"⚠️ обучение 2-го/3-го сета: {e}")
        self.fit_ts = time.time()

    @staticmethod
    def _gd(X, Y, w, prior, l2, iters=None):
        """Обучение весов (логистическая регрессия), веса тянутся к prior. Раньше — градиентный спуск
        (секунды, сканер в это время стоял), теперь — метод Ньютона: тот же ответ в десятки раз быстрее."""
        return _fit_lr(X, Y, prior, l2, w0=w)

    def _rt_gate(self, kind, rows, X, Y, prior):
        """Свой рейтинг включаем, только если с ним прогноз точнее на свежих прогнозах, которых обучение не видело
        (учимся на старых 75%, проверяем на новых 25%). Так он не может сделать хуже."""
        from operator import mul
        cut = int(len(X) * 0.75)
        te = list(range(cut, len(X)))
        nz = sum(1 for x in X if x[-1])
        if nz < 300 or sum(1 for i in te if X[i][-1]) < 100:
            self.rt_info[kind] = (nz, None)
            return False
        X0 = [x[:-1] + [0.0] for x in X]
        w1 = _fit_lr(X[:cut], Y[:cut], prior, LEARN_L2)
        w0 = _fit_lr(X0[:cut], Y[:cut], prior, LEARN_L2)
        br = lambda w, XX: sum((sigm(sum(map(mul, w, XX[i]))) - Y[i]) ** 2 for i in te) / len(te)
        b1, b0 = br(w1, X), br(w0, X0)
        mk = [(rows[i][1] - Y[i]) ** 2 for i in te if rows[i][1] is not None]
        bm = sum(mk) / len(mk) if len(mk) == len(te) else None
        ro = [(sigm(X[i][-1]) - Y[i]) ** 2 for i in te if X[i][-1]]
        brt = sum(ro) / len(ro) if ro else None
        use = b1 < b0 - RT_GAIN
        self.rt_info[kind] = (nz, b0, b1, bm, use, w1[-1], brt)
        return use

    def fit_stages(self):
        """Своё обучение для каждого номера сета: веса стартуют с общих и тянутся к ним, но подстраиваются под
        именно этот сет. Включаются, только если на свежих прогнозах, которых обучение не видело, точнее общих.
        Если на этом сете Фонбет на деле точнее — берём его оценку."""
        info = {}
        self.mkt_stage = set()
        for kind in ("set", "next"):
            base = self.w.get(kind)
            for st in STAGE_LEARN:
                if kind == "next" and st < 2:
                    continue                    # «следующий» бывает только со 2-го сета
                key = f"{kind}@{st}"
                self.w.pop(key, None)
                q, args = ("stage=?", (st,)) if kind == "set" else ("stage BETWEEN ? AND ?", (st * 10, st * 10 + 9))
                rows = self.db.execute(f"SELECT pm, pk, y, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11 FROM tt_pred "
                                       f"WHERE kind=? AND {q} AND y IS NOT NULL ORDER BY ts DESC LIMIT 4000",
                                       (kind, *args)).fetchall()[::-1]
                self.n[key] = len(rows)
                if not base or len(rows) < STAGE_MIN:
                    info[key] = (len(rows), None)
                    continue
                X = [self.feats(pm, pk, *c) for pm, pk, _, *c in rows]
                if not self.rt_use.get(kind):
                    X = [x[:-1] + [0.0] for x in X]
                Y = [r[2] for r in rows]
                cut = int(len(rows) * 0.75)
                ws = self._gd(X[:cut], Y[:cut], base, base, STAGE_L2, 120)
                te = [i for i in range(cut, len(rows)) if rows[i][1] is not None]
                if len(te) < 100:
                    te = list(range(cut, len(rows)))       # сравниваем всех на одних и тех же прогнозах
                br = lambda w: sum((sigm(sum(a * b for a, b in zip(w, X[i]))) - Y[i]) ** 2 for i in te) / len(te)
                bp, bs = br(base), br(ws)
                mk = [(rows[i][1] - Y[i]) ** 2 for i in te if rows[i][1] is not None]
                bm = sum(mk) / len(mk) if len(mk) == len(te) else None
                use = bs < bp - 0.0002
                mkt = bm is not None and bm < min(bp, bs) - 0.001
                if mkt:
                    self.mkt_stage.add(key)                # здесь Фонбет точнее нас — берём его оценку
                elif use:
                    self.w[key] = self._gd(X, Y, base, base, STAGE_L2, 120)
                info[key] = (len(rows), bp, bs, bm, use, mkt)
        # калибровка каждого из этих сетов отдельно
        for st in STAGE_LEARN:
            tab = {}
            for pf, y in self.db.execute("SELECT pf, y FROM tt_pred WHERE kind='set' AND stage=? AND y IS NOT NULL "
                                         "AND pf IS NOT NULL ORDER BY ts DESC LIMIT 4000", (st,)):
                f = max(pf, 1 - pf)
                v = tab.setdefault(min(9, max(5, int(f * 10))), [0, 0])
                v[0] += 1
                v[1] += (pf >= 0.5) == (y == 1)
            self.cal[f"set@{st}"] = tab
        self.stage_info = info

    def stage_report(self):
        si = getattr(self, "stage_info", {}) or {}
        out = []
        for st in STAGE_LEARN:
            parts = []
            for kind, nm in (("next", f"по ходу {st - 1}-го"), ("set", "в начале сета")):
                if kind == "next" and st < 2:
                    continue
                v = si.get(f"{kind}@{st}")
                if not v:
                    continue
                if v[1] is None:
                    parts.append(f"{nm}: копит ({v[0]} из {STAGE_MIN})")
                else:
                    parts.append(f"{nm}: {v[0]} прогн., ошибка общая {v[1]:.3f} · своя {v[2]:.3f}"
                                 + (f" · рынок {v[3]:.3f}" if v[3] is not None else "")
                                 + (" → Фонбет точнее — беру его оценку" if len(v) > 5 and v[5]
                                    else " → свои веса ✅" if v[4] else " → общие (свои не точнее)"))
            if parts:
                out.append(f"{st}-й сет — " + "; ".join(parts))
        return ("🧠 Своё обучение по номеру сета:\n  " + "\n  ".join(out)) if out else ""

    def calib(self, kind, p, stage=None):
        """Поправка на самоуверенность: если «60–70%» на деле сбывались в 55%, то и сейчас считаем ближе к 55%."""
        if p is None or DEC_CLASSIC:
            return p
        cal = getattr(self, "cal", {}) or {}
        f = max(p, 1 - p)
        b = min(9, max(5, int(f * 10)))
        v = (cal.get(f"{kind}@{stage}") or {}).get(b) if stage in STAGE_LEARN else None
        if not v or v[0] < 40:
            v = (cal.get(kind) or {}).get(b)
        if not v or v[0] < 40:
            return p
        f2 = max(0.5, min(f, (v[1] + 30 * f) / (v[0] + 30)))      # только вниз: смелее, чем показала практика, не делаем
        return f2 if p >= 0.5 else 1 - f2

    def muted(self, g):
        v = self.vroi.get(g)
        if not (v and v[2]):
            return False
        roi = v[1] / v[2] * 100
        return (v[0] >= VALUE_MUTE_N and roi < VALUE_MUTE_ROI) or (v[0] >= 20 and roi < -15)

    def maybe_fit(self):
        if time.time() - self.fit_ts > LEARN_EVERY:
            self.fit_ts = time.time()           # если обучение упадёт — повтор через 30 мин, а не на каждом обновлении
            try:
                self.fit()
            except Exception as e:
                LOG.append(f"{datetime.now():%H:%M} ⚠️ обучение: {e!r} @ {err_where(e)}"[:160])

    def combine(self, kind, pm, pk, ctx=(0.0, 0.0), stage=None):
        if AUTO.get("market_only") and pk is not None and kind in ("set", "next"):
            return pk                       # страховка автопилота: свой расчёт сейчас хуже рынка
        if stage in STAGE_LEARN and pk is not None and f"{kind}@{stage}" in getattr(self, "mkt_stage", ()):
            return pk                       # для этого сета рынок на деле точнее — опираемся на него
        w = (self.w.get(f"{kind}@{stage}") if stage in STAGE_LEARN else None) or self.w.get(kind)
        if not w:
            return pm if pk is None else BLEND * pm + (1 - BLEND) * pk
        q = sigm(sum(a * b for a, b in zip(w, self.feats(pm, pk, *ctx))))
        if pk is not None:   # не выходим за пределы модели и рынка: «46% при модели 31% и рынке 38%» — ошибка
            lo, hi = min(pm, pk), max(pm, pk)
            if self.rt_use.get(kind) and len(ctx) >= 11 and ctx[10]:
                pr = sigm(max(-3.0, min(3.0, ctx[10])))     # рейтинг доказал пользу — его оценка тоже в пределах
                lo, hi = min(lo, pr), max(hi, pr)
            q = min(max(q, lo - 0.05), hi + 0.05)
        return q

    def tbias(self, risky):
        return self.bias.get(int(bool(risky)), 0.0)

    def stats(self):
        """Точность: как часто фаворит прогноза побеждал; ошибка (Brier) у модели, рынка и итоговая; тотал."""
        out = []
        for kind, title in (("set", "Следующий сет"), ("next", "Следующий сет по ходу идущего (для себя)"),
                            ("match", "Матч"), ("tover", "Тотал очков (больше/меньше линии)")):
            rows = self.db.execute("SELECT pm, pk, pf, y, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11 FROM tt_pred "
                                   "WHERE kind=? AND y IS NOT NULL ORDER BY ts DESC LIMIT 6000", (kind,)).fetchall()
            cx = [tuple(c or 0.0 for c in r[4:]) for r in rows]
            rows = [r[:4] for r in rows]
            if not rows:
                out.append(f"{title}: пока нет проверенных прогнозов")
                continue
            n = len(rows)
            hit = sum(1 for _, _, pf, y in rows if (pf >= 0.5) == (y == 1)) / n
            bf = sum((pf - y) ** 2 for _, _, pf, y in rows) / n
            wk = [(pm, pk, y, c) for (pm, pk, _, y), c in zip(rows, cx) if pk is not None]
            vs = ""
            if wk:
                bm = sum((pm - y) ** 2 for pm, _, y, _ in wk) / len(wk)
                bk = sum((pk - y) ** 2 for _, pk, y, _ in wk) / len(wk)
                bl = sum((self.combine(kind, pm, pk, c) - y) ** 2 for pm, pk, y, c in wk) / len(wk)
                best = "обучение лучше рынка ✅" if bl < bk - 0.001 else ("на уровне рынка" if bl <= bk + 0.001
                                                                         else "рынок пока точнее ❗")
                vs = f"\n  ошибка: модель {bm:.3f} · рынок {bk:.3f} · после обучения {bl:.3f} → {best}"
            cal = []
            for lo, hi in ((0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 1.01)):
                b = [(pf if pf >= 0.5 else 1 - pf, (y == 1) == (pf >= 0.5)) for _, _, pf, y in rows
                     if lo <= max(pf, 1 - pf) < hi]
                if len(b) >= 10:
                    cal.append(f"{lo * 100:.0f}–{min(hi, 1) * 100:.0f}%: сбылось {sum(x for _, x in b) / len(b) * 100:.0f}% "
                               f"из {len(b)}")
            w = self.w.get(kind)
            ladder = ""
            if w and kind == "next" and len(w) >= 10:
                ladder = ("\n  по ходу сета: ведущий в идущем сете — "
                          + ("чаще берёт и следующий" if w[8] > 0.05 else "чаще уступает следующий" if w[8] < -0.05 else "на следующий не влияет")
                          + f" ({w[8]:+.2f}); отыгравшийся в сете — "
                          + ("чаще берёт и следующий" if w[9] > 0.05 else "чаще уступает следующий" if w[9] < -0.05 else "на следующий не влияет")
                          + f" ({w[9]:+.2f})")
            if w and kind == "set":
                d1 = "тот, кто выиграл прошлый сет крупно, чаще берёт и следующий" if w[3] > 0.05 else \
                     "после крупной победы в сете следующий чаще берёт соперник (лесенка)" if w[3] < -0.05 else \
                     "разгромный прошлый сет на следующий не влияет"
                d2 = "после сета на «больше-меньше» фаворит следующего сета надёжнее" if w[4] > 0.05 else \
                     "после сета на «больше-меньше» следующий сет непредсказуемее" if w[4] < -0.05 else \
                     "«больше-меньше» в прошлом сете не влияет"
                ladder = f"\n  лесенка: {d1}; {d2} (веса {w[3]:+.2f} / {w[4]:+.2f})"
                if len(w) >= 8:
                    def eff(v, plus, minus):
                        return plus if v > 0.05 else minus if v < -0.05 else "не влияет"
                    ladder += ("\n  счёт по сетам: ведущий по сетам — " + eff(w[5], "чаще берёт и следующий", "чаще уступает следующий")
                               + f" ({w[5]:+.2f}); взявший прошлый сет — " + eff(w[6], "чаще берёт и следующий", "чаще уступает следующий")
                               + f" ({w[6]:+.2f}); серия сетов подряд — " + eff(w[7], "продолжается", "обрывается")
                               + f" ({w[7]:+.2f})")
            ws = (f"\n  веса: модель {w[1]:.2f} · рынок {w[2]:.2f}{ladder}" if w
                  else f"\n  обучение включится с {LEARN_MIN} прогнозов (сейчас {n})")
            out.append(f"{title}: проверено {n}, фаворит прогноза выиграл в {hit * 100:.0f}% (ошибка {bf:.3f})"
                       + vs + ws + ("\n  калибровка: " + "; ".join(cal) if cal else ""))
        rows = self.db.execute("SELECT pm, y, risky FROM tt_pred WHERE kind='total' AND y IS NOT NULL "
                               "ORDER BY ts DESC LIMIT 3000").fetchall()
        if rows:
            n = len(rows)
            mae = sum(abs(y - pm) for pm, y, _ in rows) / n
            mae2 = sum(abs(y - pm - self.tbias(r)) for pm, y, r in rows) / n
            out.append(f"Тотал очков: проверено {n}, ошибка в среднем {mae:.1f} очка → после обучения {mae2:.1f}; "
                       f"поправка {self.tbias(0):+.1f} (обычные лиги) / {self.tbias(1):+.1f} (Лига Про и т.п.)")
        else:
            out.append("Тотал очков: пока нет проверенных матчей")
        for g, (n, pnl, st) in sorted(self.vroi.items()):
            roi = pnl / st * 100 if st else 0
            out.append(f"VALUE {g}: ставок {n}, ROI {roi:+.1f}%"
                       + (" → 🔇 в Telegram не шлю, пока не выйдет в плюс" if self.muted(g) else ""))
        pi = self.prior_info
        if pi:
            if pi[2] is None:
                out.append(f"Вес оценки до матча: {pi[0]} очков (подбор начнётся после {TT_PRIOR_MIN} сетов, сейчас {pi[1]})")
            else:
                out.append(f"Вес оценки до матча: {pi[0]} очков, подобран по {pi[1]} сетам · ошибка: "
                           + ", ".join(f"{w}: {e:.4f}" for w, e in pi[2].items()))
        return "\n".join(out)


class TTScanner:
    def __init__(self, db, tg):
        self.db, self.tg = db, tg
        self.last, self.cool, self.runs, self.open = {}, {}, {}, {}
        self.p0 = {}         # id -> сила игрока по кэфам до матча (считаем один раз)
        self.cdef = {}       # (id, сет) -> самое большое отставание каждого игрока в этом сете
        self.late = set()    # (id, сет, фаза) — снимки «по ходу сета» уже записаны
        self.lows = {}       # (id, сет) -> минимальный шанс на сет у каждого игрока (для табло)
        self.cps = {}        # (id, сет) -> шанс в контрольной точке (для статистики камбэков)
        self.hist = SetHistory(db)
        self.fut_cache, self.tot_cache = {}, {}
        self.adj = {}        # (id, сет) -> (поправка, объяснения, p с поправкой)
        self.rating = TTRating(db)
        self.learn = TTLearn(db, self.rating)
        self.total_bet = set()
        self.fired, self.fire_pick, self.settot = {}, {}, {}   # 🔥: что отправлено и что сверить (переживает перезапуск)
        self.t_start = time.time()
        self.track = {}     # id -> что обещали в прогнозах (сеты, тотал, матч) — потом шлём, прошло или нет
        # чистка: раньше на тотал матча могло записаться несколько ставок (на каждую новую линию) — оставляем первую
        db.execute("""DELETE FROM bets WHERE market='ТТ Тотал' AND rowid NOT IN
                      (SELECT min(rowid) FROM bets WHERE market='ТТ Тотал' GROUP BY id)""")
        db.commit()

    def segments(self, line):
        roots = {i for i, s_ in line.sports.items() if "настольный теннис" in str(s_.get("name", "")).lower()}
        return {i: str(s_.get("name", "")) for i, s_ in line.sports.items() if s_.get("parentId") in roots}

    @staticmethod
    def short_head(t):
        if t.get("started"):
            st = f"сеты {t['s1']}:{t['s2']}, идёт {t['cur_no']}-й"
        else:
            st = "начало " + (datetime.fromtimestamp(t["start"]).strftime("%H:%M") if t.get("start") else "скоро")
        return f"🏓 {t['t1']} – {t['t2']} · {st}" + (" · ⚠️ договорные" if t["risky"] else "")

    def fire_set(self, t, cands):
        """🔥 Запасной вариант: если по ходу прошлого сета прогноз не ушёл (сет пролетел, связь мигнула) —
        в самом начале 2-го/3-го сета, пока счёт в нём не больше 3:3. Обычно 🔥 уходит раньше — из fire_next."""
        if FORECASTS == "off":
            return
        sent = self.__dict__.setdefault("fired", {})
        best = {}
        for c in cands:
            key = c[3]
            if key[0] != "set" or key[1] not in TT_FIRE_SETS or (t["id"], key[1]) in sent:
                continue
            if TT_STRICT and key[1] in AUTO.get("bad_sets", {}):
                continue        # этот номер сета по базе уверенно в минусе — 🔥 по нему не шлём, пока не выправится
            early = len(key) == 4 and key[1] == t["cur_no"] and sum(t["cur"]) <= 6
            if early:
                x = tt_strict(decide([c], t["risky"], self.db), league_key(t.get("league")), self.db)
                d = best.get(key[1])
                if x and x.get("odd") and x["odd"] < TT_FIRE_ODD:
                    continue        # кэф слишком маленький: даже 75% при 1.27 — это минус на дистанции
                if x and (x["p"] >= TT_FIRE_MIN or x["label"].startswith("🔄")) and (d is None or (x.get("odd") and not d.get("odd"))):
                    best[key[1]] = x
        for k, d in sorted(best.items()):
            self._fire(t, k, d, sent)

    def fire_next(self, t, k, q, so):
        """🔥 Кто выиграет следующий сет (2-й или 3-й) — по ходу предыдущего, когда в нём сыграно 10+ очков:
        прогноз уже учёл, как идёт этот сет, и своё обучение именно для 2-го/3-го сета."""
        if k not in TT_FIRE_SETS or FORECASTS == "off":
            return
        sent = self.__dict__.setdefault("fired", {})
        if (t["id"], k) in sent or (TT_STRICT and k in AUTO.get("bad_sets", {})):
            return
        f1 = q >= 0.5
        nm = t["t1"] if f1 else t["t2"]
        cand = (f"{k}-й сет — {nm}", max(q, 1 - q), 2, ("set", k, 1 if f1 else 2),
                (so[0] if f1 else so[1]) if so else None)
        x = tt_strict(decide([cand], t["risky"], self.db), league_key(t.get("league")), self.db)
        if not x or x["p"] < TT_FIRE_MIN or (x.get("odd") and x["odd"] < TT_FIRE_ODD):
            return
        self._fire(t, k, x, sent)

    def _fire(self, t, k, d, sent):
        sent[(t["id"], k)] = time.time()
        fp = self.__dict__.setdefault("fire_pick", {})
        fp[(t["id"], k)] = (d["key"][2], d["p"], d.get("odd"), d["lvl"], time.time())
        if len(fp) > 2000:
            for x in list(fp)[:500]:
                fp.pop(x, None)
        if len(sent) > 3000:
            for x in sorted(sent, key=sent.get)[:1000]:
                sent.pop(x, None)
        nm = t["t1"] if d["key"][2] == 1 else t["t2"]
        odd = f" @ {d['odd']}" if d.get("odd") else odd_hint(d["p"], d["key"])
        self.tg.send(f"🔥 {k}-й сет · ПОБЕДА: {nm}{odd} ({pct(d['p'])}) → {DEC_ICON[d['lvl']]}\n"
                     f"🏓 {t['t1']} – {t['t2']} · сеты {t['s1']}:{t['s2']}"
                     + (f" · {k}-й сет уже идёт, счёт {t['cur'][0]}:{t['cur'][1]}" if len(d["key"]) == 4
                        else f" · идёт {t['cur_no']}-й, {t['cur'][0]}:{t['cur'][1]}" if k == t["cur_no"] + 1 else "")
                     + f"\n{t['league']}"
                     + (" · ⚠️ договорные" if t["risky"] else "")
                     + (f"\n🧠 учтено своё обучение {k}-го сета" if self.learn.w.get(f"next@{k}") or self.learn.w.get(f"set@{k}")
                        else "")
                     + self.rt_line(t), route="tt")

    def rt_line(self, t):
        """Что говорит наш рейтинг игроков — только когда он доказал пользу и уверенно видит, кто сильнее."""
        if not (RT_ON and (self.learn.rt_use.get("next") or self.learn.rt_use.get("set"))):
            return ""
        if not (self.rating.known(t["t1"]) and self.rating.known(t["t2"])):
            return ""
        q = sigm(t.get("rt") or 0.0)
        if abs(q - 0.5) < 0.05:
            return ""
        return f"\n📈 по нашей базе сильнее: {t['t1'] if q > 0.5 else t['t2']} ({pct(max(q, 1 - q))} на сет)"

    def send(self, t, kind, text, key, top="", short=False, quiet=False):
        if time.time() - self.cool.get(key, 0) < COOLDOWN:
            return False
        self.cool[key] = time.time()
        head = f"{t['t1']} – {t['t2']}  сеты {t['s1']}:{t['s2']}, {t['cur_no']}-й сет {t['cur'][0]}:{t['cur'][1]}"
        if not t.get("started"):
            head = f"{t['t1']} – {t['t2']}  начало " + (datetime.fromtimestamp(t["start"]).strftime("%H:%M")
                                                       if t.get("start") else "скоро")
        risky = " ⚠️ лига с риском договорных" if t["risky"] else ""
        emit(f"{C['m']}{C['B']}[🏓 {kind}]{C['x']} {head}\n      {C['m']}{text}{C['x']}")
        pl = (tt_ahead_line(t) if TT_AHEAD_ONLY else tt_prob_line(t)) if t.get("started") else ""
        mute = False
        if kind == "VALUE":
            g = "ТТ Матч" if key[1] in ("ТТ Матч", "pre-value") else "ТТ Тотал" if key[1] == "total" else "ТТ Сет"
            mute = self.v_muted(g)
        if (TT_TG_KINDS is None or kind in TT_TG_KINDS) and not mute and not quiet:
            hot = kind in HOT or key[-1] == "hot"
            if kind == "ПРОГНОЗ" and (FORECASTS == "off" or (FORECASTS == "hot" and not hot)):
                pass
            else:
                note = "" if hot or kind in ("ПРОГНОЗ", "ОБУЧЕНИЕ") else "\nℹ️ Для сведения, не совет на ставку"
                if kind == "VALUE" and not top:
                    top = "🟡 ОСТОРОЖНО (лига с риском договорных)" if t["risky"] else "🟢 БРАТЬ"
                if short:
                    self.tg.send(text, route="tt")
                else:
                    self.tg.send((f"{top}\n" if top else "") + f"{'🔥 ВАЖНО · ' if hot else ''}🏓 {kind}\n{head}\n{t['league']}{risky}\n{text}"
                                 + (f"\n{pl}" if pl and kind not in ("ПРОГНОЗ", "ОБУЧЕНИЕ") else "") + note, route="tt")
        self.db.execute("INSERT INTO signals VALUES(?,?,?,?,?,?,?,?)",
                        (time.time(), t["id"], "ТТ " + kind, "", t["cur_no"], t["s1"], t["s2"], text))
        return True

    def process(self, line):
        segs = self.segments(line)
        if not segs:
            return
        kids = {}
        for k in line.events.values():
            if k.get("parentId"):
                kids.setdefault(k["parentId"], []).append(k)
        seen = set()
        now = time.time()
        for e in line.events.values():
            if e.get("parentId") or e.get("sportId") not in segs:
                continue
            live = str(e.get("place", "")).lower() == "live"
            if not live and not (e.get("startTime") and 0 < e["startTime"] - now < TT_PRE_WINDOW):
                continue
            misc = line.miscs.get(e["id"])
            if live and not misc:
                continue
            t = tt_parse(e, misc or {}, kids.get(e["id"], []), line)
            t["rt"] = self.rating.set_logit(t["t1"], t["t2"]) if RT_ON else 0.0
            t["start"] = e.get("startTime")
            if not live:
                t["started"] = False
            t["league"] = segs[e["sportId"]]
            t["risky"] = any(w in t["league"].lower() for w in TT_RISKY)
            seen.add(t["id"])
            prev = self.last.get(t["id"])
            if prev and prev.get("need") == 4:
                t["need"] = 4                       # раз узнали, что матч до 4 побед, — так и считаем до конца
            if any(w in t["league"].lower() for w in TT_BO7_LEAGUES):
                t["need"] = 4
            if prev and prev.get("p1_open"):
                t["p1_open"], t["p2_open"] = prev["p1_open"], prev["p2_open"]
            elif t["p1"] and t["p2"] and (not t["started"] or not (t["done"] or any(t["cur"]))):
                t["p1_open"], t["p2_open"] = t["p1"], t["p2"]      # кэфы до первого очка
            self.last[t["id"]] = t
            if prev:
                self.settle_sets(t, prev)
            if t["fin"]:
                continue
            if not t["started"]:
                self.pre(t)
                continue
            if prev and prev.get("fc"):
                t["fc"] = prev["fc"]
            dk = (t["id"], t["cur_no"])
            d = self.cdef.setdefault(dk, [0, 0])
            d[0], d[1] = max(d[0], t["cur"][1] - t["cur"][0]), max(d[1], t["cur"][0] - t["cur"][1])
            t["cdef"] = tuple(d)
            if len(self.cdef) > 3000:
                self.cdef.clear()
            t["pr"] = self.probs(t)
            try:
                self.late_next(t)
            except Exception as e:
                LOG.append(f"⚠️ по ходу сета: {e} {err_where(e)}")
            try:
                self.live_settot(t)
            except Exception as e:
                LOG.append(f"⚠️ тотал сета: {e} {err_where(e)}")
            if prev and sum(t["cur"]) <= 3 and (prev.get("cur_no") != t["cur_no"] or not prev.get("started")):
                self.set_forecast(t)
            self.signals(t, prev)
            self.swing(t)
            self.value(t)
        gone = [k for k in self.last if k not in seen]
        if gone:
            miss = self.__dict__.setdefault("miss", {})
            # сразу после запуска или «пропали почти все разом» — это сбой ленты, а не конец матчей: ждём до 2 мин
            glitch = now - self.t_start < 90 or (len(self.last) >= 4 and len(gone) > 0.5 * len(self.last))
            for mid in gone:
                first = miss.setdefault(mid, now)
                if glitch and now - first < 120:
                    continue
                miss.pop(mid, None)
                self.settle_match(self.last.pop(mid))
            for mid in [k for k in miss if k in seen]:
                miss.pop(mid, None)
        self.db.commit()
        self.learn.maybe_fit()
        if time.time() - self.learn.rep_ts > LEARN_REPORT:
            self.learn.rep_ts = time.time()
            if any(self.learn.n.values()):
                self.tg.send("📚 🏓 ОБУЧЕНИЕ (настольный теннис)\n" + self.learn.stats(), route="tt")

    def signals(self, t, prev):
        r = self.runs.setdefault(t["id"], [0, 0])
        if not prev or prev["cur_no"] != t["cur_no"]:
            r[:] = [0, 0]                       # новый сет — серия с нуля
        else:
            da, db_ = t["cur"][0] - prev["cur"][0], t["cur"][1] - prev["cur"][1]
            if da > 0 and db_ == 0:
                r[:] = [r[0] + da, 0]
            elif db_ > 0 and da == 0:
                r[:] = [0, r[1] + db_]
            elif da or db_:
                r[:] = [0, 0]
            for i, name in ((0, t["t1"]), (1, t["t2"])):
                if r[i] >= TT_RUN:
                    self.send(t, "СЕРИЯ", f"{name}: {r[i]} очков подряд", (t["id"], "run", i, t["cur_no"]))
        # КАМБЭК: проиграл прошлый сет, но ведёт в текущем на 4+ очка
        if t["done"]:
            la, lb = t["done"][-1]
            a, b = t["cur"]
            if la < lb and a - b >= 4:
                self.send(t, "КАМБЭК", f"{t['t1']} проиграл сет {la}:{lb}, а сейчас ведёт {a}:{b}",
                          (t["id"], "cb", t["cur_no"]))
            if lb < la and b - a >= 4:
                self.send(t, "КАМБЭК", f"{t['t2']} проиграл сет {lb}:{la}, а сейчас ведёт {b}:{a}",
                          (t["id"], "cb", t["cur_no"]))

    def lad3(self, t):
        """Поправки лесенок (за 1-го игрока) — признаки для самообучения: оно само решит, сколько им верить."""
        try:
            self.hist.parts = {}
            self.hist.adjust(t, t["risky"])
            self.hist.player_ladder(t)
            pp = self.hist.parts
            return pp.get("лига", 0.0), pp.get("игроки", 0.0), pp.get("очные", 0.0)
        except Exception:
            return 0.0, 0.0, 0.0

    def probs(self, t):
        t["lad3"] = self.lad3(t)
        """Шансы взять текущий сет и матч: модель по очкам + кэфы Фонбета (если есть) пополам."""
        if t["id"] not in self.p0 and t.get("p1_open"):
            self.p0[t["id"]] = self.market_p(t)
        p0 = self.p0.get(t["id"], 0.5)
        pa = sum(a for a, b in t["done"]) + t["cur"][0]
        pb = sum(b for a, b in t["done"]) + t["cur"][1]
        p = (TT_PRIOR * p0 + pa) / (TT_PRIOR + pa + pb)
        adj, why, pc = self.set_adjust(t, p)
        cur = tt_set_prob(*t["cur"], pc)
        so = t["sets_odds"].get(t["cur_no"])
        if so:
            cur = BLEND * cur + (1 - BLEND) * (1 / so[0]) / (1 / so[0] + 1 / so[1])
        raw = cur
        cur, cbwhy = self.cb_adjust(t, cur)
        fut, scores = self.future(t, p, cur)
        match_raw = sum(v for k, v in scores.items() if int(k.split(":")[0]) >= t.get("need", 3))
        mk = (1 / t["p1"]) / (1 / t["p1"] + 1 / t["p2"]) if t["p1"] and t["p2"] else None
        match = self.learn.combine("match", match_raw, mk)
        tot = self.totals(t, p)
        detail = self.next_detail(t, p, cur, pa, pb)
        return {"next_detail": detail, "set": cur, "set_raw": raw, "cbwhy": cbwhy, "match": match, "match_raw": match_raw, "point": p,
                "known": t["id"] in self.p0, "adj": adj, "why": why,
                "future": fut, "scores": scores, "total": tot}

    def next_detail(self, t, p, cur, pa, pb):
        """Разбор следующего сета: от чего зависит шанс — сила по очкам, кэфы, и как он меняется
        в зависимости от того, кто возьмёт идущий сет (лесенка/чередование из своей базы)."""
        k = t["cur_no"] + 1
        base = tt_set_prob(0, 0, p)
        out = []
        n = pa + pb
        if n:
            out.append(f"сила по очкам в матче: {t['t1']} {pa} – {pb} {t['t2']} → {pct(base)} на свежий сет")
        if t.get("p1_open") and t.get("p2_open"):
            m0 = (1 / t["p1_open"]) / (1 / t["p1_open"] + 1 / t["p2_open"])
            out.append(f"кэфы до матча: {t['t1']} {pct(m0)} на матч")
        cond = []
        for c, name in (("1", t["t1"]), ("2", t["t2"])):
            done = list(t["done"]) + [(11, 5) if c == "1" else (5, 11)]
            a, why = self.hist.adjust(dict(t, done=done), t["risky"])
            q = max(0.03, min(0.97, base + a))
            cond.append(f"если {t['cur_no']}-й возьмёт {name} → {t['t1']} {pct(q)}")
        out.append("; ".join(cond) + f" (идущий сет сейчас: {t['t1']} {pct(cur)})")
        so = t["sets_odds"].get(k)
        if so:
            mk = (1 / so[0]) / (1 / so[0] + 1 / so[1])
            out.append(f"кэф Фонбета на {k}-й сет: {t['t1']} {so[0]} · {t['t2']} {so[1]} → рынок {t['t1']} {pct(mk)}; "
                       f"итоговый шанс — смесь модели и рынка")
        return out

    def future(self, t, p, cur):
        """Следующие сеты (3-й, пока идёт 2-й, и т.д.): шанс, что сет будет, и кто его возьмёт.
        Учитывает ход сетов из своей базы (чередование, «2 через 2», камбэки) для каждого варианта развития."""
        seq0 = "".join("1" if a > b else "2" for a, b in t["done"])
        key = (t["id"], seq0, round(cur, 2), round(p, 3), self.hist.n // 20)
        hit = self.fut_cache.get(t["id"])
        if hit and hit[0] == key:
            return hit[1], hit[2]
        base = tt_set_prob(0, 0, p)
        played, win1, raw1, scores = {}, {}, {}, {}

        def rec(seq, prob):
            n1, n2 = seq.count("1"), seq.count("2")
            if n1 >= t.get("need", 3) or n2 >= t.get("need", 3):
                k = f"{n1}:{n2}"
                scores[k] = scores.get(k, 0) + prob
                return
            k = len(seq) + 1
            if k == t["cur_no"]:
                q = cur
            else:
                a, _ = self.hist.adjust(dict(t, done=[(11, 5) if c == "1" else (5, 11) for c in seq]), t["risky"])
                q = max(0.03, min(0.97, base + a))
                raw1[k] = raw1.get(k, 0) + prob * q      # только модель (для VALUE — там рынок смешивается сам)
                so = t["sets_odds"].get(k)
                if so and len(seq) == len(seq0) + 1:     # ближайший следующий сет — есть кэф Фонбета
                    q = BLEND * q + (1 - BLEND) * (1 / so[0]) / (1 / so[0] + 1 / so[1])
                played[k] = played.get(k, 0) + prob
                win1[k] = win1.get(k, 0) + prob * q
            rec(seq + "1", prob * q)
            rec(seq + "2", prob * (1 - q))

        rec(seq0, 1.0)
        fut = {k: (played[k], win1[k] / played[k], raw1[k] / played[k]) for k in sorted(played) if played[k] > 0.001}
        if len(self.fut_cache) > 2000:
            self.fut_cache.clear()
        self.fut_cache[t["id"]] = (key, fut, scores)
        return fut, scores

    def totals(self, t, p):
        """Тотал очков матча: ожидание, линия и шанс ТБ (свой расчёт + сравнение с линией Фонбета)."""
        sh = self.learn.tbias(t.get("risky")) * max(0.0, 1 - len(t["done"]) / (2 * t.get("need", 3) - 1))   # чем ближе конец — тем меньше
        key = (tuple(t["done"]), t["cur"], round(p, 3), t.get("tline"), round(sh, 1))
        hit = self.tot_cache.get(t["id"])
        if hit and hit[0] == key:
            return hit[1]
        dist = tt_total_dist(t, p)
        if abs(sh) >= 0.5:
            dist = {n + round(sh): v for n, v in dist.items()}
        z = sum(dist.values()) or 1
        mean = sum(n * v for n, v in dist.items()) / z
        acc, med = 0.0, round(mean)
        for n in sorted(dist):
            acc += dist[n] / z
            if acc >= 0.5:
                med = n
                break
        try:
            L = float(t["tline"]) if t.get("tline") else med - 0.5
        except ValueError:
            L = med - 0.5
        over = sum(v for n, v in dist.items() if n > L) / z
        mk = None
        if t.get("tline") and t.get("tover") and t.get("tunder"):
            mk = (1 / t["tover"]) / (1 / t["tover"] + 1 / t["tunder"])
        res = {"mean": mean, "line": L, "over": over, "mkt": mk}
        if len(self.tot_cache) > 2000:
            self.tot_cache.clear()
        self.tot_cache[t["id"]] = (key, res)
        return res

    def set_adjust(self, t, p):
        """Поправка на ход сетов — считаем один раз в начале сета и держим до его конца."""
        key = (t["id"], t["cur_no"])
        if key not in self.adj:
            if len(self.adj) > 3000:
                self.adj.clear()
            adj, why = self.hist.adjust(t, t["risky"])
            pc = p
            if adj:
                s0 = tt_set_prob(0, 0, p)
                pc = p_for_set(max(0.03, min(0.97, s0 + adj)))
            self.adj[key] = (adj, why, pc - p)
            if abs(adj) >= TT_HIST_SIGNAL and max(t["cur"]) <= 3:
                fav = t["t1"] if adj > 0 else t["t2"]
                self.send(t, "ХОД СЕТОВ", f"Статистика базы за {fav}: {'+' if adj > 0 else '−'}"
                          f"{abs(adj) * 100:.0f} п.п. к шансу взять {t['cur_no']}-й сет\n• " + "\n• ".join(why),
                          (t["id"], "hist", t["cur_no"]))
        adj, why, dp = self.adj[key]
        return adj, why, min(0.95, max(0.05, p + dp))

    def cb_adjust(self, t, cur):
        """Шанс отстающего в сете с поправкой на то, как часто ИМЕННО ЭТИ игроки отыгрываются (по базе)."""
        if 0.5 - 1e-9 <= cur <= 0.5 + 1e-9:
            return cur, []
        trail1 = cur < 0.5
        q = cur if trail1 else 1 - cur
        trailing, leader = (t["t1"], t["t2"]) if trail1 else (t["t2"], t["t1"])
        f, why = self.hist.cb_factor(t["risky"], trailing, leader)
        q2 = min(0.5, q * f) if f >= 1 else q * f
        return (q2 if trail1 else 1 - q2), why

    def swing(self, t):
        """ВОЗМОЖЕН ПЕРЕЛОМ — заранее: отстающий по статистике отыгрывается чаще, чем думает рынок.
        ПЕРЕЛОМ — по факту (только на табло): был аутсайдером сета, стал фаворитом."""
        pr = t.get("pr")
        if not pr:
            return
        key = (t["id"], t["cur_no"])
        raw = pr.get("set_raw", pr["set"])
        low = self.lows.setdefault(key, [raw, 1 - raw, sum(t["cur"])])
        if max(t["cur"]) <= TT_CB_MAX_PTS:
            for i, (q_raw, q_adj, name) in enumerate(((raw, pr["set"], t["t1"]), (1 - raw, 1 - pr["set"], t["t2"]))):
                if q_raw <= 0.40 and q_adj - q_raw >= TT_CB_EARLY and q_adj >= TT_CB_SEND_MIN:
                    so = t["sets_odds"].get(t["cur_no"])
                    odd = f"\nКэф на {name} в этом сете: {so[i]}" if so else ""
                    self.send(t, "ВОЗМОЖЕН ПЕРЕЛОМ", f"{name} отстаёт: шанс по модели и рынку {pct(q_raw)}, "
                              f"но по базе такие сеты отыгрываются чаще → {pct(q_adj)}{odd}\n• "
                              + "\n• ".join(pr.get("cbwhy") or []), (t["id"], "cb-early", t["cur_no"], i))
        for i, (now_p, name) in enumerate(((pr["set"], t["t1"]), (1 - pr["set"], t["t2"]))):
            if now_p >= TT_SWING_TO and min(low[i], pr["set"] if i == 0 else 1 - pr["set"]) <= TT_SWING_FROM \
                    and max(t["cur"]) <= 9:
                self.send(t, "ПЕРЕЛОМ", f"{name}: шанс взять сет был {pct(low[i])}, теперь {pct(now_p)}",
                          (t["id"], "swing", t["cur_no"], i))
        low[0], low[1] = min(low[0], raw), min(low[1], 1 - raw)
        # Минимум шанса за сет брать нельзя: он выбран «задним числом» и всегда занижает ожидание —
        # отстающие тогда «отыгрываются чаще модели» даже при точной модели. Берём одну заранее заданную точку.
        if max(t["cur"]) >= TT_CB_CHECK and key not in self.cps and low[2] <= 4:
            self.cps[key] = [raw, 1 - raw, low[2]]
        if len(self.cps) > 3000:
            for k in list(self.cps)[:1000]:
                self.cps.pop(k, None)
        if len(self.lows) > 3000:
            for k in list(self.lows)[:1000]:
                self.lows.pop(k, None)

    def market_p(self, t):
        """Сила игрока по кэфам до начала матча."""
        return market_point_p(t.get("p1_open"), t.get("p2_open"))

    def forecast(self, t):
        """Прогноз ДО начала: шанс на матч, на каждый сет, вероятный счёт (кэфы + рейтинг по своей базе)."""
        o1, o2 = t["p1"], t["p2"]
        if not (o1 and o2):
            return None
        key = (o1, o2, self.hist.n)
        if t.get("fc") and t["fc"]["key"] == key:
            return t["fc"]
        mk = (1 / o1) / (1 / o1 + 1 / o2)
        s_mkt = tt_set_prob(0, 0, market_point_p(o1, o2))
        s, why = s_mkt, []
        e, n = self.hist.elo_set(t["t1"], t["t2"])
        if e is not None:
            w = 0.5 * n / (n + TT_ELO_W)
            s = (1 - w) * s_mkt + w * e
            r1, r2 = self.hist.elo.get(t["t1"], 1500), self.hist.elo.get(t["t2"], 1500)
            why.append(f"рейтинг по базе: {t['t1']} {r1:.0f} · {t['t2']} {r2:.0f} → сет {pct(e)} "
                       f"(у рынка {pct(s_mkt)}, сетов в базе ≥ {n})")
        h = self.hist.h2h.get(tuple(sorted((t["t1"], t["t2"]))))
        if h and h[1]:
            why.append(f"личные встречи: {tuple(sorted((t['t1'], t['t2'])))[0]} выиграл {h[0]} из {h[1]}")
        for name in (t["t1"], t["t2"]):
            d = self.hist.pl.get(name)
            if d and d["L"][1] >= TT_HIST_MIN // 2:
                why.append(f"{name}: после проигранного сета берёт следующий в {pct(d['L'][0] / d['L'][1])} "
                           f"({d['L'][1]} случаев)")
        match = tt_match_prob(0, 0, s, s)
        dist = sorted(score_dist(s).items(), key=lambda kv: -kv[1])
        pt = p_for_set(s)
        tot = tt_total_dist({"done": [], "cur": (0, 0), "s1": 0, "s2": 0}, pt)
        z = sum(tot.values()) or 1
        mean = sum(n * v for n, v in tot.items()) / z
        try:
            L = float(t["tline"]) if t.get("tline") else round(mean) - 0.5
        except (ValueError, TypeError):
            L = round(mean) - 0.5
        over = sum(v for n, v in tot.items() if n > L) / z
        mean += self.learn.tbias(t.get("risky"))
        t["fc"] = {"key": key, "set": s, "smkt": s_mkt, "match": match, "mkt": mk, "elo": e is not None, "dist": dist, "why": why,
                   "tmean": mean, "tline": L, "tover": over}
        return t["fc"]

    def late_next(self, t):
        """По ходу идущего сета: как меняется счёт (кто ведёт, кто отыгрался) — для прогноза на следующий сет.
        Пишет снимки для обучения (для себя). Когда обучение наберётся и прогноз заметно сдвинулся —
        присылает одну короткую поправку перед перерывом."""
        a, b = t["cur"]
        phase = 2 if max(a, b) >= 9 else 1 if a + b >= 10 else 0
        nxt = t["cur_no"] + 1
        fut = dict((t.get("pr") or {}).get("future") or [])
        if not phase or nxt not in fut or (t["id"], t["cur_no"], phase) in self.late:
            return
        self.late.add((t["id"], t["cur_no"], phase))
        if len(self.late) > 20000:
            self.late.clear()
        _, wb, raw = fut[nxt]
        so = t["sets_odds"].get(nxt)
        mk = (1 / so[0]) / (1 / so[0] + 1 / so[1]) if so else None
        q = self.learn.combine("next", raw, mk, TTLearn.ctx(t), stage=nxt) if self.learn.w.get("next") else wb
        self.learn.log(t, nxt * 10 + phase, "next", raw, mk, q)
        try:
            self.fire_next(t, nxt, self.learn.calib("set", q, stage=nxt), so)
        except Exception as e:
            LOG.append(f"⚠️ 🔥 следующий сет: {e} {err_where(e)}")
        if phase != 2 or not self.learn.w.get("next"):
            return            # пока учимся — молча
        tr = self.track.get(t["id"])
        sent = (tr or {}).get("sets", {}).get(nxt)
        if sent is None:
            return
        q = self.learn.calib("set", q, stage=nxt)
        if abs(q - sent) < TT_LATE_SHIFT and (q >= 0.5) == (sent >= 0.5):
            return
        cand = (f"{nxt}-й сет — {t['t1'] if q >= 0.5 else t['t2']}", max(q, 1 - q), 2,
                ("set", nxt, 1 if q >= 0.5 else 2), (so[0] if q >= 0.5 else so[1]) if so else None)
        d = decide([cand], t["risky"], self.db)
        if not d:
            return
        d["lg"] = league_key(t.get("league"))
        odd = f" @ {d['odd']}" if d.get("odd") else (odd_hint(d["p"], d["key"]) if d["lvl"] != "ПРОПУСК" else "")
        text = (f"{self.short_head(t)}\n🔄 {nxt}-й сет (уточнено по ходу {t['cur_no']}-го, {a}:{b}): "
                f"{d['label'].split(' — ', 1)[-1]} {pct(d['p'])}{odd} → {DEC_ICON[d['lvl']]}")
        if d["lvl"] != "ПРОПУСК":
            tr["act"] = True
        if self.send(t, "ПРОГНОЗ", text, (t["id"], "late", nxt, "hot"), short=True, quiet=is_quiet(d)):
            tr["sets"][nxt] = q
            tr["dec"] = dec_merge(tr.get("dec", []), [d])

    def set_forecast(self, t):
        """В перерыве между сетами: кто возьмёт этот и следующие сеты, матч, тотал очков."""
        pr = t["pr"]
        so = t["sets_odds"].get(t["cur_no"])
        mk = (1 / so[0]) / (1 / so[0] + 1 / so[1]) if so else None
        pm = tt_set_prob(*t["cur"], self.set_adjust(t, pr["point"])[2])     # своя модель, без рынка
        pr["set"] = self.learn.combine("set", pm, mk, TTLearn.ctx(t), stage=t["cur_no"])
        mkm = (1 / t["p1"]) / (1 / t["p1"] + 1 / t["p2"]) if t["p1"] and t["p2"] else None
        self.learn.log(t, t["cur_no"], "set", pm, mk, pr["set"])
        self.learn.log(t, t["cur_no"], "match", pr["match_raw"], mkm, pr["match"])
        if pr.get("total"):
            self.learn.log(t, t["cur_no"], "total", pr["total"]["mean"], None, None)
        if TT_AHEAD_ONLY:
            fut = sorted((pr.get("future") or {}).items())
            if not fut and not pr.get("total"):
                return
            nxt = fut[0][1][1] if fut else 0.5
            hot = abs(nxt - 0.5) >= 0.15 or abs(pr.get("adj") or 0) >= TT_HIST_SIGNAL
            text = (f"Идёт {t['cur_no']}-й сет — прогноз наперёд:\n" + tt_ahead_line(t)
                    + "".join("\n• " + w for w in (pr.get("why") or [])))
            cands = []
            plmap = {}
            if pr.get("set") is not None and t.get("started"):
                k, w = t["cur_no"], pr["set"]                 # сет, который идёт сейчас: чья победа
                so = t["sets_odds"].get(k)
                f1 = w >= 0.5
                cands.append((f"{k}-й сет (идёт) — {t['t1'] if f1 else t['t2']}", max(w, 1 - w), 2,
                              ("set", k, 1 if f1 else 2, "live"), (so[0] if f1 else so[1]) if so else None))
            for k, (pl, w, _) in fut:
                if k <= t["cur_no"]:
                    continue
                plmap[k] = pl       # все сеты вперёд: у каждого свой выбор (на дальние кэфа ещё нет — «брать от»)
                so = t["sets_odds"].get(k)
                w0, w = w, self.learn.calib("set", w, stage=k)
                f1 = w >= 0.5
                fav = (f"{k}-й сет — {t['t1'] if f1 else t['t2']}", max(w, 1 - w), 2,
                       ("set", k, 1 if f1 else 2), (so[0] if f1 else so[1]) if so else None, w0 if f1 else 1 - w0)
                dog = (f"{k}-й сет — {t['t2'] if f1 else t['t1']}", min(w, 1 - w), 2,
                       ("set", k, 2 if f1 else 1), (so[1] if f1 else so[0]) if so else None, 1 - w0 if f1 else w0)
                cands.append(pick2(fav, dog))
            if pr.get("total"):
                T = pr["total"]
                try:
                    hasm = T["mkt"] is not None
                    cands.append(tot2("тотал очков", float(T["line"]), self.learn.calib("tover", T["over"]),
                                      t.get("tover") if hasm else None, t.get("tunder") if hasm else None))
                except (TypeError, ValueError):
                    pass
            pmc = self.learn.calib("match", pr["match"])
            if not TT_NEXT_ONLY:
                cands.append((f"матч — {t['t1'] if pr['match'] >= 0.5 else t['t2']}", max(pmc, 1 - pmc), 2,
                              ("match", 1 if pr["match"] >= 0.5 else 2), t["p1"] if pr["match"] >= 0.5 else t["p2"],
                              pr["match"]))
            self.fire_set(t, cands)              # 🔥 2-й и 3-й сет — отдельно и всегда, что бы ни было дальше
            cands = dec_once(self.track.get(t["id"]), cands)
            dec = decide(cands, t["risky"], self.db)
            short = False
            if TT_SHORT:
                # коротко: что выбрать — следующий сет и тотал, у каждого своё решение
                decs = [x for x in (decide([c], t["risky"], self.db) for c in cands) if x and x["p"] >= COIN]
                lg = league_key(t.get("league"))
                finals = []
                decs = [tt_flip(t, d, lg) for d in decs]
                for d in decs:
                    d["lg"] = lg
                    lad_gate(self.db, d, t["done"], lg)
                    tt_strict(d, lg, self.db)
                    fr = self.final_row(t, d) if TT_FINAL_LADDER else None
                    if fr:
                        finals.append(fr)
                all_decs = decs                          # для статистики и итогов — все, и тотал тоже
                if not TT_TOTAL_CHAT:
                    decs = [d for d in decs if d["key"][0] != "tot"]   # в чат тотал не шлём
                rows = []
                for d in decs:
                    odd = f" @ {d['odd']}" if d.get("odd") else ""
                    if not d.get("odd") and d["lvl"] != "ПРОПУСК":
                        odd = odd_hint(d["p"], d["key"])      # кэфа ещё нет — в каком диапазоне брать
                    isdog = d["label"].startswith("🐶")
                    if d["key"][0] == "set":
                        k, sd = d["key"][1], d["key"][2]
                        nm = t["t1"] if sd == 1 else t["t2"]
                        live = len(d["key"]) > 3 and d["key"][3] == "live"
                        rows.append(f"{'🐶 андердог · ' if isdog else ''}{'▶️ ' if live else ''}{k}-й сет: {nm} {pct(d['p'])}{odd} → {DEC_ICON[d['lvl']]}"
                                    + (f" · идёт сейчас {t['cur'][0]}:{t['cur'][1]}" if live else "")
                                    + (f" · если сет будет ({pct(plmap[k])})" if k > t["cur_no"] + 1 and k in plmap else "")
                                    + (f" · {d['lad']}" if d.get("lad") else ""))
                        if False:
                            so = t["sets_odds"].get(k)
                            fo = f" @ {so[1] if sd == 1 else so[0]}" if so else ""
                            rows.append(f"   👉 ставить на {nm}{odd} (андердог) · фаворит {t['t2'] if sd == 1 else t['t1']}{fo}"
                                        + (f" · у нас {pct(d['p'])}, у Фонбета {pct(1 / d['odd'])}" if d.get("odd") else ""))
                    else:
                        lab = d["label"].replace("🐶 ", "").replace("тотал очков ", "")
                        rows.append(f"{'↔️ против рынка · ' if isdog else ''}Тотал {lab}: {pct(d['p'])}{odd} → {DEC_ICON[d['lvl']]}")
                        if False:
                            sd = d["key"][2]
                            oo = t.get("tunder") if sd == "ТБ" else t.get("tover")
                            rows.append(f"   👉 ставить {lab}{odd} · Фонбет ждёт {'ТМ' if sd == 'ТБ' else 'ТБ'}"
                                        + (f" @ {oo}" if oo else "")
                                        + (f" · у нас {pct(d['p'])}, у Фонбета {pct(1 / d['odd'])}" if d.get("odd") else ""))
                if not rows:
                    return
                # варианты ставок: обе стороны каждого рынка — наш шанс против шанса Фонбета
                opts = []
                for k, (pl, w, _) in fut:
                    if k != t["cur_no"] + 1:
                        continue
                    so = t["sets_odds"].get(k)
                    for sd, nm, pp in ((1, t["t1"], w), (2, t["t2"], 1 - w)):
                        o = so[sd - 1] if so else None
                        opts.append((f"{k}-й сет — {nm}", pp, o, ("set", k, sd)))
                if pr.get("total") and TT_TOTAL_CHAT:
                    T = pr["total"]
                    try:
                        L = float(T["line"])
                        opts.append((f"ТБ {L:g}", T["over"], t.get("tover"), ("tot", L, "ТБ")))
                        opts.append((f"ТМ {L:g}", 1 - T["over"], t.get("tunder"), ("tot", L, "ТМ")))
                    except (TypeError, ValueError):
                        pass
                act0 = [d for d in decs if d["lvl"] != "ПРОПУСК"]
                pick_keys = {tuple(d["key"]) for d in act0}
                vl = []
                for lab, pp, o, key in opts:
                    mark = "👉" if tuple(key) in pick_keys else "▫️"
                    vl.append(f"{mark} {lab}" + (f" @ {o}" if o else "") + f" — у нас {pct(pp)}"
                              + (f", Фонбет {pct(1 / o)}" if o else ""))
                setd = sorted([d for d in decs if d["key"][0] == "set"], key=lambda d: d["key"][1])
                if setd:
                    rows.insert(0, "👉 По сетам: " + " · ".join(
                        f"{d['key'][1]}-й{' (идёт)' if len(d['key']) > 3 else ''} — {(t['t1'] if d['key'][2] == 1 else t['t2']).split()[0]} {pct(d['p'])} {DEC_ICON[d['lvl']][:1]}"
                        for d in setd))
                fl = self.final_ladder(t, pr) if TT_FINAL_LADDER else None
                if fl:
                    rows.insert(1 if setd else 0, fl)
                elif setd:
                    # вероятный ход матча: текущие сеты + выбор по каждому следующему, пока кто-то не наберёт нужное
                    path, a1, a2, need = [("П1" if x > y else "П2") for x, y in t["done"]], t["s1"], t["s2"], t.get("need", 3)
                    fut_path = []
                    for d in setd:
                        if a1 >= need or a2 >= need:
                            break
                        w1 = d["key"][2] == 1
                        a1, a2 = a1 + w1, a2 + (not w1)
                        fut_path.append("П1" if w1 else "П2")
                    if fut_path:
                        rows.insert(1, f"🪜 Вероятный ход: {' '.join(path)}{' · ' if path else ''}[{' '.join(fut_path)}] → {a1}:{a2}")
                near = [d for d in decs if d["key"][0] != "set" or d["key"][1] in (t["cur_no"], t["cur_no"] + 1)]
                best = act0[0] if act0 else (max(near or decs, key=lambda d: d["p"]) if decs else None)
                if best and not act0:
                    rows.insert(0, "👉 СТАВКА (⚫ риск): " + best["label"].replace("тотал очков ", "Тотал ")
                                + (f" @ {best['odd']}" if best.get("odd") else odd_hint(best["p"], best["key"]))
                                + f" ({pct(best['p'])}) — лучший вариант, но с повышенным риском")
                if act0:
                    b = act0[0]
                    rows.insert(0, "👉 СТАВКА: " + b["label"].replace("🐶 ", "").replace("тотал очков ", "Тотал ")
                                + (f" @ {b['odd']}" if b.get("odd") else odd_hint(b["p"], b["key"]))
                                + (" — андердог, против рынка" if b["label"].startswith("🐶") else "")
                                + f" ({DEC_ICON[b['lvl']]}) · ставка {max(1, round(BANK * 0.01))} (1% банка)")
                if vl:
                    rows += ["Варианты:"] + vl
                rows += finals
                lad = self.hist.ladder(t)
                if lad:
                    rows.append(lad)
                plad = self.hist.player_ladder(t)[1] if TT_PLAYER_LADDER else []
                if plad:
                    rows.append("🪜 По игрокам (В — взял сет, П — проиграл):\n   " + "\n   ".join(plad))
                text = (f"🏓 {t['t1']} – {t['t2']} · сеты {t['s1']}:{t['s2']}, идёт {t['cur_no']}-й"
                        + (" · ⚠️ договорные" if t["risky"] else "") + "\n" + "\n".join(rows))
                sline, sgo = streak_state(self.db, not TT_TOTAL_CHAT)
                if sline:
                    text += "\n" + sline + ("\n📈 СИГНАЛ: по базе после такой серии решения заходят чаще" if sgo else "")
                gl = guard_line(self.db) if TT_STRICT else ""
                if gl:
                    text += "\n" + gl
                short = True
                act = [d for d in decs if d["lvl"] != "ПРОПУСК"]
                if act:
                    dec, extra = act[0], act[1:]
                else:
                    extra = []
            if self.send(t, "ПРОГНОЗ", text, (t["id"], "setfc", t["cur_no"], "hot" if hot else ""), top=dec_head(dec),
                         short=short, quiet=is_quiet(dec)) \
                    and TT_TG_KINDS is not None and "ПРОГНОЗ" in TT_TG_KINDS and FORECASTS != "off":
                tr = self.track.setdefault(t["id"], {"sets": {}, "n": 0, "ok": 0})
                if not is_quiet(dec):
                    tr["act"] = True
                if short:
                    tr["dec"] = dec_merge(tr.get("dec", []), all_decs)    # одна ставка на рынок, последняя
                elif dec:
                    tr.setdefault("dec", []).append(dec)
                for k, (pl, w, _) in fut:
                    if k <= t["cur_no"]:
                        continue
                    if max(w, 1 - w) >= COIN:
                        tr["sets"][k] = w                  # последний прогноз на этот сет
                    else:
                        tr["sets"].pop(k, None)            # почти 50/50 — не прогноз, итог не шлём
                for d in decs:                             # ставка на сет (в т.ч. по ходу) — её и сверяем
                    kk = tuple(d["key"])
                    if kk[0] == "set":
                        tr["sets"][kk[1]] = d["p"] if kk[2] == 1 else 1 - d["p"]
                if pr.get("total") and max(pr["total"]["over"], 1 - pr["total"]["over"]) >= COIN:
                    tr["total"] = (pr["total"]["line"], pr["total"]["over"])
                if not TT_NEXT_ONLY:
                    tr["match"] = pr["match"]
            return
        hot = max(pr["set"], 1 - pr["set"]) >= 0.65 or (mk is not None and abs(pr["set"] - mk) >= 0.08) \
            or abs(pr.get("adj") or 0) >= TT_HIST_SIGNAL
        fav = t["t1"] if pr["set"] >= 0.5 else t["t2"]
        text = (f"Начинается {t['cur_no']}-й сет. Скорее возьмёт {fav} ({pct(max(pr['set'], 1 - pr['set']))})"
                + (f", рынок {pct(mk if pr['set'] >= 0.5 else 1 - mk)}" if mk is not None else "")
                + "\n" + tt_prob_line(t) + "".join("\n• " + w for w in (pr.get("why") or [])))
        self.send(t, "ПРОГНОЗ", text, (t["id"], "setfc", t["cur_no"], "hot" if hot else ""))

    def pre(self, t):
        fc = self.forecast(t)
        if not fc:
            return
        start = t.get("start") or 0
        left = start - time.time() if start else 0
        stage = pre_stage(left) if start else min(PRE_STAGES)
        if not stage or not pre_gate(self.__dict__.setdefault("pre_gate", {}), t["id"], stage, fc["match"]):
            return
        quiet = not TT_PRE_ALL and not (fc["elo"] and abs(fc["match"] - fc["mkt"]) >= TT_PRE_EDGE)
        if TT_PRE_OFF:
            if left <= TT_PRE_SEND:    # записываем прогнозы для самообучения, но ничего не шлём и не ставим
                self.learn.log(t, 1, "set", fc["set"], fc["smkt"], self.learn.combine("set", fc["set"], fc["smkt"]))
                self.learn.log(t, 0, "match", fc["match"], fc["mkt"], self.learn.combine("match", fc["match"], fc["mkt"]))
                self.learn.log(t, 0, "total", fc["tmean"], None, None)
            return
        if left > TT_PRE_SEND:      # ранние этапы — только прогноз (записываем и ставим ближе к началу)
            if quiet:
                return
            when = f" ~{max(0, round(left / 60))} мин"
            self.send(t, "ПРОГНОЗ", f"До начала{when}.\n" + tt_fc_line(t)
                      + "".join("\n• " + w for w in fc["why"]), (t["id"], "pre", stage, ""))
            return
        self.learn.log(t, 1, "set", fc["set"], fc["smkt"], self.learn.combine("set", fc["set"], fc["smkt"]))
        self.learn.log(t, 0, "match", fc["match"], fc["mkt"], self.learn.combine("match", fc["match"], fc["mkt"]))
        self.learn.log(t, 0, "total", fc["tmean"], None, None)
        edge = fc["match"] - fc["mkt"]
        if not fc["elo"] or abs(edge) < TT_PRE_EDGE:
            if quiet:
                return      # обычный прогноз «по кэфам» — не шлём, только записываем для обучения
            when = f" ~{max(0, round(left / 60))} мин" if start else ""
            self.send(t, "ПРОГНОЗ", f"До начала{when}.\n" + tt_fc_line(t)
                      + "".join("\n• " + w for w in fc["why"]), (t["id"], "pre", stage, ""))
            return
        fav, odd = (t["t1"], t["p1"]) if edge > 0 else (t["t2"], t["p2"])
        pm = fc["match"] if edge > 0 else 1 - fc["match"]
        p1w = self.learn.combine("match", fc["match"], fc["mkt"])
        p = p1w if edge > 0 else 1 - p1w
        ev = (p * odd - 1) * 100
        text = (f"До начала{f' ~{max(0, round(left / 60))} мин' if start else ''}. Мы за {fav}: "
                f"{pct(pm)} на матч, рынок даёт {pct(pm - abs(edge))}\n" + tt_fc_line(t)
                + "".join("\n• " + w for w in fc["why"]))
        if ev >= TT_EV_MIN and TT_ODDS[0] <= odd <= TT_ODDS[1]:
            stake = round(BANK * min(MAX_STAKE, max(0.0, (p * odd - 1) / (odd - 1) * KELLY_FRAC)))
            if t["risky"]:
                stake = round(stake / 2)
            sel = "П1" if edge > 0 else "П2"
            if self.db.execute("SELECT 1 FROM bets WHERE id=? AND market='ТТ Матч' LIMIT 1", (t["id"],)).fetchone():
                return
            cur = self.db.execute("INSERT OR IGNORE INTO bets VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (time.time(), t["id"], f"🏓 {t['t1']} - {t['t2']}", "ТТ Матч", sel, "",
                                   odd, round(p, 4), round(ev, 1), stake, 0, 0, 0, odd, None, None, None, None))
            if cur.rowcount:
                self.send(t, "VALUE", f"{fav} выиграет матч @ {odd} (ставка ДО начала)\n{text}\n"
                          f"EV +{ev:.0f}% · ставка {stake} · брать от {round((1 + TT_EV_MIN / 100) / p, 2)}",
                          (t["id"], "pre-value"))
                return
        self.send(t, "ПРОГНОЗ", text, (t["id"], "pre", stage, "hot"))

    def model(self, t):
        pa = sum(a for a, b in t["done"]) + t["cur"][0]
        pb = sum(b for a, b in t["done"]) + t["cur"][1]
        if pa + pb < TT_MIN_POINTS:
            return None
        if t["id"] not in self.p0:
            self.p0[t["id"]] = self.market_p(t)
        p0 = self.p0[t["id"]]          # стартовая сила игрока — по кэфам до начала матча
        p = (TT_PRIOR * p0 + pa) / (TT_PRIOR + pa + pb)
        cur = tt_set_prob(*t["cur"], self.set_adjust(t, p)[2])
        fresh = tt_set_prob(0, 0, p)
        nxt = ((t.get("pr") or {}).get("future") or {}).get(t["cur_no"] + 1)
        if nxt:
            fresh = nxt[2]        # следующий сет — модель с учётом хода сетов из базы (без кэфа)
        return {"p": p, "p0": p0, "cur": cur, "next": fresh, "match": tt_match_prob(t["s1"], t["s2"], cur, fresh, t.get("need", 3))}

    def value(self, t):
        mdl = self.model(t)
        if not mdl:
            return
        cands = []
        if t["p1"] and t["p2"] and not TT_AHEAD_ONLY:
            cands.append(("ТТ Матч", "", t["p1"], t["p2"], mdl["match"]))
        # идущий сет — без ставок (только прогноз перед сетом и ВОЗМОЖЕН ПЕРЕЛОМ)
        nxt = t["cur_no"] + 1
        if nxt in t["sets_odds"] and max(t["s1"], t["s2"]) < 2:
            cands.append((f"ТТ Сет{nxt}", str(nxt), *t["sets_odds"][nxt], mdl["next"]))
        if not t.get("p1_open"):
            return      # не видели кэфы до начала матча — не с чем сравнивать силу игроков
        T = (t.get("pr") or {}).get("total")
        if T and T["mkt"] is not None and t.get("tline") and str(T["line"]) == str(float(t["tline"])):
            self.total_value(t, T)
        for market, setno, o1, o2, pm in cands:
            mk1 = (1 / o1) / (1 / o1 + 1 / o2)
            if self.db.execute("SELECT 1 FROM bets WHERE id=? AND market=? LIMIT 1", (t["id"], market)).fetchone():
                continue          # по этому рынку уже есть ставка — не ставим ещё раз (и на соперника тоже)
            pl1 = (self.learn.combine("match", pm, mk1) if market == "ТТ Матч"
                   else self.learn.combine("set", pm, mk1, TTLearn.ctx(t)))
            pl1 = self.learn.calib("match" if market == "ТТ Матч" else "set", pl1)
            for sel, odd, pmod, pmkt, name in (("П1", o1, pm, mk1, t["t1"]), ("П2", o2, 1 - pm, 1 - mk1, t["t2"])):
                p = pl1 if sel == "П1" else 1 - pl1
                ev = (p * odd - 1) * 100
                if ev < TT_EV_MIN or not (TT_ODDS[0] <= odd <= TT_ODDS[1]):
                    continue
                stake = round(BANK * min(MAX_STAKE, max(0.0, (p * odd - 1) / (odd - 1) * KELLY_FRAC)))
                if t["risky"]:
                    stake = round(stake / 2)
                cur = self.db.execute("INSERT OR IGNORE INTO bets VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                      (time.time(), t["id"], f"🏓 {t['t1']} - {t['t2']}", market, sel, setno,
                                       odd, round(p, 4), round(ev, 1), stake, t["cur_no"], t["s1"], t["s2"],
                                       odd, None, None, None, None))
                if cur.rowcount:
                    what = "матч" if market == "ТТ Матч" else f"{setno}-й сет"
                    if TT_SHORT:
                        lv = "🟡 ОСТОРОЖНО" if t["risky"] else "🟢 БРАТЬ"
                        self.send(t, "VALUE", f"{self.short_head(t)}\n💰 {what[0].upper() + what[1:]}: {name} "
                                  f"{p * 100:.0f}% @ {odd} (EV +{ev:.0f}%) → {lv}",
                                  (t["id"], market, sel), short=True)
                        continue
                    self.send(t, "VALUE", f"{name} выиграет {what} @ {odd}\n"
                              f"вероятность {p * 100:.0f}% (модель {pmod * 100:.0f}%, рынок {pmkt * 100:.0f}%); "
                              f"очко: {mdl['p'] * 100:.0f}% (по рынку до матча {mdl['p0'] * 100:.0f}%)\n"
                              f"EV +{ev:.0f}% · ставка {stake} · брать от {round((1 + TT_EV_MIN / 100) / p, 2)}",
                              (t["id"], market, sel))

    def total_value(self, t, T):
        try:
            self.learn.log_tover(t, T["over"], T["mkt"], float(t["tline"]))
        except (TypeError, ValueError):
            pass
        # одна ставка на тотал за матч: линия двигается, но повторно (на другой линии или на ТМ после ТБ) не ставим
        if t["id"] in self.total_bet or self.db.execute(
                "SELECT 1 FROM bets WHERE id=? AND market='ТТ Тотал' LIMIT 1", (t["id"],)).fetchone():
            self.total_bet.add(t["id"])
            return
        learned = "tover" in self.learn.w
        po = self.learn.combine("tover", T["over"], T["mkt"]) if learned else 0.35 * T["over"] + 0.65 * T["mkt"]
        po = self.learn.calib("tover", po)
        need = TT_EV_MIN if learned else TT_EV_MIN + 4     # пока не обучился — осторожнее
        for sel, odd, pmod, pmkt in (("ТБ", t["tover"], T["over"], T["mkt"]),
                                     ("ТМ", t["tunder"], 1 - T["over"], 1 - T["mkt"])):
            p = po if sel == "ТБ" else 1 - po
            ev = (p * odd - 1) * 100
            if ev < need or not (TT_ODDS[0] <= odd <= TT_ODDS[1]):
                continue
            stake = round(BANK * min(MAX_STAKE, max(0.0, (p * odd - 1) / (odd - 1) * KELLY_FRAC)))
            if t["risky"]:
                stake = round(stake / 2)
            cur = self.db.execute("INSERT OR IGNORE INTO bets VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (time.time(), t["id"], f"🏓 {t['t1']} - {t['t2']}", "ТТ Тотал", sel, t["tline"],
                                   odd, round(p, 4), round(ev, 1), stake, t["cur_no"], t["s1"], t["s2"],
                                   odd, None, None, None, None))
            self.total_bet.add(t["id"])
            if cur.rowcount and TT_SHORT:
                lv = "🟡 ОСТОРОЖНО" if t["risky"] else "🟢 БРАТЬ"
                self.send(t, "VALUE", f"{self.short_head(t)}\n💰 Тотал {sel} {t['tline']}: {pct(p)} @ {odd} "
                          f"(EV +{ev:.0f}%) → {lv}", (t["id"], "total", sel), short=True, quiet=not TT_TOTAL_CHAT)
            elif cur.rowcount:
                self.send(t, "VALUE", f"{sel} {t['tline']} очков за матч @ {odd}\n"
                          f"вероятность {pct(p)} (модель {pct(pmod)}, рынок {pct(pmkt)}); ждём ~{T['mean']:.0f} очков\n"
                          f"EV +{ev:.0f}% · ставка {stake} · брать от {round((1 + TT_EV_MIN / 100) / p, 2)}",
                          (t["id"], "total", sel))

    def settle_total(self, t):
        if max(t["s1"], t["s2"]) < 3 or len(t["done"]) != t["s1"] + t["s2"]:
            return
        total = sum(a + b for a, b in t["done"])
        rows = self.db.execute("SELECT rowid, sel, line, odd, stake FROM bets WHERE id=? AND market='ТТ Тотал' "
                               "AND result IS NULL", (t["id"],)).fetchall()
        for rowid, sel, ln, odd, stake in rows:
            win = (total > float(ln)) == (sel == "ТБ")
            pnl = stake * (odd - 1) if win else -stake
            self.db.execute("UPDATE bets SET fs1=?, fs2=?, result=?, pnl=? WHERE rowid=?",
                            (t["s1"], t["s2"], "WIN" if win else "LOSE", round(pnl, 2), rowid))
            if TT_TOTAL_CHAT and not self.v_muted("ТТ Тотал"):
                self.tg.send(f"{'✅' if win else '❌'} 🏓 {t['t1']} – {t['t2']} ({sel} {ln}, было {total}): {pnl:+.0f}",
                             route="tt")

    def v_muted(self, g):
        """VALUE молчит, если в минусе его группа ставок или весь тип рынка (тотал / сет / матч)."""
        return self.learn.muted(g) or (not DEC_CLASSIC and bool(mkt_muted(self.db, {"ТТ Тотал": "тотал", "ТТ Матч": "матч"}.get(g, "сет"))))

    def _settle(self, t, market, winner1):
        rows = self.db.execute("SELECT rowid, sel, odd, stake FROM bets WHERE id=? AND market=? AND result IS NULL",
                               (t["id"], market)).fetchall()
        for rowid, sel, odd, stake in rows:
            win = (sel == "П1") == winner1
            pnl = stake * (odd - 1) if win else -stake
            self.db.execute("UPDATE bets SET fs1=?, fs2=?, result=?, pnl=? WHERE rowid=?",
                            (t["s1"], t["s2"], "WIN" if win else "LOSE", round(pnl, 2), rowid))
            if not self.v_muted("ТТ Сет" if market.startswith("ТТ Сет") else market):
                was = "🟡 ОСТОРОЖНО" if t.get("risky") else "🟢 БРАТЬ"
                self.tg.send(f"{'✅' if win else '❌'} 🏓 {t['t1']} – {t['t2']} ({market}): {pnl:+.0f}\n"
                             f"Решение было: {was} → {'✅ зашло' if win else '❌ не зашло'}", route="tt")

    def learn_resolve(self, t):
        if t["s1"] != t["s2"] and max(t["s1"], t["s2"]) >= t.get("need", 3):
            self.learn.resolve(t["id"], "match", 1 if t["s1"] > t["s2"] else 0)
            if len(t["done"]) == t["s1"] + t["s2"]:
                self.learn.resolve(t["id"], "total", sum(a + b for a, b in t["done"]))
                self.learn.resolve_tover(t["id"], sum(a + b for a, b in t["done"]))

    def settle_sets(self, t, prev):
        for i, (a, b) in enumerate(t["done"], start=1):
            if i > len(prev["done"]):
                self.learn.resolve(t["id"], "set", 1 if a > b else 0, stage=i)
                self.db.execute("UPDATE tt_pred SET y=? WHERE id=? AND kind='next' AND y IS NULL AND stage BETWEEN ? AND ?",
                                (1 if a > b else 0, t["id"], i * 10, i * 10 + 9))
            if i > len(prev["done"]) and (t["id"], i) in self.cps:
                self.hist.add_set(t, i, self.cps.pop((t["id"], i)), a > b)
            self.lows.pop((t["id"], i), None)
            if i > len(prev["done"]):
                self._settle(t, f"ТТ Сет{i}", a > b)
                self.track_set(t, i, a, b)
        if t["fin"] and not prev["fin"]:
            self.track_final(t)
            self.learn_resolve(t)
            self._settle(t, "ТТ Матч", t["s1"] > t["s2"])
            self.settle_total(t)
            if self.hist.add(t, t.get("risky", False), t.get("league", "")):
                self.rating.add(t["t1"], t["t2"], " ".join(f"{a}-{b}" for a, b in t["done"]))
            self.learn.log_p0(t, self.p0.get(t["id"]))

    def final_ladder(self, t, pr):
        """Итоговая лесенка до конца матча: каждый следующий сет — модель + лесенка турнира + лесенка
        каждого игрока + их очные, считая по ходу (после предполагаемого исхода предыдущего сета)."""
        p, need = pr.get("point"), t.get("need", 3)
        if p is None:
            return None
        base = tt_set_prob(0, 0, p)
        seq = "".join("1" if a > b else "2" for a, b in t["done"])
        sur = lambda n: str(n).split()[0]
        steps, k = [], len(seq) + 1
        names = {"лига": "турнир", "игроки": "игроки", "очные": "очные"}
        while seq.count("1") < need and seq.count("2") < need and k <= 2 * need - 1:
            if k == t["cur_no"] and t.get("started") and pr.get("set") is not None:
                q, parts, live = pr["set"], {}, True           # идущий сет — по счёту в нём
            else:
                a, _ = self.hist.adjust(dict(t, done=[(11, 5) if c == "1" else (5, 11) for c in seq]), t["risky"])
                q, parts, live = max(0.03, min(0.97, base + a)), dict(self.hist.parts), False
                so = t["sets_odds"].get(k)
                if so and so[0] and so[1] and k == len(t["done"]) + 1:
                    q = BLEND * q + (1 - BLEND) * (1 / so[0]) / (1 / so[0] + 1 / so[1])
            w = "1" if q >= 0.5 else "2"
            sg = 1 if w == "1" else -1
            comp = ", ".join(f"{names[x]} {sg * v * 100:+.0f}" for x, v in parts.items() if abs(v) >= 0.005)
            steps.append(f"{'▶️' if live else ''}{k}-й {sur(t['t1'] if w == '1' else t['t2'])} {pct(max(q, 1 - q))}"
                         + (f" ({comp})" if comp else ""))
            seq += w
            k += 1
        if not steps:
            return None
        done = " ".join("П1" if c == "1" else "П2" for c in seq[:len(t["done"])])
        return (f"🪜 Итоговая лесенка (турнир + игроки + очные): {done + ' · ' if done else ''}"
                + " → ".join(steps) + f" → {seq.count('1')}:{seq.count('2')}")

    def final_row(self, t, d):
        """Итоговая оценка ставки на сет: рынок + лесенки лиги, игроков и очных — и как такие заходили."""
        key = tuple(d["key"])
        if key[0] != "set" or key[1] - 1 != len(t["done"]):
            return None                       # раскладка — только когда все прошлые сеты сыграны
        self.hist.adjust(t, t["risky"])
        sg = 1 if key[2] == 1 else -1
        comp = {k: sg * v for k, v in self.hist.parts.items() if abs(v) >= 0.005}
        d["agree"] = sum(1 for v in comp.values() if v >= 0.01) - sum(1 for v in comp.values() if v <= -0.01)
        nm = t["t1"] if key[2] == 1 else t["t2"]
        bits = []
        so = t["sets_odds"].get(key[1])
        if so and so[0] and so[1]:
            pm = (1 / so[key[2] - 1]) / (1 / so[0] + 1 / so[1])
            bits.append(f"рынок {pct(pm)}")
        bits += [f"{k} {v * 100:+.0f}" for k, v in comp.items()]
        if d.get("odd"):
            bits.append(f"EV {d['p'] * d['odd'] - 1:+.0%}")
        st = agree_stats(self.db, d["agree"])
        hist = (f" · когда лесенки {agree_bucket(d['agree'])}: зашло {st[1]:.0%}, ROI {st[2]:+.0%} ({st[0]})"
                + (" — мало" if st[0] < LAD_MIN else "")) if st else ""
        return f"🧮 Итог {key[1]}-й сет — {nm} {pct(d['p'])}: " + " · ".join(bits) + hist

    def live_settot(self, t):
        """🔥 Тотал очков в каждом сете. Две точки на сет: в начале (до 4 очков) и по ходу (8–14 очков, никто
        ещё не набрал 10). Обе пишутся в базу для обучения; в чат — одна, первая уверенная (от 60%, кэф от 1.45).
        Линия и кэф — Фонбета, если он даёт тотал сета; иначе обычная 18.5."""
        if not TT_SETTOT or not t.get("started") or t.get("fin"):
            return
        a, b = t["cur"]
        if max(a, b) >= 10:
            return
        phase = 0 if a + b <= 4 else 1 if 8 <= a + b <= 14 else None
        if phase is None:
            return
        book = self.__dict__.setdefault("settot", {})
        key = (t["id"], t["cur_no"])
        rec = book.setdefault(key, {"ph": {}, "sent": None, "ts": time.time()})
        if phase in rec["ph"]:
            return
        if len(book) > 3000:
            for x in list(book)[:1000]:
                book.pop(x, None)
        pr = t.get("pr") or {}
        if pr.get("point") is None:
            return
        p_mod = self.set_adjust(t, pr["point"])[2]
        st = AUTO.get("settot") or {}
        so = t["sets_odds"].get(t["cur_no"])
        dm = tt_point_p((1 / so[0]) / (1 / so[0] + 1 / so[1]), a, b) - 0.5 if so else None
        if st.get("ok"):
            done = t.get("done") or []
            pt = sum(done[-1]) if done else None
            cat = 0 if pt is None else 1 if pt >= 20 else 2 if pt <= 15 else 0
            d = _settot_d(dm, p_mod - 0.5, cat, st, league_family(league_key(t.get("league"))) or league_key(t.get("league")))
        elif dm is not None and st.get("dflt", "mkt") == "mkt":
            d = dm                      # пока без обучения — перевес как в кэфе Фонбета (он точнее нашей модели)
        else:
            d = p_mod - 0.5
        tot = t.get("set_tot")
        line, oo, ou = tot if tot else (TT_SETTOT_LINE, None, None)
        po = tt_set_total_over(a, b, 0.5 + d, line)
        if st.get("cal"):
            ca, cb = st["cal"]
            po = sigm(ca + cb * logit(po))
        side, ps, odd = ("ТБ", po, oo) if po >= 0.5 else ("ТМ", 1 - po, ou)
        rec["ph"][phase] = (side, line, ps, odd, a, b, po)
        if rec["sent"] is not None or ps < TT_SETTOT_MIN or (odd and odd < TT_FIRE_ODD):
            return
        rec["sent"] = phase
        oddtxt = f" @ {odd}" if odd else f" · брать от {max(TT_FIRE_ODD, round(1 / ps + 0.05, 2)):.2f}"
        tag = f"🧠 обучен на {st['n']} сетах" if st.get("ok") else "🧪 проба"
        self.tg.send(f"🔥 {t['cur_no']}-й сет · ТОТАЛ ОЧКОВ {side} {line:g}{oddtxt} ({pct(ps)}) · {tag}\n"
                     f"🏓 {t['t1']} – {t['t2']} · сеты {t['s1']}:{t['s2']}, в сете {a}:{b}\n{t['league']}"
                     + (" · ⚠️ договорные" if t["risky"] else ""), route="tt")

    def settot_result(self, t, i, a, b):
        rec = self.__dict__.get("settot", {}).pop((t["id"], i), None)
        if not rec or not rec["ph"]:
            return
        tot = a + b
        try:
            self.db.execute("CREATE TABLE IF NOT EXISTS settot_log(ts REAL, id INT, setno INT, side TEXT, line REAL, "
                            "p REAL, odd REAL, sent INT, ok INT)")
            for col in ("phase INT", "a INT", "b INT", "pover REAL", "yo INT"):
                try:
                    self.db.execute(f"ALTER TABLE settot_log ADD COLUMN {col}")
                except sqlite3.Error:
                    pass
            for ph, (side, line, ps, odd, a0, b0, po) in rec["ph"].items():
                ok = tot > line if side == "ТБ" else tot < line
                self.db.execute("INSERT INTO settot_log(ts, id, setno, side, line, p, odd, sent, ok, phase, a, b, pover, yo) "
                                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (time.time(), t["id"], i, side, line, ps, odd, int(rec["sent"] == ph), int(ok),
                                 ph, a0, b0, po, int(tot > line)))
            rows = self.db.execute("SELECT odd, ok FROM settot_log WHERE sent = 1 AND ts >= ?",
                                   (time.time() - 7 * 86400,)).fetchall()
            allr = self.db.execute("SELECT ok FROM settot_log WHERE ts >= ?", (time.time() - 7 * 86400,)).fetchall()
        except sqlite3.Error:
            rows, allr = [], []
        if rec["sent"] is None:
            return
        side, line, ps, odd = rec["ph"][rec["sent"]][:4]
        ok = tot > line if side == "ТБ" else tot < line
        wo = [(o, y) for o, y in rows if o]
        roi = sum((o - 1) if y else -1 for o, y in wo) / len(wo) if wo else None
        n_ok = sum(y for _, y in rows)
        self.tg.send(f"{'✅' if ok else '❌'} 🔥 {i}-й сет · ТОТАЛ {side} {line:g} · {'ЗАШЛО' if ok else 'НЕ ЗАШЛО'}: "
                     f"сет {a}:{b} = {tot} очк.\n🏓 {t['t1']} – {t['t2']}\n"
                     + (f"Тотал сета за 7 дней: {n_ok} из {len(rows)} ({n_ok / len(rows):.0%})" if rows else "")
                     + (f" · ROI {roi:+.0%}" if roi is not None else "")
                     + (f" · все прогнозы (и молчаливые): {sum(x[0] for x in allr)} из {len(allr)}" if allr else ""),
                     route="tt")

    def fire_result(self, t, i, a, b, w1=None):
        """✅/❌ по 🔥-прогнозу на этот сет — сразу после сета, плюс общий счёт 🔥.
        a, b — очки сета; если матч пропал из ленты раньше очков — w1: взял ли сет 1-й (по счёту по сетам)."""
        fp = self.__dict__.get("fire_pick", {}).pop((t["id"], i), None)
        if not fp:
            return
        side, p, odd, lvl = fp[:4]
        ok = ((a > b) if w1 is None else w1) == (side == 1)
        nm = t["t1"] if side == 1 else t["t2"]
        try:
            self.db.execute("CREATE TABLE IF NOT EXISTS fire_log(ts REAL, id INT, setno INT, lg TEXT, p REAL, odd REAL, lvl TEXT, ok INT)")
            self.db.execute("INSERT INTO fire_log VALUES(?,?,?,?,?,?,?,?)",
                            (time.time(), t["id"], i, t.get("league"), p, odd, lvl, int(ok)))
            rows = self.db.execute("SELECT setno, odd, ok FROM fire_log WHERE ts >= ?", (time.time() - 7 * 86400,)).fetchall()
        except sqlite3.Error:
            rows = []
        tot = ""
        for k in (2, 3):
            xs = [(o, y) for n, o, y in rows if n == k]
            if xs:
                wo = [(o, y) for o, y in xs if o]
                r = sum((o - 1) if y else -1 for o, y in wo) / len(wo) if wo else None
                tot += (f"\n{k}-й сет за 7 дней: {sum(y for _, y in xs)} из {len(xs)} ({sum(y for _, y in xs) / len(xs):.0%})"
                        + (f" · ROI {r:+.0%}" if r is not None else ""))
        self.tg.send(f"{'✅' if ok else '❌'} 🔥 {i}-й сет · {'ЗАШЛО' if ok else 'НЕ ЗАШЛО'}: {nm}"
                     + (f" @ {odd}" if odd else "") + f" ({pct(p)}) · "
                     + (f"сет {a}:{b}" if w1 is None else f"сет взял {t['t1'] if w1 else t['t2']}") + "\n"
                     f"🏓 {t['t1']} – {t['t2']}" + tot, route="tt")

    def track_set(self, t, i, a, b):
        """Итог прогноза на сет: прошло или нет — сразу, как сет закончился."""
        self.fire_result(t, i, a, b)
        self.settot_result(t, i, a, b)
        tr = self.track.get(t["id"])
        if not tr:
            return
        dl = act_dl(dec_report(self.db, tr, {"set": {j: (1 if x > y else 2) for j, (x, y) in enumerate(t["done"], start=1)}}))
        if i not in tr["sets"]:
            if dl:
                self.tg.send(f"🏓 ИТОГ · {i}-й сет {a}:{b}\n{t['t1']} – {t['t2']}\n" + "\n".join(dl), route="tt")
            return
        w = tr["sets"].pop(i)
        fav, pf = (t["t1"], w) if w >= 0.5 else (t["t2"], 1 - w)
        winner = t["t1"] if a > b else t["t2"]
        ok = winner == fav
        tr["n"] += 1
        tr["ok"] += ok
        tr.setdefault("log", []).append(f"{'✅' if ok else '❌'} {i}-й сет {a}:{b} — {winner} (прогноз {fav} {pct(pf)})")
        if QUIET_SKIP and not dl:
            return              # по этому сету было только ⚪ — итог посчитан молча
        self.tg.send(f"{'✅' if ok else '❌'} 🏓 ИТОГ ПРОГНОЗА · {i}-й сет\n{t['t1']} – {t['t2']}\n"
                     f"Сет {a}:{b} — взял {winner}. Наш выбор: {fav} {pct(pf)}" + "".join("\n" + x for x in dl), route="tt")

    def track_final(self, t):
        """В конце матча: тотал очков, матч и сколько сетов угадано."""
        tr = self.track.pop(t["id"], None)
        if not tr or t["s1"] == t["s2"] or max(t["s1"], t["s2"]) < 3:      # 3 — минимум и для матчей до 4 побед
            return
        pts = sum(a + b for a, b in t["done"])
        lines = [f"🏁 🏓 ИТОГ МАТЧА · {t['t1']} – {t['t2']}",
                 f"Счёт по сетам {t['s1']}:{t['s2']}, очков всего {pts}"]
        lines += sets_summary(tr, "сет", t["t1"], t["t2"], f"{t['s1']}:{t['s2']}")
        if tr.get("total") and TT_TOTAL_CHAT:
            L, over = tr["total"]
            try:
                L = float(L)
                side, pp = ("ТБ", over) if over >= 0.5 else ("ТМ", 1 - over)
                hit = pts > L if side == "ТБ" else pts < L
                lines.append(f"{'✅' if hit else '❌'} Тотал: прогноз {side} {L:g} ({pct(pp)}) — сыграно {pts}")
            except (TypeError, ValueError):
                pass
        if tr.get("match") is not None:
            m = tr["match"]
            fav, pf = (t["t1"], m) if m >= 0.5 else (t["t2"], 1 - m)
            winner = t["t1"] if t["s1"] > t["s2"] else t["t2"]
            lines.append(f"{'✅' if winner == fav else '❌'} Матч: прогноз {fav} {pct(pf)} — выиграл {winner}")
        facts = {"final": True, "set": {**{j: (1 if x > y else 2) for j, (x, y) in enumerate(t["done"], start=1)},
                                        **(t.get("set_w") or {})},
                 "match": 1 if t["s1"] > t["s2"] else 2, "tot": pts if len(t["done"]) == t["s1"] + t["s2"] else None}
        dl = [x for x in act_dl(dec_report(self.db, tr, facts)) if "не сыграло" not in x
              and (TT_TOTAL_CHAT or "тотал" not in x.lower())]       # тотал считаем молча
        if QUIET_SKIP and not dl:
            return              # на тотал/матч ставки не было (итоги сетов уже пришли) — молча
        lines = lines[:2] + [x for x in lines[2:] if x.startswith(("Сеты: угадано", "✅ Тотал", "❌ Тотал"))]
        if dl:
            lines += ["Ставки по этому матчу:"] + dl
        self.tg.send("\n".join(lines), route="tt")

    def settle_lost(self, t):
        """Матч пропал из ленты. Если по счёту по сетам ясно, кто взял последний сет (очки ещё не успели прийти), —
        засчитываем его для 🔥, решений и обучения. Что выяснить нельзя — честно пишем «итог неизвестен»."""
        miss = t["s1"] + t["s2"] - len(t["done"])
        if miss == 1 and t["s1"] != t["s2"] and max(t["s1"], t["s2"]) >= t.get("need", 3):
            i = len(t["done"]) + 1
            w1 = sum(1 for a, b in t["done"] if a > b) < t["s1"]
            t["set_w"] = {i: 1 if w1 else 2}
            self.learn.resolve(t["id"], "set", 1 if w1 else 0, stage=i)
            self.db.execute("UPDATE tt_pred SET y=? WHERE id=? AND kind='next' AND y IS NULL AND stage BETWEEN ? AND ?",
                            (1 if w1 else 0, t["id"], i * 10, i * 10 + 9))
            self._settle(t, f"ТТ Сет{i}", w1)
            self.fire_result(t, i, None, None, w1=w1)
        now = time.time()
        for k in [k for k in self.fire_pick if k[0] == t["id"]]:
            fp = self.fire_pick.pop(k)
            if len(fp) > 4 and now - fp[4] < 7200:
                self.tg.send(f"⚪ 🔥 {k[1]}-й сет · итог неизвестен: матч пропал из ленты Фонбета до конца сета "
                             f"(такая ставка обычно — возврат)\n🏓 {t['t1']} – {t['t2']}", route="tt")
        for k in [k for k in self.settot if k[0] == t["id"]]:
            rec = self.settot.pop(k)
            if rec.get("sent") is not None and now - rec.get("ts", now) < 7200:
                self.tg.send(f"⚪ 🔥 {k[1]}-й сет · ТОТАЛ · итог неизвестен: матч пропал из ленты Фонбета до конца сета\n"
                             f"🏓 {t['t1']} – {t['t2']}", route="tt")

    def settle_match(self, t):
        try:
            self.settle_lost(t)
        except Exception as e:
            LOG.append(f"⚠️ матч пропал из ленты: {e} {err_where(e)}")
        self.track_final(t)
        self.learn_resolve(t)
        if t["s1"] != t["s2"] and max(t["s1"], t["s2"]) >= t.get("need", 3):
            self._settle(t, "ТТ Матч", t["s1"] > t["s2"])
        self.settle_total(t)
        if self.hist.add(t, t.get("risky", False), t.get("league", "")):
            self.rating.add(t["t1"], t["t2"], " ".join(f"{a}-{b}" for a, b in t["done"]))
        self.learn.log_p0(t, self.p0.get(t["id"]))
        self.p0.pop(t["id"], None)
        self.fut_cache.pop(t["id"], None)
        self.tot_cache.pop(t["id"], None)
        self.runs.pop(t["id"], None)
        self.total_bet.discard(t["id"])
        if len(self.cool) > 5000:          # паузы между одинаковыми сигналами — старые уже ничего не держат
            now = time.time()
            self.cool = {k: v for k, v in self.cool.items() if now - v < COOLDOWN}


# ---------------------- хоккей и большой теннис (бета) ----------------------
def hockey_minute(misc, parts, now=None):
    """Минута хоккейного матча (0–60, дальше — овертайм) из таймера Фонбета."""
    now = time.time() if now is None else now
    sec, ts = misc.get("timerSeconds"), misc.get("timerUpdateTimestampMsec")
    if sec is None:
        return None
    el = int(sec) + (max(0.0, now - ts / 1000) if ts and misc.get("timerDirection", 1) == 1 else 0)
    mins = el / 60
    if len(parts) >= 2 and int(sec) <= 1260:      # таймер считает только текущий период
        mins += 20 * (len(parts) - 1)
    return min(70, int(mins))


def tennis_match_prob(a, b, s, need):
    memo = {}

    def g(x, y):
        if x >= need:
            return 1.0
        if y >= need:
            return 0.0
        if (x, y) not in memo:
            memo[(x, y)] = s * g(x + 1, y) + (1 - s) * g(x, y + 1)
        return memo[(x, y)]
    return g(a, b)


def tennis_set_p(a, b, p_match, need):
    lo, hi = 0.02, 0.98
    for _ in range(30):
        mid = (lo + hi) / 2
        if tennis_match_prob(a, b, mid, need) < p_match:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def tennis_scores(a, b, s, need):
    out = {}

    def rec(x, y, pr):
        if x >= need or y >= need:
            out[f"{x}:{y}"] = out.get(f"{x}:{y}", 0) + pr
            return
        rec(x + 1, y, pr * s)
        rec(x, y + 1, pr * (1 - s))
    rec(a, b, 1.0)
    return sorted(out.items(), key=lambda kv: -kv[1])[:3]


def src_acc(db, src):
    try:
        r = db.execute("SELECT n, ok FROM src_stat WHERE src=?", (src,)).fetchone()
    except sqlite3.Error:
        return None, 0
    return ((r[1] / r[0]) if r and r[0] else None), (r[0] if r else 0)


def verdict(db, mk3, dz, names, sport):
    """Итог без ИИ: рынок — основа; источники (мнение API-Football, форма, очные) двигают его чуть-чуть,
    и только настолько, насколько они сами угадывали раньше лучше рынка. Возвращает (p3, строки)."""
    p = list(mk3)
    notes, agree = [f"рынок: {names[0]} {pct(mk3[0])} · ничья {pct(mk3[1])} · {names[2]} {pct(mk3[2])}"], []
    fav_mk = max(range(3), key=lambda k: mk3[k])
    acc_m, n_m = src_acc(db, "Рынок")

    def weight(src, base):
        acc, n = src_acc(db, src)
        if n < 30 or acc is None or acc_m is None:
            return base                            # мало данных — маленький вес
        return max(0.0, min(0.4, base + (acc - acc_m) * 2))
    if dz and dz.get("pick"):
        af = dz["pick"]
        tot = sum(af) or 1
        af = [x / tot for x in af]
        w = weight("API-Football", 0.15)
        p = [(1 - w) * a + w * b for a, b in zip(p, af)]
        k = max(range(3), key=lambda i: af[i])
        notes.append(f"API-Football за {names[k]} {pct(af[k])} (вес {w:.0%})")
        agree.append(k == fav_mk)
    if dz and dz.get("form"):
        fh, fa = dz["form"]
        shift = max(-0.04, min(0.04, (fh - fa) * 0.06))
        if abs(shift) >= 0.01:
            p[0], p[2] = p[0] + shift, p[2] - shift
            k = 0 if shift > 0 else 2
            notes.append(f"форма за {names[k]} ({pct(fh)} против {pct(fa)})")
            agree.append(k == fav_mk)
    if dz and dz.get("h2h"):
        w_, d_, l_ = dz["h2h"]
        n = w_ + d_ + l_
        if n >= 4 and abs(w_ - l_) / n >= 0.3:
            shift = max(-0.03, min(0.03, (w_ - l_) / n * 0.04))
            p[0], p[2] = p[0] + shift, p[2] - shift
            k = 0 if w_ > l_ else 2
            notes.append(f"очные за {names[k]} ({max(w_, l_)} из {n})")
            agree.append(k == fav_mk)
    p = [max(0.01, x) for x in p]
    t = sum(p)
    p = [x / t for x in p]
    k = max(range(3), key=lambda i: p[i])
    if not agree:
        tag = "только рынок — досье нет"
    elif all(agree) and k == fav_mk:
        tag = "источники согласны с рынком ✅"
    elif not any(agree):
        tag = "источники против рынка ⚠️"
    else:
        tag = "источники расходятся ⚠️"
    strong = bool(agree) and all(agree) and p[k] >= 0.55
    head = f"⚖️ {'🔥 ' if strong else ''}Вердикт: {names[k]} {pct(p[k])} — {tag}"
    return p, [head, "  " + " · ".join(notes)], strong


def src_stat(db, src, ok):
    """Счёт «угадал / не угадал» по каждому внешнему источнику — видно, кому из них верить."""
    db.execute("CREATE TABLE IF NOT EXISTS src_stat(src TEXT PRIMARY KEY, n INT, ok INT)")
    db.execute("INSERT INTO src_stat VALUES(?,1,?) ON CONFLICT(src) DO UPDATE SET n=n+1, ok=ok+excluded.ok",
               (src, int(ok)))


DEC_TAKE = {2: 0.68, 3: 0.57}     # 🟢 БРАТЬ: шанс выбора от 68% (2 исхода) / 57% (3 исхода)
DEC_CARE = {2: 0.61, 3: 0.50}     # 🟡 ОСТОРОЖНО: от 61% / 50%; ниже — ⚪ ПРОПУСК (раньше 57% — слишком часто мимо)
DEC_ICON = {"БРАТЬ": "🟢 БРАТЬ", "ОСТОРОЖНО": "🟡 50/50", "ПРОПУСК": "⚫ РИСК"}
# 🟢 — кэф выгодный и рынок уже доказал плюс; 🟡 — кэф выгодный, но плюс ещё не доказан (50/50);
# ⚫ — повышенный риск: шанс мал, кэф ниже нормы или не выгоден, договорная лига, рынок в минусе


DEC_EV_TAKE = 3.0        # 🟢 БРАТЬ — только если кэф даёт хотя бы +3% к справедливому
LVL_RANK = {"БРАТЬ": 2, "ОСТОРОЖНО": 1, "ПРОПУСК": 0}
DEC_RULE = "p"           # какое правило в заголовке: "ev" (по выгоде кэфа) или "p" (только по вероятности)
DEC_P_EV_FLOOR = -8.0    # даже по правилу «по вероятности»: кэф хуже справедливого на 8%+ — это пропуск
DEC_RULE_MIN = 60        # переключаться не раньше, чем у обоих правил наберётся столько сыгравших ставок
DEC_RULE_NAME = {"ev": "по выгоде кэфа", "p": "по вероятности"}


DEC_CONTRA = False        # против рынка: только кэф от 1.70 и только где наш шанс выше, чем у букмекера
CONTRA_ODD = 1.70
CONTRA_CARE, CONTRA_TAKE = 0.03, 0.08   # наш шанс выше рыночного (1/кэф) на 3 п.п. — 🟡, на 8 п.п. — 🟢
DEC_CLASSIC = False       # решения «как в 14:30»: по шансу 65% / 57%, без фильтров по кэфу, рынкам и поправки на точность
DEC_C_TAKE = {2: 0.65, 3: 0.55}
DEC_C_CARE = {2: 0.57, 3: 0.47}
DEC_C_ODD_FLOOR = 1.30    # улучшение: кэфы ниже 1.30 в плюс не выводят — такие решения молча ⚪
DEC_ODD_MIN = 1.60        # 🟢/🟡 — только с кэфом от 1.60
DEC_VALUE = 1.05          # ...и только value: кэф выше справедливого (1/шанс) хотя бы на 5%


DOG_EV = 999              # 🐶 андердог: кэф на него завышен — ожидаемая выгода от +10%
DOG_ODDS = (1.60, 3.50)   # слишком длинные кэфы — лотерея, не берём


def _ev(c):
    return c[1] * c[4] - 1 if c and len(c) > 4 and c[4] and c[1] else None


def pick2(fav, dog):
    """Фаворит по модели или андердог: если на фаворита кэф занижен, а на андердога завышен
    настолько, что ставка на андердога в плюс (EV от DOG_EV) — кандидат андердог с пометкой 🐶."""
    e = _ev(dog)
    if DEC_CONTRA:
        ok = lambda c: c and len(c) > 4 and c[4] and CONTRA_ODD <= c[4] <= DOG_ODDS[1]
        ef = _edge(fav[1], fav[4]) if ok(fav) else -1
        ed = _edge(dog[1], dog[4]) if ok(dog) else -1
        pick, other = (dog, fav) if ed > ef and ed >= CONTRA_CARE else (fav, dog)
        po, oo = (pick[4] if len(pick) > 4 else None), (other[4] if len(other) > 4 else None)
        if po and oo and po > oo:           # андердог — по рынку: на кого кэф выше
            return ("🐶 " + pick[0],) + tuple(pick[1:])
        return pick
    if DEC_CLASSIC:
        return fav
    if e is not None and e * 100 >= DOG_EV and DOG_ODDS[0] <= dog[4] <= DOG_ODDS[1]:
        return ("🐶 " + dog[0],) + tuple(dog[1:])
    return fav


def dog3(probs, odds, names, label, keyf):
    """Исход 1Х2: лучший не-фаворитный исход, если кэф на него завышен (EV от DOG_EV)."""
    if DEC_CLASSIC and not DEC_CONTRA:
        return None
    fav = max(range(3), key=lambda i: probs[i])
    if DEC_CONTRA:
        best = None
        for i in range(3):
            if i != fav and odds[i] and CONTRA_ODD <= odds[i] <= DOG_ODDS[1] and probs[i] - 1 / odds[i] >= CONTRA_CARE:
                e = probs[i] - 1 / odds[i]
                if best is None or e > best[0]:
                    best = (e, (f"🐶 {label} — {names[i]}", probs[i], 3, keyf(i), odds[i]))
        fe = probs[fav] - 1 / odds[fav] if odds[fav] and odds[fav] >= CONTRA_ODD else -1
        return best[1] if best and best[0] > fe else None
    best = None
    for i in range(3):
        if i == fav or not odds[i]:
            continue
        e = probs[i] * odds[i] - 1
        if e * 100 >= DOG_EV and DOG_ODDS[0] <= odds[i] <= DOG_ODDS[1] and (best is None or e > best[0]):
            best = (e, (f"🐶 {label} — {names[i]}", probs[i], 3, keyf(i), odds[i]))
    return best[1] if best else None


def tot2(label, line, pover, o_over, o_under, raw=None):
    """Тотал: сторона по модели или 🐶 противоположная, если на неё кэф завышен."""
    side = "ТБ" if pover >= 0.5 else "ТМ"
    oth = "ТМ" if side == "ТБ" else "ТБ"
    po = max(pover, 1 - pover)
    ro = None if raw is None else (raw if side == "ТБ" else 1 - raw)
    fav = (f"{label} {side} {line:g}", po, 2, ("tot", line, side), o_over if side == "ТБ" else o_under, ro)
    dog = (f"{label} {oth} {line:g}", 1 - po, 2, ("tot", line, oth), o_under if side == "ТБ" else o_over,
           None if ro is None else 1 - ro)
    return pick2(fav, dog)


DEC_ODD_MIN_SET = 1.30    # победа в сете — кэф от 1.30


DEC_ODD_MIN_LIVE = 1.50   # сет, который идёт сейчас, — кэф от 1.50


def odd_min(key=None, label=""):
    if key and key[0] == "set" and len(key) > 3 and key[3] == "live":
        return DEC_ODD_MIN_LIVE
    return DEC_ODD_MIN_SET if (key and key[0] == "set") or (label and mkt_type(label).startswith("сет")) else DEC_ODD_MIN


def odd_from(p, key=None):
    """С какого кэфа брать: не ниже минимума рынка и не ниже справедливого + 5%."""
    if DEC_CONTRA:
        return max(CONTRA_ODD, 1 / max(0.05, p - CONTRA_CARE))
    if DEC_CLASSIC:
        return max(DEC_C_ODD_FLOOR, 1 / p)
    return max(odd_min(key), DEC_VALUE / p)


def odd_hint(p, key=None):
    return f" · брать от {odd_from(p, key):.2f}"


def DEC_DOG_EV():
    return DOG_EV


def qual(p, odd, label=""):
    """Подходящая ставка по текущему режиму (для статистики рынков и сравнения видов спорта)."""
    if not (odd and p):
        return False
    if DEC_CONTRA:
        return odd >= CONTRA_ODD and p - 1 / odd >= CONTRA_CARE
    return odd >= odd_min(label=label) and p * odd >= DEC_VALUE


def qual_name():
    return f"кэф от {CONTRA_ODD:.2f}, против рынка" if DEC_CONTRA else f"кэф от {DEC_ODD_MIN:.2f}, value"


def _edge(p, odd):
    return p - 1 / odd


def _dec_contra(cands, risky, rule):
    best = None
    for c in cands:
        if not c or c[1] is None:
            continue
        label, p, n, key = c[:4]
        odd = c[4] if len(c) > 4 else None
        raw = c[5] if len(c) > 5 else None
        ev = (p * odd - 1) * 100 if odd else None
        if odd:
            e = _edge(p, odd)
            if odd < CONTRA_ODD:
                lvl, why = "ПРОПУСК", f"кэф {odd} ниже {CONTRA_ODD:.2f}"
            elif e >= CONTRA_TAKE:
                lvl, why = "БРАТЬ", f"рынок недооценивает: у Фонбета {1 / odd:.0%}, у нас {p:.0%}"
            elif e >= CONTRA_CARE:
                lvl, why = "ОСТОРОЖНО", f"рынок недооценивает: у Фонбета {1 / odd:.0%}, у нас {p:.0%}"
            else:
                lvl, why = "ПРОПУСК", "рынок оценивает так же или выше — против него не идём"
        else:
            e = _edge(p, CONTRA_ODD)
            lvl, why = ("ОСТОРОЖНО", "кэфа ещё нет") if e >= CONTRA_CARE else ("ПРОПУСК", "")
        if risky and lvl != "ПРОПУСК":
            lvl, why = "ПРОПУСК", "лига с риском договорных — не ставим, только учимся"
        d = {"lvl": lvl, "label": label, "p": p, "key": key, "risky": risky, "odd": odd, "ev": ev, "why": why,
             "rule": rule, "raw": raw}
        score = (LVL_RANK[lvl], e)
        if best is None or score > best[0]:
            best = (score, d)
    return best[1] if best else None


def _dec_classic(cands, risky, rule):
    best = None
    for c in cands:
        if not c or c[1] is None:
            continue
        label, p, n, key = c[:4]
        odd = c[4] if len(c) > 4 else None
        raw = c[5] if len(c) > 5 else None
        ev = (p * odd - 1) * 100 if odd else None
        lvl = "БРАТЬ" if p >= DEC_C_TAKE[n] else "ОСТОРОЖНО" if p >= DEC_C_CARE[n] else "ПРОПУСК"
        why = ""
        if risky and lvl == "БРАТЬ":
            lvl, why = "ОСТОРОЖНО", "лига с риском договорных"
        if lvl != "ПРОПУСК" and odd and odd < DEC_C_ODD_FLOOR:
            lvl, why = "ПРОПУСК", f"кэф {odd} слишком мал — в плюс не выйти"
        d = {"lvl": lvl, "label": label, "p": p, "key": key, "risky": risky, "odd": odd, "ev": ev, "why": why,
             "rule": rule, "raw": raw}
        score = (LVL_RANK[lvl], p - DEC_C_TAKE[n])
        if best is None or score > best[0]:
            best = (score, d)
    return best[1] if best else None


def _dec_one(cands, risky, rule):
    if DEC_CONTRA:
        return _dec_contra(cands, risky, rule)
    if DEC_CLASSIC:
        return _dec_classic(cands, risky, rule)
    best = None
    for c in cands:
        if not c or c[1] is None:
            continue
        label, p, n, key = c[:4]
        odd = c[4] if len(c) > 4 else None
        raw = c[5] if len(c) > 5 else None
        ev = (p * odd - 1) * 100 if odd else None
        why = ""
        lvl = "БРАТЬ" if p >= DEC_TAKE[n] else "ОСТОРОЖНО" if p >= DEC_CARE[n] else "ПРОПУСК"
        if label.startswith("🐶"):
            if ev is not None and ev >= DEC_DOG_EV() and DOG_ODDS[0] <= odd <= DOG_ODDS[1]:
                lvl, why = "ОСТОРОЖНО", f"андердог: кэф {odd} завышен, справедливый {1 / p:.2f}"
            else:
                lvl, why = "ПРОПУСК", "андердог: после поправки на точность выгоды нет"
        if rule == "p" and ev is not None and round(ev) <= DEC_P_EV_FLOOR and lvl != "ПРОПУСК":
            lvl, why = "ПРОПУСК", f"кэф {odd} сильно ниже справедливого {1 / p:.2f} (EV {ev:+.0f}%)"
        if rule == "ev":
            if ev is None and lvl == "БРАТЬ":
                lvl, why = "ОСТОРОЖНО", "кэфа на это нет — выгоду не проверить"
            elif ev is not None and ev < 0 and lvl != "ПРОПУСК":
                lvl, why = "ПРОПУСК", f"кэф {odd} ниже справедливого {1 / p:.2f} — выгоды нет"
            elif ev is not None and ev < DEC_EV_TAKE and lvl == "БРАТЬ":
                lvl, why = "ОСТОРОЖНО", f"кэф {odd} почти справедливый ({1 / p:.2f})"
        if risky and lvl == "ОСТОРОЖНО" and p < DEC_TAKE[n]:
            lvl, why = "ПРОПУСК", f"лига с риском договорных — здесь нужен шанс от {DEC_TAKE[n]:.0%}"
        if risky and lvl == "БРАТЬ":
            lvl, why = "ОСТОРОЖНО", "лига с риском договорных"
        if lvl != "ПРОПУСК":
            if odd and odd < odd_min(key):
                lvl, why = "ПРОПУСК", f"кэф {odd} ниже {odd_min(key):.2f}"
            elif odd and odd < odd_from(p, key):
                lvl, why = "ПРОПУСК", f"не value: кэф {odd}, а брать от {odd_from(p, key):.2f} (справедливый {1 / p:.2f})"
        d = {"lvl": lvl, "label": label, "p": p, "key": key, "risky": risky, "odd": odd, "ev": ev, "why": why,
             "rule": rule, "raw": raw}
        if rule == "ev":
            score = (LVL_RANK[lvl], ev if ev is not None else -1, p - DEC_TAKE[n])
        else:
            score = (LVL_RANK[lvl], p - DEC_TAKE[n])
        if best is None or score > best[0]:
            best = (score, d)
    return best[1] if best else None


DAILY_HOUR = 9           # во сколько (по часам сервера) присылать сводку за прошедшие сутки


def dec_log_add(db, d, ok):
    """Каждое сыгравшее решение — отдельной строкой: из них сводка за сутки и проверка серий."""
    db.execute("CREATE TABLE IF NOT EXISTS dec_log(ts REAL, lvl TEXT, label TEXT, p REAL, odd REAL, ok INT)")
    db.execute("INSERT INTO dec_log VALUES(?,?,?,?,?,?)",
               (time.time(), d["lvl"], d["label"][:80], d["p"], d.get("odd"), int(ok)))


def dec_log_rows(db, since=0):
    try:
        return db.execute("SELECT ts, lvl, p, odd, ok FROM dec_log WHERE ts >= ? ORDER BY ts", (since,)).fetchall()
    except sqlite3.Error:
        return []


def daily_lines(db, hours=24):
    """Как сработали ВСЕ решения сканера за сутки — не только те, на которые вы зашли."""
    rows = dec_log_rows(db, time.time() - hours * 3600)
    if not rows:
        return ["За сутки сыгравших решений нет."]
    out = []
    for lv in ("БРАТЬ", "ОСТОРОЖНО", "ПРОПУСК"):
        r = [x for x in rows if x[1] == lv]
        if r:
            w = sum(x[4] for x in r)
            out.append(f"{DEC_ICON[lv]}: {len(r)} — ✅ {w} · ❌ {len(r) - w} ({w / len(r):.0%})")
    for name, lv in (("Ставка 1 на каждое 🟢", ("БРАТЬ",)), ("Ставка 1 на каждое 🟢+🟡", ("БРАТЬ", "ОСТОРОЖНО"))):
        r = [x for x in rows if x[1] in lv and x[3]]
        if r:
            pf = sum((x[3] - 1) if x[4] else -1 for x in r)
            out.append(f"{name}: {len(r)} ст., итог {pf:+.1f} (ROI {pf / len(r):+.0%})")
    st = [x[4] for x in rows if x[1] != "ПРОПУСК"]
    if st:
        best = worst = cur = 0
        prev = None
        for v in st:
            cur = cur + 1 if v == prev else 1
            prev = v
            if v:
                best = max(best, cur)
            else:
                worst = max(worst, cur)
        out.append(f"Самая длинная серия за сутки (🟢+🟡): ✅ {best} подряд · ❌ {worst} подряд")
    return out


def streak_lines(db):
    """Есть ли «серии» на самом деле: зависит ли исход решения от исходов предыдущих (по всей базе)."""
    st = [x[4] for x in dec_log_rows(db) if x[1] != "ПРОПУСК"]
    if len(st) < 60:
        return [f"Проверка серий: нужно 60+ сыгравших 🟢/🟡, сейчас {len(st)}."]
    out = ["Проверка серий (🟢+🟡, вся база):"]
    base = sum(st) / len(st)
    out.append(f"  в среднем заходит {base:.0%} из {len(st)}")
    found = False
    for k, name in ((1, "1"), (2, "2"), (3, "3")):
        aw = [st[i] for i in range(k, len(st)) if all(st[i - j] for j in range(1, k + 1))]
        al = [st[i] for i in range(k, len(st)) if not any(st[i - j] for j in range(1, k + 1))]
        if len(aw) < 15 or len(al) < 15:
            continue
        pw, pl = sum(aw) / len(aw), sum(al) / len(al)
        pp = (sum(aw) + sum(al)) / (len(aw) + len(al))
        se = (pp * (1 - pp) * (1 / len(aw) + 1 / len(al))) ** 0.5 or 1
        z = (pw - pl) / se
        mark = ""
        if abs(z) >= 2.6:
            found = True
            mark = " ← похоже на настоящую закономерность"
        out.append(f"  после {name} ✅ подряд: заходит {pw:.0%} ({len(aw)}) · после {name} ❌ подряд: {pl:.0%} ({len(al)})"
                   f" · z={z:+.1f}{mark}")
    out.append("  Вывод: серии есть — исход зависит от предыдущих." if found else
               "  Вывод: серий нет — после побед и после проигрышей заходит примерно одинаково, ловить «полосу» бессмысленно.")
    return out


SPORT_DBS = (("tt", "🏓 Настольный теннис"), ("football", "⚽ Футбол"), ("hockey", "🏒 Хоккей"),
             ("tennis", "🎾 Большой теннис"), ("cyber", "🎮 Киберфутбол"))


def _roi(rows):
    """rows: [(odd, ok)] → (n, заходит, ROI, погрешность ROI)."""
    n = len(rows)
    if not n:
        return 0, 0, 0, 0
    x = [(o - 1) if k else -1.0 for o, k in rows]
    m = sum(x) / n
    sd = (sum((v - m) ** 2 for v in x) / max(1, n - 1)) ** 0.5
    return n, sum(k for _, k in rows) / n, m, sd / n ** 0.5


def compare_report():
    """Какой вид спорта даёт больше точных прогнозов и где реально плюс — по всем базам сразу."""
    res = []
    for name, title in SPORT_DBS:
        path = db_path(name)
        if not os.path.exists(path):
            continue
        try:
            db = sqlite3.connect(path)
            rows = db.execute("SELECT lvl, label, p, odd, ok FROM dec_log").fetchall()
            db.close()
        except sqlite3.Error:
            continue
        if not rows:
            continue
        act = [r for r in rows if r[0] != "ПРОПУСК"]
        hit = sum(r[4] for r in act) / len(act) if act else None
        val = [(o, k) for _, lb, p, o, k in rows if qual(p, o, lb)]
        n, w, roi, se = _roi(val)
        mk = {}
        for _, lb, p, o, k in rows:
            if qual(p, o, lb):
                mk.setdefault(mkt_type(lb), []).append((o, k))
        res.append((title, len(rows), len(act), hit, n, w, roi, se,
                    {t: _roi(v) for t, v in mk.items() if len(v) >= 10}))
    if not res:
        return "Сыгравших решений пока нет ни в одном виде спорта."
    out = ["📊 СРАВНЕНИЕ ВИДОВ СПОРТА (все сыгравшие решения)"]
    for title, tot, na, hit, n, w, roi, se, mk in sorted(res, key=lambda r: -(r[6] - 2 * r[7]) if r[4] >= 30 else 9):
        out.append(f"\n{title}")
        out.append(f"  решений всего {tot}; 🟢+🟡: {na}" + (f", заходит {hit:.0%}" if hit is not None else ""))
        if n:
            if n < 30:
                verdict = "мало ставок — пока не вывод"
            elif roi - 2 * se > 0:
                verdict = "✅ ПЛЮС подтверждён"
            elif roi + 2 * se < 0:
                verdict = "❌ минус подтверждён"
            else:
                verdict = "≈ около нуля — пока не ясно"
            out.append(f"  {qual_name()}: {n} ст., заходит {w:.0%}, ROI {roi:+.1%} (±{2 * se:.0%}) → {verdict}")
        else:
            out.append(f"  ставок ({qual_name()}) пока нет")
        if mk:
            out.append("  по рынкам: " + " · ".join(f"{t} {v[0]} ст. ROI {v[2]:+.0%}" for t, v in sorted(mk.items())))
    best = [r for r in res if r[4] >= 30 and r[6] - 2 * r[7] > 0]
    out.append("\n" + (f"Итог: плюс подтверждён — {', '.join(r[0] for r in best)}. Ставить одинаковой суммой, 1–2% банка."
                        if best else "Итог: подтверждённого плюса пока нет ни в одном виде спорта. "
                                     "«±» — погрешность: пока ROI в её пределах, плюс может быть удачей."))
    return "\n".join(out)


def odds_lines(db):
    """Решения 🟢+🟡 по диапазонам кэфа: как часто заходили и сколько принесли (ставка 1 на каждое)."""
    allr = [(odd, ok) for _, lvl, _, odd, ok in dec_log_rows(db) if lvl != "ПРОПУСК"]
    rows = [(o, k) for o, k in allr if o]
    if not allr:
        return []
    out = [f"  решений 🟢+🟡: {len(allr)}, из них с кэфом Фонбета: {len(rows)}"
           + (" (без кэфа — Фонбет ещё не дал линию на этот сет, в ROI не считаются)" if len(rows) < len(allr) else "")]
    for lo, hi in ((1.0, 1.4), (1.4, 1.6), (1.6, 1.8), (1.8, 2.1), (2.1, 99)):
        b = [(o, k) for o, k in rows if lo <= o < hi]
        if not b:
            continue
        n, w = len(b), sum(k for _, k in b)
        roi = sum((o - 1) if k else -1 for o, k in b) / n * 100
        need = sum(1 / o for o, _ in b) / n
        name = f"{lo:.2f}–{hi:.2f}" if hi < 99 else f"от {lo:.2f}"
        out.append(f"  кэф {name}: {n} ст., заходит {w / n:.0%} (нужно {need:.0%} для нуля), ROI {roi:+.0f}%"
                   + (" ✅" if roi > 0 and n >= 30 else " (мало ставок — пока не вывод)" if n < 30 else ""))
    return out


_STREAK_CACHE = {}


def streak_state(db, skip_total=False):
    """Текущая серия решений (🟢+🟡) и проверка по базе: заходит ли после такой серии чаще обычного.
    Возвращает (строку для сообщения, «проверенный сигнал» True/False)."""
    hit = _STREAK_CACHE.get((id(db), skip_total))
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    try:
        rows = db.execute("SELECT lvl, label, ok FROM dec_log WHERE ts >= ? ORDER BY ts",
                          (time.time() - 30 * 86400,)).fetchall()
    except sqlite3.Error:
        rows = []
    st = [ok for lvl, lb, ok in rows if lvl != "ПРОПУСК" and not (skip_total and "тотал" in (lb or "").lower())]
    res = ("", False)
    if st:
        last = st[-1]
        run = 0
        for v in reversed(st):
            if v != last:
                break
            run += 1
        marks = "".join("✅" if v else "❌" for v in st[-6:])
        base = sum(st) / len(st)
        # что бывает после такой же серии (k подряд того же знака) — по всей базе
        k = min(run, 4)
        nxt = [st[i] for i in range(k, len(st)) if all(st[i - j] == last for j in range(1, k + 1))]
        proven = False
        note = ""
        if len(nxt) >= 30 and len(st) >= 200:
            pn = sum(nxt) / len(nxt)
            se = (base * (1 - base) / len(nxt)) ** 0.5 or 1
            z = (pn - base) / se
            note = f"по базе после такой серии заходит {pn:.0%} (обычно {base:.0%})"
            proven = abs(z) >= 2.6
            note += " — закономерность подтверждена 📈" if proven and z > 0 else \
                    " — закономерность подтверждена: после такой серии хуже ⚠️" if proven else " — разницы нет"
        elif len(st) < 200:
            note = f"идёт анализ серий ({len(st)} решений, нужно 200)"
        else:
            note = f"идёт анализ: таких серий в базе пока {len(nxt)}, нужно 30"
        if not last and run >= 2:
            head = f"🔴 Серия поражений: {run} подряд {marks}"
        elif last and run >= 2:
            head = f"🟢 Серия побед: {run} подряд {marks}"
        elif last and len(st) >= 3 and not st[-2] and not st[-3]:
            head = f"🟢 Серия поражений прервана {marks}"
        else:
            head = f"Последние решения: {marks}"
        res = (f"{head} · {note}", proven and not last and nxt and sum(nxt) / len(nxt) > base)
    _STREAK_CACHE[(id(db), skip_total)] = (time.time(), res)
    return res


PICK_BUF = []            # прогнозы, присланные боту для сравнения: (время, разбор)
PICK_TTL = 300           # сравниваются все, что пришли за последние 5 минут
_DEC_RE = re.compile(r"^(🟢 БРАТЬ|🟡 ОСТОРОЖНО): (.+?)(?: @ ([\d.]+))? \((\d+)%[^)]*\)")
_SKIP_RE = re.compile(r"^(?:⚪ ПРОПУСК|⚫ РИСК) — .*?\(лучшее: (.+?) (\d+)%(?: @ ([\d.]+))?\)")
_SPORT_ICON = {"🏓": "tt", "⚽": "fb", "🏒": "hockey", "🎾": "tennis"}
_SHORT_RE = re.compile(r"^(?:💰 |🐶 андердог · |↔️ против рынка · )?(?:▶️ )?(\d+-й сет|Тотал [^:]+): (.*?)(\d+)%(?: @ ([\d.]+))?(?: \(EV [^)]*\))?(?: · брать от [\d.]+(?: до [\d.]+)?)? → (🟢 БРАТЬ|🟡 ОСТОРОЖНО|🟡 50/50|⚪ ПРОПУСК|⚫ РИСК)")


def pick_parse(text):
    """Из пересланных/вставленных сообщений бота достаём решения: подпись, шанс, кэф, матч, вид спорта."""
    lines = [x.strip() for x in text.splitlines()]
    out = []
    head = ""
    for ln in lines:
        if ln.startswith("🏓 ") and " – " in ln:
            head = ln
        m = _SHORT_RE.match(ln)
        if m and head:
            lvl = {"🟢": "БРАТЬ", "🟡": "ОСТОРОЖНО", "⚪": "ПРОПУСК", "⚫": "ПРОПУСК"}[m.group(5)[:1]]
            label = (m.group(1) + (" — " + m.group(2).strip() if m.group(2).strip() else "")).strip()
            if ln.startswith("🐶") or ln.startswith("↔️"):
                label = "🐶 " + label
            out.append({"lvl": lvl, "label": label, "p": int(m.group(3)) / 100,
                        "odd": float(m.group(4)) if m.group(4) else None,
                        "title": head[2:].split(" · ")[0].strip()[:60], "sport": "tt", "risky": "договорные" in head})
    if out:
        return out
    for i, ln in enumerate(lines):
        m, lvl = _DEC_RE.match(ln), None
        if m:
            lvl = "БРАТЬ" if m.group(1).startswith("🟢") else "ОСТОРОЖНО"
            label, odd, p = m.group(2), m.group(3), int(m.group(4)) / 100
        else:
            m = _SKIP_RE.match(ln)
            if not m:
                continue
            lvl, label, p, odd = "ПРОПУСК", m.group(1), int(m.group(2)) / 100, m.group(3)
        block = []
        for x in lines[i + 1:]:
            if _DEC_RE.match(x) or _SKIP_RE.match(x):
                break
            block.append(x)
        title = next((x for x in block if " – " in x), "")
        sport = next((v for k, v in _SPORT_ICON.items() if any(k in x for x in block[:3])), None)
        out.append({"lvl": lvl, "label": label, "p": p, "odd": float(odd) if odd else None,
                    "title": title.split("  ")[0][:60], "sport": sport,
                    "risky": any("договорных" in x for x in block)})
    return out


def pick_calib(db, p):
    """Как на деле сбываются решения сканера с таким же шансом (±5 п.п.) — по журналу решений."""
    if db is None:
        return p, ""
    try:
        r = db.execute("SELECT COUNT(*), SUM(ok) FROM dec_log WHERE p BETWEEN ? AND ?", (p - 0.05, p + 0.05)).fetchone()
    except sqlite3.Error:
        return p, ""
    n, w = r[0] or 0, r[1] or 0
    if n < 30:
        return p, f"калибровки ещё нет ({n} похожих решений)"
    real = (w + 30 * p) / (n + 30)
    mark = "✅" if w / n >= p - 0.03 else "⚠️ сканер тут переоценивает"
    return real, f"такие {pct(p)} у сканера сбываются {w / n:.0%} из {n} {mark}"


def pick_best(text, dbs):
    """Ответ на присланные прогнозы: все за 5 минут — по местам, и одно итоговое решение."""
    items = pick_parse(text)
    if not items:
        return None
    now = time.time()
    PICK_BUF[:] = [x for x in PICK_BUF if now - x[0] < PICK_TTL]
    seen = {(x[1]["title"], x[1]["label"]) for x in PICK_BUF}
    PICK_BUF.extend((now, it) for it in items if (it["title"], it["label"]) not in seen)
    rank = []
    for _, it in PICK_BUF:
        pr, cal = pick_calib(dbs.get(it["sport"]), it["p"])
        d = _dec_one([(it["label"], pr, 2, ("x",), it["odd"])], it["risky"], DEC_RULE)   # то же правило, что в прогнозах
        lvl, why, ev = d["lvl"], d["why"], d["ev"]
        rank.append(((LVL_RANK[lvl], ev if ev is not None else -99, pr), it, pr, ev, lvl, why, cal))
    rank.sort(key=lambda x: x[0], reverse=True)
    out = [f"🏆 ЛУЧШЕЕ ИЗ {len(rank)} (присланные за 5 мин)"]
    for i, (_, it, pr, ev, lvl, why, cal) in enumerate(rank, 1):
        odd = f" @ {it['odd']}" if it["odd"] else ""
        evs = f", EV {ev:+.0f}%" if ev is not None else ""
        out.append(f"{i}. {DEC_ICON[lvl]}: {it['title'] or 'матч'} — {it['label']}{odd} ({pct(pr)}{evs})"
                   + (f"\n   {why}" if why else "") + (f"\n   {cal}" if cal else ""))
    take = [x for x in rank if x[4] == "БРАТЬ"]
    care = [x for x in rank if x[4] == "ОСТОРОЖНО"]
    if take:
        out.append(f"Итог: брать №{rank.index(take[0]) + 1}" + (f" (ещё {len(take) - 1} 🟢 ниже)" if len(take) > 1 else "")
                   + ". Остальное — пропуск.")
    elif care:
        out.append(f"Итог: 🟢 нет. Если брать — только №{rank.index(care[0]) + 1}, малой суммой.")
    else:
        out.append("Итог: всё ⚫ РИСК — ставить нечего.")
    out.append("Кэфы в live меняются за секунды — сверьте с Фонбетом перед ставкой. «сброс» — начать сравнение заново.")
    return "\n".join(out)


# ---------------- АВТОПИЛОТ (настольный теннис) ----------------
AUTO = {"coin": None, "market_only": False, "notes": [], "ts": 0, "rep_ts": 0, "feed_resets": 0}
AUTO_EVERY, AUTO_REPORT = 3600, 6 * 3600


FLIP_ON, FLIP_MIN = True, 150   # 🔄 ставить наоборот — только где это доказано на 150+ сетах
GUARD_SOFT, GUARD_HARD = 2, 3   # 🛡 после стольких ❌ подряд — отбор строже
TT_STRICT = True   # ставки по сетам: 🟡/🟢 только там, где номер сета и лига не в уверенном минусе


_GUARD = {}


def loss_guard(db):
    """Режим осторожности после серии ❌ (ставки по сетам, без тотала):
    0 — обычный; 2+ ❌ подряд — только сильные ставки; 3+ ❌ — только самые сильные. Первый ✅ снимает режим.
    Возвращает (уровень, ❌ подряд, мин. шанс, мин. выгода %)."""
    hit = _GUARD.get(id(db))
    if hit and time.time() - hit[0] < 20:
        return hit[1]
    rows = None
    if TT_FIRE_ONLY:        # в чат идут только 🔥 — серию считаем по ним: это то, что вы видите и на что ставите
        try:
            rows = [("ОСТОРОЖНО", "", ok) for ok, in db.execute(
                "SELECT ok FROM fire_log WHERE ts >= ? AND ok IS NOT NULL ORDER BY ts DESC LIMIT 50",
                (time.time() - 2 * 86400,))]
        except sqlite3.Error:
            rows = None
    if not rows:
        try:
            rows = db.execute("SELECT lvl, label, ok FROM dec_log WHERE ts >= ? ORDER BY ts DESC LIMIT 50",
                              (time.time() - 2 * 86400,)).fetchall()
        except sqlite3.Error:
            rows = []
    run = 0
    for lvl, lb, ok in rows:
        if lvl == "ПРОПУСК" or "тотал" in (lb or "").lower():
            continue
        if ok:
            break
        run += 1
    if run >= GUARD_HARD:
        res = (2, run, max(0.65, COIN + 0.05), 5.0)
    elif run >= GUARD_SOFT:
        res = (1, run, COIN + 0.03, 3.0)
    else:
        res = (0, run, 0.0, -100.0)
    _GUARD[id(db)] = (time.time(), res)
    return res


def guard_line(db):
    g, run, pmin, evmin = loss_guard(db)
    if not g:
        return ""
    return (f"🛡 Режим осторожности: {run} ❌ подряд — {'беру только самые сильные' if g == 2 else 'отсеиваю слабые'} "
            f"ставки (шанс от {pmin:.0%}, кэф выше справедливого на {evmin:.0f}%+). Первый ✅ снимет режим.")


def tt_flip(t, d, lg):
    """🔄 Если по базе наш выбор в этом сете и лиге проигрывает, а противоположная сторона в плюсе —
    ставка разворачивается: вместо П1 — П2 и наоборот. Только там, где автопилот это доказал."""
    if not FLIP_ON or not d or d["key"][0] != "set":
        return d
    k = d["key"][1]
    fam = league_family(lg) or lg
    fls = AUTO.get("flip", {})
    if (k, fam) in AUTO.get("flip_seen", set()):
        fl = fls.get((k, fam))              # по своей лиге данных хватает — решает только она
    else:
        fl = fls.get((k, "все лиги"))
    if not fl:
        return d
    side = 2 if d["key"][2] == 1 else 1
    so = t["sets_odds"].get(k)
    odd = so[side - 1] if so else None
    nm = t["t1"] if side == 1 else t["t2"]
    nd = dict(d)
    nd["key"] = ("set", k, side) + tuple(d["key"][3:])
    nd["label"] = f"🔄 {k}-й сет{' (идёт)' if len(d['key']) > 3 else ''} — {nm}"
    nd["p"], nd["odd"] = 1 - d["p"], odd
    nd["ev"] = ((1 - d["p"]) * odd - 1) * 100 if odd else None
    if True:                                   # наоборот — при любом кэфе (хоть 3, хоть 5)
        nd["lvl"] = "ОСТОРОЖНО"
        nd["why"] = (f"🔄 НАОБОРОТ: тут наш выбор по базе проигрывает, а ставка на соперника в плюсе "
                     f"({fl[0]:+.0%} на {fl[1]} сетах)")
    return nd


def tt_strict(d, lg, db=None):
    """Строгий отбор ставки на сет: номер сета или лига уверенно в минусе по базе → ⚫ с объяснением."""
    if not TT_STRICT or not d or d["key"][0] != "set" or d["lvl"] == "ПРОПУСК":
        return d
    flipped = d["label"].startswith("🔄")       # «наоборот» доказан отдельно — минус нашего выбора его не глушит
    bs = None if flipped else AUTO.get("bad_sets", {}).get(d["key"][1])
    fam = league_family(lg) or lg
    bl = None if flipped else AUTO.get("bad_lg", {}).get(fam)
    if bs:
        d["lvl"], d["why"] = "ПРОПУСК", f"{d['key'][1]}-й сет по базе в минусе ({bs[0]:+.0%} на {bs[1]} ст.)"
    elif bl:
        d["lvl"], d["why"] = "ПРОПУСК", f"в лиге «{fam}» ставки на сеты в минусе ({bl[0]:+.0%} на {bl[1]} ст.)"
    elif db is not None:
        g, run, pmin, evmin = loss_guard(db)
        ev = d.get("ev")
        if g and (d["p"] < pmin or ev is None or ev < evmin):
            d["lvl"], d["why"] = "ПРОПУСК", (f"🛡 после {run} ❌ подряд беру только сильные: нужен шанс от {pmin:.0%} "
                                              f"и кэф выше справедливого на {evmin:.0f}%+")
    return d


def auto_tune(tt):
    """Раз в час: сам проверяет свои прогнозы и подстраивает параметры — только по фактам из своей базы.
    1) порог «монетки»: с какого шанса ставки на сет на деле приносят больше (ROI с учётом погрешности);
    2) страховка: если после обучения прогноз точнее рынка не стал, а хуже — опирается на рынок;
    3) что из лесенок помогает, а что нет (веса самообучения)."""
    global COIN
    db, notes = tt.db, []
    try:
        rows = db.execute("SELECT p, odd, ok FROM dec_log WHERE odd IS NOT NULL AND label LIKE '%сет%' "
                          "AND label NOT LIKE '%тотал%' ORDER BY ts DESC LIMIT 3000").fetchall()
    except sqlite3.Error as e:
        if "no such table" not in str(e):        # новая база без решений — это не ошибка, просто данных ещё нет
            LOG.append(f"{datetime.now():%H:%M} ⚠️ автопилот не прочитал базу: {e}"[:120])
        AUTO["ts"] = time.time()
        return notes                     # базу не прочитать — ничего не меняем, оставляем как было
    best = (0.53, None)
    for c in (0.53, 0.55, 0.57, 0.60, 0.63):
        xs = [(o - 1) if ok else -1.0 for p_, o, ok in rows if p_ >= c]
        if len(xs) < 150:
            continue
        m = sum(xs) / len(xs)
        se = (max(0.0, sum(x * x for x in xs) / len(xs) - m * m) / len(xs)) ** 0.5
        if best[1] is None or m - se > best[1][0] - best[1][1]:
            best = (c, (m, se, len(xs)))
    if best[0] != COIN:
        notes.append(f"порог шанса для ставок на сет: {COIN:.0%} → {best[0]:.0%}"
                     + (f" (там ROI {best[1][0]:+.0%} на {best[1][2]} ст.)" if best[1] else " (данных мало — по умолчанию)"))
        COIN = best[0]
    AUTO["coin"] = best
    # строгий отбор: номера сетов и лиги, где ставки по сетам уверенно в минусе (даже с поправкой на удачу),
    # больше не красим в 🟡/🟢 — только ⚫. Пересчитывается каждый час: выйдут в плюс — вернутся сами.
    def _bad(groups, nmin):
        out = {}
        for g, xs in groups.items():
            if len(xs) < nmin:
                continue
            m = sum(xs) / len(xs)
            se = (max(0.0, sum(x * x for x in xs) / len(xs) - m * m) / len(xs)) ** 0.5
            if m + se < 0:
                out[g] = (m, len(xs))
        return out
    try:
        bys = {}
        for lb, o, ok in db.execute("SELECT label, odd, ok FROM dec_log WHERE odd IS NOT NULL AND label LIKE '%сет%' "
                                    "AND label NOT LIKE '%тотал%' ORDER BY ts DESC LIMIT 4000").fetchall():
            mm = re.match(r"\s*(\d)-й сет", lb or "")
            if mm:
                bys.setdefault(int(mm.group(1)), []).append((o - 1) if ok else -1.0)
        byl = {}
        for lg, o, ok in db.execute("SELECT lg, odd, ok FROM lad_dec WHERE odd IS NOT NULL AND ok IS NOT NULL "
                                    "ORDER BY ts DESC LIMIT 6000").fetchall():
            byl.setdefault(league_family(lg) or lg, []).append((o - 1) if ok else -1.0)
        bad_s, bad_l = _bad(bys, 100), _bad(byl, 100)
    except sqlite3.Error:
        bad_s, bad_l = AUTO.get("bad_sets", {}), AUTO.get("bad_lg", {})
    if TT_STRICT:
        if set(bad_s) != set(AUTO.get("bad_sets", {})):
            notes.append("сеты в минусе — только ⚫: " + (", ".join(f"{k}-й ({v[0]:+.0%} на {v[1]})" for k, v in sorted(bad_s.items())) or "нет"))
        if set(bad_l) != set(AUTO.get("bad_lg", {})):
            notes.append("лиги в минусе — только ⚫: " + (", ".join(f"{k} ({v[0]:+.0%} на {v[1]})" for k, v in sorted(bad_l.items())) or "нет"))
    AUTO["bad_sets"], AUTO["bad_lg"] = bad_s, bad_l
    # 🔄 «наоборот»: где наш выбор на сет проигрывает, а противоположная сторона по кэфу Фонбета в плюсе
    flips = {}
    try:
        seg = {}
        for lg, seq, k, pf, pk in db.execute(
                "SELECT h.league, h.seq, p.stage, p.pf, p.pk FROM tt_hist h JOIN tt_pred p ON p.id = h.id AND p.kind = 'set' "
                "WHERE p.pf IS NOT NULL AND p.pk > 0.05 AND p.pk < 0.95 ORDER BY h.ts DESC LIMIT 20000").fetchall():
            k = int(k)
            if not seq or len(seq) < k or abs(pf - 0.5) < 0.03:
                continue
            ours = "1" if pf >= 0.5 else "2"
            q_other = (1 - pk) if ours == "1" else pk          # шанс Фонбета на противоположную сторону
            odd_o = 1 / (q_other * COMBO_MARGIN)
            r_o = (odd_o - 1) if seq[k - 1] != ours else -1.0
            fam = league_family(league_key(lg)) or league_key(lg)
            for g in ((k, fam), (k, "все лиги")):
                seg.setdefault(g, []).append(r_o)
        AUTO["flip_seen"] = {g for g, xs in seg.items() if len(xs) >= FLIP_MIN}
        for g, xs in seg.items():
            if len(xs) < FLIP_MIN:
                continue
            m = sum(xs) / len(xs)
            se = (max(0.0, sum(x * x for x in xs) / len(xs) - m * m) / len(xs)) ** 0.5
            if m - 2 * se > 0:
                flips[g] = (m, len(xs))
    except sqlite3.Error:
        flips = AUTO.get("flip", {})
    if FLIP_ON and set(flips) != set(AUTO.get("flip", {})):
        notes.append("🔄 «наоборот» (наш выбор там проигрывает, противоположный в плюсе): "
                     + (", ".join(f"{k}-й сет · {g} ({v[0]:+.0%} на {v[1]})" for (k, g), v in sorted(flips.items())) or "нет"))
    AUTO["flip"] = flips
    try:
        had, prev_ok = "settot" in AUTO, bool((AUTO.get("settot") or {}).get("ok"))
        st = settot_fit(db)
        if st is None:
            raise RuntimeError("база недоступна")
        settot_live_cal(db, st)
        AUTO["settot"] = st
        if had and bool(st.get("ok")) != prev_ok and st["n"] >= SETTOT_MIN:
            notes.append(f"тотал очков сета: обучение {'включено' if st.get('ok') else 'выключено'} ({st['n']} сетов)")
    except Exception as e:
        LOG.append(f"⚠️ обучение тотала сета: {e} {err_where(e)}")
    # страховка: итог против рынка на последних 600 проверенных прогнозах сета
    try:
        r = db.execute("SELECT pk, pf, y FROM tt_pred WHERE kind IN ('set','next') AND y IS NOT NULL AND pk IS NOT NULL "
                       "AND pf IS NOT NULL ORDER BY ts DESC LIMIT 600").fetchall()
    except sqlite3.Error:
        r = []
    if len(r) >= 300:
        bk = sum((pk - y) ** 2 for pk, _, y in r) / len(r)
        bf = sum((pf - y) ** 2 for _, pf, y in r) / len(r)
        mo = bf > bk + 0.004
        if mo != AUTO["market_only"]:
            notes.append("❗ прогноз стал хуже рынка — опираюсь на рынок, пока обучение не догонит" if mo
                         else "✅ прогноз снова не хуже рынка — свой расчёт включён обратно")
        AUTO["market_only"] = mo
        AUTO["brier"] = (bk, bf, len(r))
    AUTO["ts"] = time.time()
    if notes:
        AUTO["notes"] = (AUTO["notes"] + [f"{datetime.now():%d.%m %H:%M} {x}" for x in notes])[-10:]
    return notes


def auto_report(tt):
    """Самопроверка: данные, ошибки, точность, калибровка, что помогает, что сам поменял."""
    db, out = tt.db, ["🛠 АВТОПИЛОТ 🏓 · самопроверка"]
    day = time.time() - 86400
    try:
        n24 = db.execute("SELECT COUNT(*), COALESCE(SUM((pf >= 0.5) = (y = 1)), 0) FROM tt_pred WHERE kind IN ('set','next') "
                         "AND y IS NOT NULL AND ts >= ?", (day,)).fetchone()
        out.append(f"Данные: матчей в базе {tt.hist.n}; проверено прогнозов на сет за сутки {n24[0]}"
                   + (f", угадано {n24[1] / n24[0]:.0%}" if n24[0] else ""))
    except sqlite3.Error:
        pass
    errs = sorted(((v[0], v[1]) for v in ERRJ.values() if v[3] >= day), reverse=True)[:3]
    out.append("Ошибки за сутки: " + ("нет ✅" if not errs else " · ".join(f"{n}× {m[6:80]}" for n, m in errs)))
    b = AUTO.get("brier")
    if b:
        out.append(f"Точность (ошибка, меньше — лучше): рынок {b[0]:.3f} · наш итог {b[1]:.3f} на {b[2]} прогнозах → "
                   + ("опираюсь на рынок ❗" if AUTO["market_only"] else "наш расчёт не хуже рынка ✅" if b[1] <= b[0] + 0.001
                      else "чуть хуже рынка, слежу"))
    try:
        rows = db.execute("SELECT pf, y FROM tt_pred WHERE kind IN ('set','next') AND y IS NOT NULL AND pf IS NOT NULL "
                          "ORDER BY ts DESC LIMIT 1500").fetchall()
        cal = []
        for lo, hi in ((0.53, 0.6), (0.6, 0.7), (0.7, 1.01)):
            bk = [((pf >= 0.5) == (y == 1), max(pf, 1 - pf)) for pf, y in rows if lo <= max(pf, 1 - pf) < hi]
            if len(bk) >= 30:
                act = sum(x for x, _ in bk) / len(bk)
                exp = sum(p_ for _, p_ in bk) / len(bk)
                cal.append(f"{lo:.0%}–{min(hi, 1):.0%}: обещал {exp:.0%}, сбылось {act:.0%}"
                           + (" ❗ самоуверен" if act < exp - 0.05 else ""))
        if cal:
            out.append("Калибровка: " + " · ".join(cal))
    except sqlite3.Error:
        pass
    w = tt.learn.w.get("set") or tt.learn.w.get("next")
    if w and len(w) >= 13:
        say = lambda v: "помогает" if v > 0.08 else "мешает (вес отрицательный)" if v < -0.08 else "не влияет"
        out.append(f"Что помогает (веса самообучения): своя модель {w[1]:+.2f} · рынок {w[2]:+.2f} · "
                   f"лесенка лиги {say(w[10])} ({w[10]:+.2f}) · лесенки игроков {say(w[11])} ({w[11]:+.2f}) · "
                   f"очные {say(w[12])} ({w[12]:+.2f})"
                   + (f" · свой рейтинг игроков {say(w[13])} ({w[13]:+.2f})" if len(w) >= 14 else ""))
    c = AUTO.get("coin")
    if c:
        out.append(f"Порог шанса для ставок на сет: {COIN:.0%}"
                   + (f" (ROI {c[1][0]:+.0%} ± {c[1][1]:.0%} на {c[1][2]} ст.)" if c[1] else " (данных мало)"))
    ms = mkt_stats(db)
    sets = [(k, v) for k, v in sorted(ms.items()) if k.startswith("сет ")]
    if sets:
        out.append("Сеты (кэф от 1.30 и value): " + " · ".join(
            f"{'▶️ идущий' if k == 'сет идёт' else k[4:] + '-й'} {v[0]} ст. ROI {v[2]:+.0%}" for k, v in sets))
    if AUTO["feed_resets"]:
        out.append(f"Связь с Фонбетом восстанавливал сам: {AUTO['feed_resets']} раз")
    if AUTO.get("bad_sets") or AUTO.get("bad_lg"):
        out.append("Строгий отбор (только ⚫): " + ", ".join(
            [f"{k}-й сет {v[0]:+.0%} ({v[1]})" for k, v in sorted(AUTO.get("bad_sets", {}).items())]
            + [f"{k} {v[0]:+.0%} ({v[1]})" for k, v in sorted(AUTO.get("bad_lg", {}).items())]))
    if AUTO.get("flip"):
        out.append("🔄 Наоборот: " + ", ".join(f"{k}-й сет · {g} {v[0]:+.0%} ({v[1]})" for (k, g), v in sorted(AUTO["flip"].items())))
    try:
        out.append(tt.rating.report(tt.learn))
    except Exception as e:
        out.append(f"📈 рейтинг: ошибка отчёта {e!r}"[:120])
    sr = tt.learn.stage_report() if hasattr(tt.learn, "stage_report") else ""
    if sr:
        out.append(sr)
    out.append(settot_report())
    out.append("Сам поменял: " + ("; ".join(AUTO["notes"][-4:]) if AUTO["notes"] else "пока ничего — всё в норме"))
    return "\n".join(out)


def auto_step(tt, tg):
    """Вызывается из главного цикла: раз в час подстройка, раз в 6 часов — отчёт в чат настольного тенниса."""
    if not tt or time.time() - AUTO["ts"] < AUTO_EVERY:
        return
    first = AUTO["ts"] == 0
    notes = auto_tune(tt)
    if first:
        # после перезапуска/обновления: параметры просто восстанавливаются из базы — не шумим в чат,
        # а отчёт придёт через 6 часов, а не сразу после каждого обновления
        AUTO["notes"] = [x for x in AUTO["notes"] if "порог шанса" not in x and "только ⚫" not in x]
        AUTO["rep_ts"] = AUTO["rep_ts"] or time.time()
        notes = [x for x in notes if "порог шанса" not in x and "только ⚫" not in x]
    if notes:
        tg.send("🛠 АВТОПИЛОТ 🏓: " + "; ".join(notes), route="tt")
    if time.time() - AUTO["rep_ts"] >= AUTO_REPORT:
        AUTO["rep_ts"] = time.time()
        tg.send(auto_report(tt), route="tt")


def daily_send(cfg, tg, scanners):
    """Раз в сутки, в DAILY_HOUR, — сводка по каждому виду спорта в его бота/группу."""
    today = datetime.now().strftime("%Y-%m-%d")
    if datetime.now().hour < DAILY_HOUR or cfg.get("daily_sent") == today:
        return
    cfg["daily_sent"] = today
    save_cfg(cfg)
    for route, db in scanners:
        if not dec_log_rows(db, time.time() - 86400):
            continue
        mk = mkt_lines(db)
        tg.send(f"📊 {ROUTE_NAMES.get(route, route)} · СВОДКА ЗА СУТКИ\n" + "\n".join(daily_lines(db) + streak_lines(db)
                                                                                 + ([mk] if mk else [])),
                route=route)


DEC_CAL_MIN = 40         # поправка на точность включается, когда похожих (±5 п.п.) сыгравших решений набралось столько


def dec_calib(db, p):
    """Как на деле сбываются решения этого вида спорта с таким шансом — и поправка, только вниз
    (если «70%» сбываются в 60%, считаем ближе к 60%; смелее практики не делаем)."""
    if db is None or p is None or DEC_CLASSIC:
        return p
    try:
        n, w = db.execute("SELECT COUNT(*), COALESCE(SUM(ok), 0) FROM dec_log WHERE p BETWEEN ? AND ?",
                          (p - 0.05, p + 0.05)).fetchone()
    except sqlite3.Error:
        return p
    if not n or n < DEC_CAL_MIN:
        return p
    return min(p, (w + 30 * p) / (n + 30))


DEC_ONCE = ("match", "m3", "tot", "h2", "h215")   # рынки на весь матч: решение по ним — один раз за матч


def dec_once(tr, cands):
    """По исходу матча и тоталу — одно решение на матч. Иначе сначала «матч — А», потом «матч — Б»,
    и одно из двух гарантированно не зайдёт."""
    done = {d["key"][0] for d in (tr or {}).get("dec", []) if d and d.get("lvl") != "ПРОПУСК"}
    return [c for c in cands if not (c and c[3][0] in DEC_ONCE and c[3][0] in done)]


def calib_cands(db, cands):
    """Кандидаты в решение — с поправкой на реальную точность; исходный шанс идёт 6-м полем (для подписи)."""
    out = []
    for c in cands:
        if not c or c[1] is None:
            out.append(c)
            continue
        out.append((c[0], dec_calib(db, c[1]), c[2], c[3], c[4] if len(c) > 4 else None, c[1]))
    return out


def dec_roi_add(db, rule, d, ok):
    """Условная ставка 1 на каждое БРАТЬ/ОСТОРОЖНО — сравниваем правила не по % угаданного, а по деньгам:
    правило «по выгоде» берёт кэфы повыше, угадывает реже, но должно платить больше."""
    if ok is None or d["lvl"] == "ПРОПУСК" or not d.get("odd"):
        return
    db.execute("CREATE TABLE IF NOT EXISTS dec_roi(rule TEXT PRIMARY KEY, n INT, ok INT, profit REAL)")
    pr = (d["odd"] - 1) if ok else -1.0
    db.execute("INSERT INTO dec_roi VALUES(?,1,?,?) ON CONFLICT(rule) DO UPDATE SET n=n+1, ok=ok+excluded.ok,"
               " profit=profit+excluded.profit", (rule, int(ok), pr))


def dec_roi_get(db):
    try:
        return {r: (n, ok, pf) for r, n, ok, pf in db.execute("SELECT rule, n, ok, profit FROM dec_roi")}
    except sqlite3.Error:
        return {}


def dec_rule_refresh(db):
    """Само выбирает правило для заголовка: то, что на дистанции дало больший ROI."""
    global DEC_RULE
    st = dec_roi_get(db)
    a, b = st.get("ev"), st.get("p")
    if not a or not b or min(a[0], b[0]) < DEC_RULE_MIN:
        return
    roi_ev, roi_p = a[2] / a[0], b[2] / b[0]
    new = "p" if roi_p > roi_ev + 0.03 else "ev" if roi_ev > roi_p + 0.03 else DEC_RULE
    if new != DEC_RULE:
        msg = f"Решения: теперь правило «{DEC_RULE_NAME[new]}» (ROI {roi_p:+.1%} против {roi_ev:+.1%})"
        LOG.append(f"{datetime.now():%H:%M} {msg}")
        print(msg, flush=True)
        DEC_RULE = new


MKT_WIN, MKT_MIN, MKT_ROI = 150, 50, -0.05   # рынок в минусе (последние 80 подходящих, от 30) — решения по нему молча
_MKT_CACHE = {}


def mkt_type(label):
    l = label.lower()
    if re.fullmatch(r"сет (\d|идёт)", l):         # уже готовое имя рынка
        return l
    if SET_BY_NO:                                # настольный теннис: каждый номер сета — свой рынок
        if "(идёт)" in l and "сет" in l:
            return "сет идёт"
        m = re.search(r"(\d)-й сет", l)
        if m and "тотал" not in l:
            return f"сет {m.group(1)}"
    if l.startswith("🐶") and "тотал" not in l:
        return "андердог"
    if "тотал" in l or "больше" in l or "меньше" in l:
        return "тотал"
    for w in ("сет", "период", "тайм"):
        if w in l:
            return w
    return "исход"


SET_BY_NO = True    # 2-й, 3-й, 4-й… сет считаются отдельно: по вашей базе они ведут себя по-разному


def mkt_stats(db):
    """По каждому типу рынка: сколько подходящих ставок (кэф от 1.60 и value) и ROI на ставку 1.
    Считаем и по ⚪ — чтобы рынок, отключённый за минус, мог сам вернуться, если начнёт заходить."""
    c = _MKT_CACHE.get(id(db))
    if c and time.time() - c[0] < 600:
        return c[1]
    res = {}
    try:
        rows = db.execute("SELECT label, p, odd, ok FROM dec_log WHERE odd IS NOT NULL ORDER BY ts DESC LIMIT 5000").fetchall()
    except sqlite3.Error:
        rows = []
    for label, p, odd, ok in rows:
        if not qual(p, odd, label):
            continue
        x = (odd - 1) if ok else -1.0
        mt = mkt_type(label)
        for key in ((mt, "сет") if mt.startswith("сет ") else (mt,)):   # и общий «сет» — для VALUE
            r = res.setdefault(key, [0, 0, 0.0, 0.0])
            if r[0] >= MKT_WIN:
                continue
            r[0] += 1
            r[1] += ok
            r[2] += x
            r[3] += x * x
    out = {}
    for k, (n, w, pf, sq) in res.items():
        if n:
            m = pf / n
            se = (max(0.0, sq / n - m * m) / n) ** 0.5
            out[k] = (n, w / n, m, se)
    out = {k: v for k, v in out.items()}
    _MKT_CACHE[id(db)] = (time.time(), out)
    return out


MKT_PROVE = True      # рынок молчит, пока сам не докажет плюс: от 30 подходящих ставок и ROI выше нуля


def mkt_muted(db, label):
    st = mkt_stats(db).get(mkt_type(label))
    if MKT_PROVE:
        if st and st[0] >= MKT_MIN and st[2] - st[3] > 0:     # плюс больше погрешности, а не случайный
            return None
        return st or (0, 0, 0, 0)
    return st if st and st[0] >= MKT_MIN and st[2] <= MKT_ROI else None


def decide(cands, risky=False, db=None):
    """Одно решение на сообщение. Считаем двумя правилами сразу: «по выгоде кэфа» и «только по вероятности».
    В заголовок идёт то, что на дистанции зарабатывает больше; второе пишется молча для сравнения.
    cands: [(подпись, вероятность, исходов 2/3, ключ для проверки[, кэф Фонбета на этот выбор])]."""
    other = "p" if DEC_RULE == "ev" else "ev"
    d = _dec_one(cands, risky, DEC_RULE)
    if d:
        d["alt"] = _dec_one(cands, risky, other)
        if db is not None and d["lvl"] != "ПРОПУСК" and not DEC_CLASSIC:
            st = mkt_muted(db, d["label"])
            if st and st[0] >= MKT_MIN and st[2] <= MKT_ROI:
                d["lvl"], d["why"] = "ПРОПУСК", (f"рынок «{mkt_type(d['label'])}» в минусе: {st[0]} ст., "
                                                  f"ROI {st[2]:+.0%}")
            elif st:
                d["lvl"], d["why"] = "ОСТОРОЖНО", (f"кэф выгодный, но рынок «{mkt_type(d['label'])}» ещё не доказал плюс "
                                                    f"({st[0]} ст., ROI {st[2]:+.0%}) — 50/50")
            elif not d.get("risky"):
                d["lvl"], d["why"] = "БРАТЬ", (f"кэф выгодный и рынок «{mkt_type(d['label'])}» в плюсе на дистанции")
    return d


LAD_MIN, LAD_DEPTH = 30, 3     # от скольких ставок лесенка влияет на цвет; сколько прошлых сетов смотрим


def lad_pat(winners, k, side):
    """Ход прошлых сетов глазами того, на кого ставим: В — он взял сет, П — проиграл (последние LAD_DEPTH)."""
    prior = [winners.get(j) for j in range(1, k)]
    if any(w is None for w in prior):
        return None
    return "".join("В" if w == side else "П" for w in prior[-LAD_DEPTH:]) or "—"


def lad_log(db, d, winners, ok):
    key = tuple(d.get("key") or ())
    if d.get("lg") is None or len(key) < 3 or key[0] != "set":
        return
    pat = lad_pat(winners, key[1], key[2])
    if pat is None:
        return
    lad_table(db)
    db.execute("INSERT INTO lad_dec(ts, lg, setno, live, pat, p, odd, ok, fam, agree) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (time.time(), d["lg"], key[1], int("live" in key), pat, d["p"], d.get("odd"), int(ok),
                league_family(d["lg"]), d.get("agree")))


def lad_table(db):
    db.execute("CREATE TABLE IF NOT EXISTS lad_dec(ts REAL, lg TEXT, setno INT, live INT, pat TEXT, p REAL, odd REAL, ok INT)")
    for col in ("fam TEXT DEFAULT ''", "agree INT"):
        try:
            db.execute(f"ALTER TABLE lad_dec ADD COLUMN {col}")
        except sqlite3.Error:
            pass


def agree_bucket(a):
    return "за" if a >= 2 else "скорее за" if a == 1 else "против" if a <= -1 else "нейтрально"


def agree_stats(db, a):
    """Как заходили ставки, когда лесенки (лига, игроки, очные) были так же за/против выбора."""
    lad_table(db)
    lo, hi = {"за": (2, 9), "скорее за": (1, 1), "против": (-9, -1), "нейтрально": (0, 0)}[agree_bucket(a)]
    rows = db.execute("SELECT odd, ok FROM lad_dec WHERE agree BETWEEN ? AND ? AND odd IS NOT NULL "
                      "ORDER BY ts DESC LIMIT 400", (lo, hi)).fetchall()
    if not rows:
        return None
    xs = [(o - 1) if ok else -1.0 for o, ok in rows]
    return len(xs), sum(ok for _, ok in rows) / len(xs), sum(xs) / len(xs)


def lad_stats(db, lg, pat, live):
    """По этой лесенке: сначала в этой лиге, если ставок мало — по всем лигам. (n, зашло, ROI, погрешность, где)."""
    try:
        fam = league_family(lg)
        lv = [(f"«{lg}»", "lg=? AND", (lg,))] + ([(f"«{fam}»", "fam=? AND", (fam,))] if fam else []) + [("все лиги", "", ())]
        for where, q, a in lv:
            rows = db.execute(f"SELECT odd, ok FROM lad_dec WHERE {q} pat=? AND live=? AND odd IS NOT NULL "
                              "ORDER BY ts DESC LIMIT 300", a + (pat, int(live))).fetchall()
            if len(rows) >= LAD_MIN or not q:
                if not rows:
                    return None
                xs = [(o - 1) if ok else -1.0 for o, ok in rows]
                n = len(xs)
                m = sum(xs) / n
                se = (max(0.0, sum(x * x for x in xs) / n - m * m) / n) ** 0.5
                return n, sum(ok for _, ok in rows) / n, m, se, where
    except sqlite3.Error:
        return None


def lad_gate(db, d, done, lg):
    """Цвет ставки на сет по истории таких же лесенок: в минусе — ⚫, плюс доказан — пометка."""
    key = tuple(d.get("key") or ())
    if len(key) < 3 or key[0] != "set" or key[1] - 1 > len(done):
        return
    pat = lad_pat({j: (1 if a > b else 2) for j, (a, b) in enumerate(done, start=1)}, key[1], key[2])
    st = pat and lad_stats(db, lg, pat, "live" in key)
    if not st or st[0] < LAD_MIN:
        return
    n, hit, roi, se, where = st
    if roi <= MKT_ROI and d["lvl"] != "ПРОПУСК":
        d["lvl"], d["why"] = "ПРОПУСК", f"лесенка {pat} ({where}) в минусе: {n} ст., ROI {roi:+.0%}"
        d["lad"] = f"🪜 {pat}: минус {roi:+.0%} ({n})"
    elif roi - se > 0:
        d["lad"] = f"🪜 {pat}: плюс {roi:+.0%} ({n})"
    else:
        d["lad"] = f"🪜 {pat}: {roi:+.0%} ({n})"


def lad_report(db):
    try:
        lad_table(db)
        rows = db.execute("SELECT live, pat, odd, ok FROM lad_dec WHERE odd IS NOT NULL").fetchall()
    except sqlite3.Error:
        rows = []
    if not rows:
        return "Лесенки по ставкам: пока пусто — копится с каждого сыгравшего решения на сет."
    g = {}
    for live, pat, odd, ok in rows:
        g.setdefault((live, pat), []).append((odd - 1) if ok else -1.0)
    out = ["Лесенки по ставкам (В — наш игрок взял прошлый сет, П — проиграл; последние сеты слева направо):"]
    for b, a_ in (("за", 2), ("скорее за", 1), ("нейтрально", 0), ("против", -1)):
        st = agree_stats(db, a_)
        if st:
            out.append(f"  когда лесенки {b}: {st[0]} ст., зашло {st[1]:.0%}, ROI {st[2]:+.0%}" + ("  (мало)" if st[0] < LAD_MIN else ""))
    for (live, pat), xs in sorted(g.items(), key=lambda kv: -len(kv[1]))[:14]:
        n = len(xs)
        m = sum(xs) / n
        out.append(f"  {'▶️ идущий' if live else 'следующий'} после {pat}: {n} ст., "
                   f"зашло {sum(1 for x in xs if x > 0) / n:.0%}, ROI {m:+.0%}" + ("  (мало)" if n < LAD_MIN else ""))
    return "\n".join(out)


TT_TOTAL_CHAT = False   # тотал очков в настольном теннисе: в чат не шлём, считаем и учимся молча
COIN = 0.53     # ниже — это монетка: такую «ставку» не показываем и итог по ней не шлём


def dec_ident(key):
    """Одна ставка на рынок в матче: тотал — один (линия меняется — берём последнюю), сет N — один
    (ставка по ходу сета заменяет прогноз из перерыва — в итоге одна строка, без противоречий)."""
    key = tuple(key or ())
    if not key:
        return key
    return key[:2] if len(key) > 1 and isinstance(key[1], int) else key[:1]


def dec_merge(old, new):
    nk = {dec_ident(x["key"]) for x in new}
    return [x for x in old if dec_ident(x.get("key")) not in nk] + list(new)


QUIET_SKIP = False     # ⚪ ПРОПУСК не шлём в Telegram: считаем и учимся молча


def is_quiet(dec):
    return QUIET_SKIP and (not dec or dec.get("lvl") == "ПРОПУСК")


def act_dl(dl):
    """Строки итогов без ⚪ ПРОПУСК (они считаются в статистике, но в чат не идут)."""
    return [x for x in dl if not (QUIET_SKIP and "⚪" in x.split("→")[0])]


def dec_head(d):
    if not d:
        return ""
    odd = f" @ {d['odd']}" if d.get("odd") else ""
    ev = f", EV {d['ev']:+.0f}%" if d.get("ev") is not None else ""
    raw = d.get("raw")
    rp = None if raw is None else (raw if d["p"] < 0.5 else max(raw, 1 - raw))
    if rp is not None and abs(rp - d["p"]) >= 0.02:
        ev += f"; без поправки на точность {pct(rp)}"
    if d["lvl"] != "ПРОПУСК" and d["label"].startswith("🐶"):
        lab = d["label"][2:].strip()
        if "тотал" in lab:
            return (f"{DEC_ICON[d['lvl']]} · ↔️ ПРОТИВ РЫНКА: {lab}{odd} ({pct(d['p'])}{ev})"
                    + (f" · {d['why']}" if d.get("why") else ""))
        what, _, name = lab.rpartition(" — ")
        return (f"{DEC_ICON[d['lvl']]} · 🐶 АНДЕРДОГ — ставка на {name}{odd} ({what}, {pct(d['p'])}{ev})"
                + (f" · {d['why']}" if d.get("why") else ""))
    if d["lvl"] == "ПРОПУСК":
        return (f"⚫ РИСК — {d.get('why') or 'явного перевеса нет'} (лучшее: {d['label']} {pct(d['p'])}{odd})")
    return f"{DEC_ICON[d['lvl']]}: {d['label']}{odd} ({pct(d['p'])}{ev})" + (f" · {d['why']}" if d.get("why") else "")


def dec_resolve(d, f):
    """Зашло ли решение по уже известным фактам: True/False, None — не сыграло, "wait" — ещё рано."""
    k, fin = d["key"], f.get("final")
    wait = None if fin else "wait"
    t = k[0]
    if t == "set":
        v = (f.get("set") or {}).get(k[1])
        return (v == k[2]) if v else wait
    if t in ("per3", "p15"):
        v = (f.get("per") or {}).get(k[1])
        if not v:
            return wait
        return res3(v[0] - v[1]) == k[2] if t == "per3" else (v[0] + v[1] >= 2) == k[2]
    if t in ("h2", "h215"):
        v = f.get("h2")
        if not v:
            return wait
        return res3(v[0] - v[1]) == k[1] if t == "h2" else (v[0] + v[1] >= 2) == k[1]
    if t in ("m3", "match"):
        v = f.get(t)
        return (v == k[1]) if v is not None else wait
    if t == "tot":
        v = f.get("tot")
        return ((v > k[1]) == (k[2] == "ТБ")) if v is not None else wait
    if t == "goal10":
        v = f.get("goal10")
        return v if v is not None else wait
    return wait


def dec_report(db, tr, facts, title="Решение"):
    """Строки «Решение: 🟢 БРАТЬ — … → ✅» по всем решениям, исход которых уже известен."""
    out, keep = [], []
    for d in tr.get("dec", []):
        ok = dec_resolve(d, facts)
        if ok == "wait":
            keep.append(d)
            continue
        res = "➖ не сыграло" if ok is None else ("✅ зашло" if ok else "❌ не зашло")
        odd = f" @ {d['odd']}" if d.get("odd") else ""
        out.append(f"{title}: {DEC_ICON[d['lvl']]}: {d['label']}{odd} ({pct(d['p'])}) → {res}")
        if ok is not None:
            src_stat(db, "Решение " + d["lvl"], ok)
            dec_roi_add(db, d.get("rule", "ev"), d, ok)
            dec_log_add(db, d, ok)
            if facts.get("set"):
                lad_log(db, d, facts["set"], ok)
            alt = d.get("alt")
            if alt:
                ok2 = dec_resolve(alt, facts)
                if ok2 not in (None, "wait"):
                    dec_roi_add(db, alt.get("rule", "p"), alt, ok2)
    tr["dec"] = keep
    dec_rule_refresh(db)
    return out


def dec_summary(db):
    acc = [(lv, *src_acc(db, "Решение " + lv)) for lv in ("БРАТЬ", "ОСТОРОЖНО", "ПРОПУСК")]
    acc = [f"{DEC_ICON[lv]} {a:.0%} ({n})" for lv, a, n in acc if a is not None and n >= 5]
    out = ["Точность решений за всё время: " + " · ".join(acc)] if acc else []
    # главное — не % угаданного, а деньги: ставка 1 на каждое решение по кэфу Фонбета
    rows = dec_log_rows(db)
    roi = []
    for lv in ("БРАТЬ", "ОСТОРОЖНО", "ПРОПУСК"):
        r = [x for x in rows if x[1] == lv and x[3]]
        if len(r) >= 5:
            pf = sum((x[3] - 1) if x[4] else -1 for x in r)
            avg = sum(x[3] for x in r) / len(r)
            roi.append(f"{DEC_ICON[lv]} {len(r)} ст., ср. кэф {avg:.2f}, ROI {pf / len(r):+.0%}")
    if roi:
        out.append("Если ставить 1 на каждое: " + " · ".join(roi))
    st = dec_roi_get(db)
    parts = [f"{DEC_RULE_NAME[r]}{' ◀' if r == DEC_RULE else ''}: {st[r][0]} ст., угадано {st[r][1] / st[r][0]:.0%}, "
             f"ROI {st[r][2] / st[r][0]:+.1%}" for r in ("ev", "p") if r in st and st[r][0] >= 5]
    if parts:
        out.append("Правила (🟢+🟡, ставка 1): " + " · ".join(parts))
    mk = mkt_lines(db)
    if mk:
        out.append(mk)
    return out


def mkt_lines(db):
    ms = mkt_stats(db)
    st = [(k, v[:3]) for k, v in sorted(ms.items()) if v[0] >= 5
          and not (k == "сет" and any(x.startswith("сет ") for x in ms))]
    if not st:
        return ""
    return f"Рынки ({qual_name()}, ставка 1): " + " · ".join(
        f"{k} {n} ст., ROI {r:+.0%}" + ((" ✅ в плюсе — присылаю" if not mkt_muted(db, k if k != "андердог" else "🐶 x") else
                                        " ⏳ молчит: копит данные" if n < MKT_MIN else
                                        " ⛔ молчит: минус" if r <= 0 else " ⏳ молчит: плюс пока в пределах случайности")
                                       if MKT_PROVE else
                                       (" ⛔ отключён" if n >= MKT_MIN and r <= MKT_ROI else " (мало)" if n < MKT_MIN else "")) for k, (n, a, r) in st)


def sets_summary(tr, word, t1, t2, score):
    """Строки итога матча по сетам/периодам: каждый прогноз — прошёл или нет, и какие сеты не понадобились."""
    out = []
    if tr.get("n"):
        out.append(f"{word.capitalize()}ы: угадано {tr['ok']} из {tr['n']}")
    out += tr.get("log", [])
    left = tr.get("sets") or {}
    for k in sorted(left):
        w = left[k]
        fav, pf = (t1, w) if w >= 0.5 else (t2, 1 - w)
        out.append(f"➖ {k}-й {word}: прогноз {fav} {pct(pf)} — не понадобился"
                   + (f" (матч закончился {score})" if score else ""))
    if not tr.get("n") and not left:
        out.append(f"По {word}ам прогнозов не было (сканер подключился к матчу поздно)")
    return out


def pick3(p3, names):
    """Самый вероятный из трёх исходов: (индекс, имя)."""
    i = max(range(3), key=lambda k: p3[k])
    return i, names[i]


def res3(d):
    return 0 if d > 0 else 1 if d == 0 else 2


def p_over_line(line, cur, lam):
    """Шанс, что итоговый тотал (уже забито cur + ещё Пуассон(lam)) будет больше line."""
    try:
        L = float(line)
    except (TypeError, ValueError):
        return None
    return p_at_least(int(math.floor(L - cur)) + 1, lam)


def tn_set_dist(g1, g2, q):
    """Остаток сета в большом теннисе с геймов g1:g2: {(взял_первый, геймов_в_сете): вероятность}.
    Гейм первый берёт с вер. q; при 6:6 — тай-брейк (тоже q)."""
    memo = {}

    def rec(x, y):
        if (x >= 6 and x - y >= 2) or x >= 7:
            return {(True, x + y): 1.0}
        if (y >= 6 and y - x >= 2) or y >= 7:
            return {(False, x + y): 1.0}
        if x == 6 and y == 6:
            return {(True, 13): q, (False, 13): 1 - q}
        if (x, y) not in memo:
            out = {}
            for k, v in rec(x + 1, y).items():
                out[k] = out.get(k, 0) + q * v
            for k, v in rec(x, y + 1).items():
                out[k] = out.get(k, 0) + (1 - q) * v
            memo[(x, y)] = out
        return memo[(x, y)]
    return rec(g1, g2)


def tn_q_for(sp, g1=0, g2=0):
    """Шанс взять гейм, при котором шанс взять сет (с текущих геймов) = sp."""
    lo, hi = 0.02, 0.98
    for _ in range(25):
        mid = (lo + hi) / 2
        w = sum(v for (a, _), v in tn_set_dist(g1, g2, mid).items() if a)
        lo, hi = (mid, hi) if w < sp else (lo, mid)
    return (lo + hi) / 2


def tn_ahead(a, b, g1, g2, games_done, p_open, p_live, need, live_set):
    """Большой теннис наперёд: шанс каждого следующего сета, матча и распределение тотала геймов."""
    sp0 = tennis_set_p(0, 0, p_open, need)
    q0 = tn_q_for(sp0)
    fresh = tn_set_dist(0, 0, q0)
    if live_set:
        M = lambda x, y: tennis_match_prob(x, y, sp0, need)
        den = M(a + 1, b) - M(a, b + 1)
        c = (p_live - M(a, b + 1)) / den if den > 1e-6 else sp0
        c = min(0.97, max(0.03, c))
        cur = tn_set_dist(g1, g2, tn_q_for(c, g1, g2))
    else:
        cur = fresh
    states = {}
    for (w, g), v in cur.items():
        k = (a + w, b + (not w), games_done + g)
        states[k] = states.get(k, 0) + v
    sets, total, pmatch = {}, {}, 0.0
    setno = a + b + 2
    while states:
        nxt, played, won = {}, 0.0, 0.0
        for (x, y, G), v in states.items():
            if x >= need or y >= need:
                total[G] = total.get(G, 0) + v
                pmatch += v * (x >= need)
                continue
            played += v
            for (w, g), u in fresh.items():
                k = (x + w, y + (not w), G + g)
                nxt[k] = nxt.get(k, 0) + v * u
                won += v * u * w
        if played > 1e-9:
            sets[setno] = (played, won / played)
        states, setno = nxt, setno + 1
    mean = sum(G * v for G, v in total.items())
    return {"sets": sets, "match": pmatch, "total": total, "mean": mean}


class SportScanner:
    """Хоккей и большой теннис: счёт, падение кэфа, прогнозы до начала и в перерывах. Своя база и свой чат."""

    def __init__(self, sport, db, tg):
        self.sport, self.db, self.tg = sport, db, tg
        self.icon = "🏒" if sport == "hockey" else "🎾"
        self.root = "хоккей" if sport == "hockey" else "теннис"
        self.last, self.hist, self.cool, self.fc_sent, self.brk = {}, {}, {}, set(), {}
        self.anchor, self.reg, self.bet_mk, self.gone = {}, {}, set(), {}
        self.track, self.ah_sent, self.snaps, self.p_open = {}, set(), {}, {}
        self.tn_bo5 = set()       # матчи большого тенниса, которые оказались до 3 побед

    # --- хоккей: своя модель (сила команд до матча + время + счёт) ---
    def hk_set_anchor(self, m, pre):
        """Ожидаемые голы хозяев и гостей за 60 минут — запоминаем по линии ДО матча (или в первые минуты)."""
        mid = m["id"]
        if mid in self.anchor:
            return
        row = self.db.execute("SELECT lh, la, src FROM hk_anchor WHERE id=?", (mid,)).fetchone()
        if row:
            self.anchor[mid] = row
            return
        if not (m["p1"] and m["x"] and m["p2"] and m["tline"]):
            return
        minute = 0 if pre else (m["minute"] or 0)
        if not pre and (minute > 5 or m["s1"] + m["s2"] > 0):
            src = "live"               # начали следить уже по ходу матча — опора слабее
        else:
            src = "pre"
        mm = dict(m, minute=minute)
        pr = fb_probs(mm, full=60)
        if not pr:
            return
        k = 60 / max(1.0, 60 - minute)
        lh, la = pr["lam"] * pr["share"] * k, pr["lam"] * (1 - pr["share"]) * k
        self.anchor[mid] = (lh, la, src)
        self.db.execute("INSERT OR REPLACE INTO hk_anchor VALUES(?,?,?,?,?)", (mid, lh, la, src, time.time()))

    def hk_model(self, m):
        a = self.anchor.get(m["id"])
        if not a or m["minute"] is None:
            return None
        lh, la, src = a
        minute = min(60, m["minute"])
        rem = max(0.5, 60 - minute)
        h, w = lh * rem / 60, la * rem / 60
        d = m["s1"] - m["s2"]
        if minute >= 40 and d:                 # 3-й период: проигрывающий давит, ведущий закрывается
            if d < 0:
                h, w = h * 1.12, w * 0.95
            else:
                h, w = h * 0.95, w * 1.12
        if 1 <= abs(d) <= 2:                   # пустые ворота в последние ~3 минуты
            frac = max(0.0, 60 - max(minute, 57)) / rem
            trail, lead = 1 + 1.5 * frac, 1 + 2.5 * frac
            h, w = (h * trail, w * lead) if d < 0 else (h * lead, w * trail)
        return h, w, src

    def hk_value(self, m):
        if not (HOCKEY_VALUE_MIN[0] <= (m["minute"] or 0) <= HOCKEY_VALUE_MIN[1]) or m["stopped"]:
            return
        mod = self.hk_model(m)
        if not mod:
            return
        h, w, src = mod
        out = []
        if m["p1"] and m["x"] and m["p2"]:
            ph, pd, pa = outcome(m["s1"], m["s2"], h, w)
            inv = [1 / m["p1"], 1 / m["x"], 1 / m["p2"]]
            mk = [i / sum(inv) for i in inv]
            out += [("1X2", "П1", "", m["p1"], ph, mk[0]), ("1X2", "X", "", m["x"], pd, mk[1]),
                    ("1X2", "П2", "", m["p2"], pa, mk[2])]
        if m["tline"] and m["tover"] and m["tunder"]:
            try:
                L = float(m["tline"])
            except ValueError:
                L = None
            if L is not None and L % 1 == 0.5:
                need = int(L - (m["s1"] + m["s2"]) + 0.5)
                if need > 0:
                    po = p_at_least(need, h + w)
                    inv = [1 / m["tover"], 1 / m["tunder"]]
                    out += [("Тотал", "ТБ", m["tline"], m["tover"], po, inv[0] / sum(inv)),
                            ("Тотал", "ТМ", m["tline"], m["tunder"], 1 - po, inv[1] / sum(inv))]
        blend = BLEND if src == "pre" else BLEND * 0.6
        for market, sel, line, odd, pmod, pmkt in out:
            if (m["id"], market) in self.bet_mk:
                continue
            if abs(pmod - pmkt) > 0.25:        # слишком большое расхождение — скорее рынок знает то, чего не знает модель
                continue
            p = blend * pmod + (1 - blend) * pmkt
            ev = (p * odd - 1) * 100
            if ev < HOCKEY_EV_MIN or not (VALUE_ODDS[0] <= odd <= VALUE_ODDS[1]):
                continue
            kelly = (p * odd - 1) / (odd - 1) * KELLY_FRAC
            stake = round(BANK * min(MAX_STAKE, max(0.0, kelly)))
            cur = self.db.execute("INSERT OR IGNORE INTO bets VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (time.time(), m["id"], f"{m['t1']} - {m['t2']}", market, sel, line or "",
                                   odd, round(p, 4), round(ev, 1), stake, m["minute"], m["s1"], m["s2"],
                                   odd, None, None, None, None))
            self.bet_mk.add((m["id"], market))
            if not cur.rowcount or self.hk_muted(market):
                continue
            ah, aa, _ = self.anchor[m["id"]]
            self.send(m, "VALUE", f"{sel}{(' ' + line) if line else ''} @ {odd} (осн. время)\n"
                      f"Наша вероятность {pct(p)} · модель {pct(pmod)} · рынок {pct(pmkt)}\n"
                      f"Модель: сила команд до матча (ждали {ah:.1f}:{aa:.1f} за игру) + время + счёт"
                      + ("" if src == "pre" else ", опора по ходу матча — осторожнее") +
                      f"\nEV +{ev:.0f}% · ставка {stake} ({stake / BANK * 100:.1f}% банка) · "
                      f"брать от {round((1 + HOCKEY_EV_MIN / 100) / p, 2)}", (m["id"], "value", market), hot=True)

    def hk_muted(self, market):
        v = self.db.execute("SELECT count(*), sum(pnl), sum(stake) FROM bets WHERE market=? AND result IS NOT NULL",
                            (market,)).fetchone()
        return bool(v and v[0] >= VALUE_MUTE_N and v[2] and v[1] / v[2] * 100 < VALUE_MUTE_ROI)

    def hk_settle(self, mid, m):
        rows = self.db.execute("SELECT rowid, market, sel, line, odd, stake FROM bets WHERE id=? AND result IS NULL",
                               (mid,)).fetchall()
        if not rows:
            return
        f1, f2 = self.reg.get(mid, (m["s1"], m["s2"]))
        for rowid, market, sel, line, odd, stake in rows:
            if market == "1X2":
                win = (sel == "П1" and f1 > f2) or (sel == "X" and f1 == f2) or (sel == "П2" and f1 < f2)
            else:
                win = (f1 + f2 > float(line)) == (sel == "ТБ")
            pnl = stake * (odd - 1) if win else -stake
            self.db.execute("UPDATE bets SET fs1=?, fs2=?, result=?, pnl=? WHERE rowid=?",
                            (f1, f2, "WIN" if win else "LOSE", round(pnl, 2), rowid))
            if not self.hk_muted(market):
                self.tg.send(f"{'✅' if win else '❌'} 🏒 {m['t1']} {f1}:{f2} {m['t2']} (осн. время)\n"
                             f"{sel}{(' ' + line) if line else ''} @ {odd}: {pnl:+.0f}", route="hockey")

    def segments(self, line):
        roots = {i for i, x in line.sports.items() if str(x.get("name", "")).strip().lower() == self.root}
        segs = {i: str(x.get("name", "")) for i, x in line.sports.items() if x.get("parentId") in roots
                and not any(w in str(x.get("name", "")).lower() for w in SKIP_WORDS)}
        if self.sport == "hockey":
            segs = {i: n for i, n in segs.items() if not HOCKEY_SKIP_RE.search(n)}
        if self.sport == "tennis" and TENNIS_ONLY:
            segs = {i: n for i, n in segs.items() if any(w in n.lower() for w in TENNIS_ONLY)
                    and not any(w in n.lower() for w in TENNIS_SKIP)}
        return segs

    def parse(self, e, misc, line, live, league):
        fs = line.factors.get(e["id"], {})
        odd = lambda f: (fs.get(f) or {}).get("v")
        tline = tover = tunder = None
        best = 99
        for fo, fu in TOTAL_PAIRS:
            o, u = fs.get(fo), fs.get(fu)
            if o and u and o.get("v") and u.get("v") and o.get("pt") is not None and abs(o["v"] - 1.9) < best:
                best, tline, tover, tunder = abs(o["v"] - 1.9), str(o["pt"]), o["v"], u["v"]
        comment = str(misc.get("comment", ""))
        inside = re.findall(r"\(([^)]*)\)", comment)
        parts = [(int(a), int(b)) for a, b in SET_RE.findall(inside[0])] if inside else []
        m = {"id": e["id"], "t1": e.get("team1") or "?", "t2": e.get("team2") or "?", "league": league,
             "s1": int(misc.get("score1") or 0), "s2": int(misc.get("score2") or 0), "parts": parts,
             "p1": odd(F_P1), "x": odd(F_X), "p2": odd(F_P2), "tline": tline, "tover": tover, "tunder": tunder,
             "c1": None, "c2": None, "rc": "", "blocked": False, "start": e.get("startTime"), "live": live,
             "stopped": misc.get("timerDirection") == 0, "fin": bool(misc.get("fin")) or "итог" in comment.lower()}
        m["minute"] = (hockey_minute(misc, parts) if live else 0) if self.sport == "hockey" else None
        return m

    def send(self, m, kind, text, key, hot=False, top="", quiet=False):
        if time.time() - self.cool.get(key, 0) < COOLDOWN:
            return
        self.cool[key] = time.time()
        when = f" {m['minute']}'" if m.get("minute") is not None and m["live"] else ""
        head = f"{m['t1']} {m['s1']}:{m['s2']} {m['t2']}"
        if self.sport == "tennis" and m["parts"]:
            head += "  (" + " ".join(f"{a}-{b}" for a, b in m["parts"]) + ")"
        emit(f"{C['c']}{C['B']}[{self.icon} {kind}]{when}{C['x']} {head}\n      {text.splitlines()[0]}")
        r2 = lambda v: round(v, 2) if v else "-"
        odds = f"\nП1 {r2(m['p1'])}" + (f" · X {r2(m['x'])}" if m["x"] else "") + f" · П2 {r2(m['p2'])}" \
            + (f" · ТБ{m['tline']} {m['tover']} / ТМ {m['tunder']}" if m["tline"] else "")
        if kind == "VALUE" and not top:
            top = "🟢 БРАТЬ"
        if kind == "VALUE" and mkt_muted(self.db, "тотал" if text[:2] in ("ТБ", "ТМ") else "исход"):
            quiet = True
        if (not AHEAD_ONLY or kind in ("ПРОГНОЗ", "VALUE")) and not quiet:
            self.tg.send((f"{top}\n" if top else "") + f"{'🔥 ВАЖНО · ' if hot else ''}{self.icon} {kind}{when}\n{head}\n{m['league']}\n{text}{odds}",
                         route=self.sport)
        self.db.execute("INSERT INTO signals VALUES(?,?,?,?,?,?,?,?)",
                        (time.time(), m["id"], kind, "", m.get("minute"), m["s1"], m["s2"], text[:500]))

    # --- прогнозы ---
    def forecast(self, m):
        if self.sport == "hockey":
            if not (m["p1"] and m["p2"]):
                return None
            m["pr"] = fb_probs(m, full=60)
            return fb_forecast_text(m, "", full=60).replace("Исход:", "Исход (осн. время):")
        if not (m["p1"] and m["p2"]):
            return None
        P = (1 / m["p1"]) / (1 / m["p1"] + 1 / m["p2"])
        need = self.tn_need(m)
        a, b = m["s1"], m["s2"]
        sp = tennis_set_p(a, b, P, need)
        top = " · ".join(f"{k} {pct(v)}" for k, v in tennis_scores(a, b, sp, need))
        cur = ""
        if m["live"] and m["parts"] and not m["fin"]:
            g1, g2 = m["parts"][-1]
            cur = f"\nСейчас в сете {g1}:{g2}"
        return (f"Матч: {m['t1']} {pct(P)} · {m['t2']} {pct(1 - P)}{cur}\n"
                f"Каждый следующий сет: {m['t1']} {pct(sp)} · {m['t2']} {pct(1 - sp)}\n"
                f"Вероятный счёт по сетам: {top}\n(до {need} выигранных сетов; расчёт по кэфам Фонбета)")

    def fc(self, m, stage, title):
        if AHEAD_ONLY:
            return          # старые прогнозы (до начала, в перерывах) заменены прогнозом наперёд
        if (m["id"], stage) in self.fc_sent or FORECASTS == "off" or FORECASTS == "hot":
            return
        text = self.forecast(m)
        if not text:
            return
        self.fc_sent.add((m["id"], stage))
        self.send(m, "ПРОГНОЗ", f"{title}\n{text}", (m["id"], "fc", stage))

    # --- прогноз НАПЕРЁД и итог по каждому прогнозу ---
    def tn_need(self, m):
        if m["id"] in self.tn_bo5:
            return 3
        lg = m["league"].lower()
        return 3 if ("шлем" in lg or "slam" in lg or "до 3 побед" in lg) and "жен" not in lg and "wta" not in lg else 2

    def tn_detect_bo5(self, m):
        """Матч до 3 побед узнаём и по ходу: у кого-то 2 сета, а следующий сет уже идёт (или сыграно 4+ сета)."""
        a, b = m["s1"], m["s2"]
        g = m["parts"][a + b] if len(m["parts"]) > a + b else (0, 0)
        if a + b >= 4 or (max(a, b) == 2 and not m["fin"] and sum(g) > 0):
            self.tn_bo5.add(m["id"])

    def ahead(self, m, prev):
        if not AHEAD_ONLY:
            return
        try:
            (self.ahead_hockey if self.sport == "hockey" else self.ahead_tennis)(m, prev)
        except Exception as e:      # прогноз — не повод ронять сканер
            emit(f"{C['y']}⚠️ {self.icon} прогноз наперёд: {e}{C['x']}")

    def ahead_tennis(self, m, prev):
        mid, a, b = m["id"], m["s1"], m["s2"]
        self.tn_detect_bo5(m)
        need = self.tn_need(m)
        tr = self.track.get(mid)
        # итог сета, на который был прогноз
        if prev and tr and a + b > prev["s1"] + prev["s2"]:
            k = a + b
            if k in tr["sets"]:
                w = tr["sets"].pop(k)
                won1 = a > prev["s1"]
                fav, pf = (m["t1"], w) if w >= 0.5 else (m["t2"], 1 - w)
                winner = m["t1"] if won1 else m["t2"]
                g = f" {m['parts'][k - 1][0]}:{m['parts'][k - 1][1]}" if len(m["parts"]) >= k else ""
                tr["n"] += 1
                tr["ok"] += winner == fav
                tr.setdefault("log", []).append(f"{'✅' if winner == fav else '❌'} {k}-й сет{g} — {winner} "
                                                f"(прогноз {fav} {pct(pf)})")
                tr.setdefault("setw", {})[k] = 1 if won1 else 2
                dl = act_dl(dec_report(self.db, tr, {"set": tr["setw"]}))
                if not (QUIET_SKIP and not dl):
                  self.tg.send(f"{'✅' if winner == fav else '❌'} 🎾 ИТОГ ПРОГНОЗА · {k}-й сет\n{m['t1']} – {m['t2']}\n"
                             f"Сет{g} — взял {winner}. Прогноз был: {fav} {pct(pf)}" + "".join("\n" + x for x in dl),
                             route=self.sport)
            else:
                tr.setdefault("setw", {})[k] = 1 if a > prev["s1"] else 2
        if m["fin"] or (max(a, b) >= need and need == 3):
            self.ahead_final(m)
            return
        if max(a, b) >= need:
            return      # 2 сета у кого-то: либо конец (итог — когда матч уйдёт из линии), либо это матч до 3 побед
        if not (m["p1"] and m["p2"]):
            return
        P = (1 / m["p1"]) / (1 / m["p1"] + 1 / m["p2"])
        live_set = len(m["parts"]) == a + b + 1
        g1, g2 = m["parts"][-1] if live_set else (0, 0)
        if mid not in self.p_open:
            self.p_open[mid] = (P, a + b == 0 and g1 + g2 <= 2)    # сила игроков — по кэфам в начале матча
        stage = a + b + 1
        start = prev is None and a + b == 0 and g1 + g2 <= 2
        if (mid, stage) in self.ah_sent or not (start or (prev and prev["s1"] + prev["s2"] != a + b)):
            return
        self.ah_sent.add((mid, stage))
        games_done = sum(x + y for x, y in m["parts"][:a + b])
        po, exact = self.p_open[mid]
        r = tn_ahead(a, b, g1, g2, games_done, po, P, need, live_set)
        lines = []
        for k, (pl, w) in sorted(r["sets"].items()):
            will = "" if pl > 0.995 else f" (будет с вер. {pct(pl)})"
            lines.append(f"{k}-й сет{will}: {m['t1']} {pct(w)} · {m['t2']} {pct(1 - w)} → {m['t1'] if w >= 0.5 else m['t2']}")
        lines.append(f"Матч: {m['t1']} {pct(r['match'])} · {m['t2']} {pct(1 - r['match'])}"
                     + ("" if exact else " (начали следить по ходу матча — грубее)"))
        tot = None
        try:
            L = float(m["tline"]) if m["tline"] else None
        except ValueError:
            L = None
        if L and L >= 12:
            over = sum(v for G, v in r["total"].items() if G > L)
            if m["tover"] and m["tunder"]:
                mk = (1 / m["tover"]) / (1 / m["tover"] + 1 / m["tunder"])
                over = 0.4 * over + 0.6 * mk
            tot = (L, over)
            lines.append(f"Тотал геймов матча: ждём ~{r['mean']:.0f}; ТБ {L:g} — {pct(over)}, ТМ — {pct(1 - over)}")
        else:
            lines.append(f"Тотал геймов матча: ждём ~{r['mean']:.0f}")
        fut = r["sets"]
        hot = bool(fut) and abs(min(fut.items())[1][1] - 0.5) >= 0.15
        cands = [(f"{k}-й сет — {m['t1'] if w >= 0.5 else m['t2']}", max(w, 1 - w), 2, ("set", k, 1 if w >= 0.5 else 2))
                 for k, (pl, w) in fut.items()]
        f1 = r["match"] >= 0.5
        cands.append(pick2((f"матч — {m['t1'] if f1 else m['t2']}", max(r["match"], 1 - r["match"]), 2,
                            ("match", 1 if f1 else 2), m["p1"] if f1 else m["p2"]),
                           (f"матч — {m['t2'] if f1 else m['t1']}", min(r["match"], 1 - r["match"]), 2,
                            ("match", 2 if f1 else 1), m["p2"] if f1 else m["p1"])))
        if tot:
            cands.append(tot2("тотал геймов", tot[0], tot[1], m["tover"], m["tunder"]))
        dec = decide(calib_cands(self.db, dec_once(self.track.get(mid), cands)), db=self.db)
        self.send(m, "ПРОГНОЗ", f"Идёт {stage}-й сет — прогноз наперёд:\n" + "\n".join(lines),
                  (mid, "ahead", stage), hot=False, top=dec_head(dec), quiet=is_quiet(dec))
        if FORECASTS == "off":
            return
        tr = self.track.setdefault(mid, {"sets": {}, "n": 0, "ok": 0})
        if not is_quiet(dec):
            tr["act"] = True
        if dec:
            tr.setdefault("dec", []).append(dec)
        for k, (pl, w) in fut.items():
            tr["sets"][k] = w
        tr["match"] = r["match"]
        if tot:
            tr["total"] = tot
        tr["hot"] = hot

    def hk_lams(self, m):
        a = self.anchor.get(m["id"])
        if a:
            return a
        pr = fb_probs(m, full=60)
        if not pr:
            return None
        k = 60 / max(1.0, 60 - (m["minute"] or 0))
        return pr["lam"] * pr["share"] * k, pr["lam"] * (1 - pr["share"]) * k, "live"

    def ahead_hockey(self, m, prev):
        mid, minute = m["id"], m["minute"]
        if minute is None:
            return
        per = min(3, minute // 20 + 1)
        sn = self.snaps.setdefault(mid, {})
        if per not in sn and minute < 60:
            ok = (minute - 20 * (per - 1) <= 2) and (per > 1 or m["s1"] + m["s2"] == 0)
            sn[per] = (m["s1"], m["s2"]) if ok else None      # счёт на старте периода (None — не видели начало)
        tr = self.track.get(mid)
        names = None
        if tr:
            names = (m["t1"], "ничья", m["t2"])
            for k in sorted(list(tr["per"])):
                if k < per and sn.get(k) and sn.get(k + 1):
                    d1, d2 = sn[k + 1][0] - sn[k][0], sn[k + 1][1] - sn[k][1]
                    self.hk_period_result(m, tr, k, d1, d2, names)
                elif k < per:
                    tr["per"].pop(k)
        if m["fin"]:
            self.ahead_final(m)
            return
        self.hk_set_anchor(m, False)
        start = prev is None and per == 1 and minute <= 2 and m["s1"] + m["s2"] == 0
        changed = prev and prev.get("minute") is not None and min(3, prev["minute"] // 20 + 1) != per
        if (mid, per) in self.ah_sent or not (start or changed) or minute >= 58:
            return
        lam = self.hk_lams(m)
        if not lam:
            return
        self.ah_sent.add((mid, per))
        lh, la, src = lam
        names = (m["t1"], "ничья", m["t2"])
        lines, per_fc = [], {}
        for k in range(per + 1, 4):
            h, w = lh / 3, la / 3
            o = outcome(0, 0, h, w)
            o15 = p_at_least(2, h + w)
            i, nm = pick3(o, names)
            per_fc[k] = (o, o15)
            lines.append(f"{k}-й период: {m['t1']} {pct(o[0])} · ничья {pct(o[1])} · {m['t2']} {pct(o[2])} → {nm}; "
                         f"больше 1.5 шайбы — {pct(o15)}")
        mod = self.hk_model(m)
        rem = max(0.5, 60 - min(60, minute))
        h, w = (mod[0], mod[1]) if mod else (lh * rem / 60, la * rem / 60)
        om = outcome(m["s1"], m["s2"], h, w)
        lines.append(f"Матч (осн. время): {m['t1']} {pct(om[0])} · ничья {pct(om[1])} · {m['t2']} {pct(om[2])}"
                     + ("" if src == "pre" else " (начали следить по ходу матча — грубее)"))
        tot = None
        over = p_over_line(m["tline"], m["s1"] + m["s2"], h + w)
        if over is not None:
            if m["tover"] and m["tunder"]:
                mk = (1 / m["tover"]) / (1 / m["tover"] + 1 / m["tunder"])
                over = 0.35 * over + 0.65 * mk
            tot = (float(m["tline"]), over)
            lines.append(f"Тотал матча (осн. время): ждём ~{m['s1'] + m['s2'] + h + w:.1f}; "
                         f"ТБ {float(m['tline']):g} — {pct(over)}, ТМ — {pct(1 - over)}")
        title = f"Идёт {per}-й период — прогноз наперёд:" if minute % 20 > 0 or minute == 0 \
            else f"Перерыв, впереди {per}-й период — прогноз наперёд:"
        dz = DOSSIER.get("hockey", mid) if DOSSIER else None
        if per == 1:
            if dz:
                lines.append(dz["text"])
            if m["p1"] and m["x"] and m["p2"]:
                inv = [1 / m["p1"], 1 / m["x"], 1 / m["p2"]]
                vd, vl, _ = verdict(self.db, [i / sum(inv) for i in inv], dz, names, "hockey")
                lines += vl
                if FORECASTS != "off":
                    tr0 = self.track.setdefault(mid, {"per": {}, "n": 0, "ok": 0})
                    tr0["vd"], tr0["mk"] = vd, [i / sum(inv) for i in inv]
        cands = []
        for k, (o, o15) in per_fc.items():
            i, nm = pick3(o, names)
            cands.append((f"{k}-й период — {nm}", o[i], 3, ("per3", k, i)))
            cands.append((f"{k}-й период — {'больше' if o15 >= 0.5 else 'меньше'} 1.5 шайбы", max(o15, 1 - o15), 2,
                          ("p15", k, o15 >= 0.5)))
        i, nm = pick3(om, names)
        cands.append((f"матч (осн. время) — {nm}", om[i], 3, ("m3", i), (m["p1"], m["x"], m["p2"])[i]))
        dg = dog3(om, (m["p1"], m["x"], m["p2"]), names, "матч (осн. время)", lambda j: ("m3", j))
        if dg:
            cands[-1] = dg
        if tot:
            cands.append(tot2("тотал матча", tot[0], tot[1], m["tover"], m["tunder"]))
        dec = decide(calib_cands(self.db, dec_once(self.track.get(mid), cands)), db=self.db)
        self.send(m, "ПРОГНОЗ", title + "\n" + "\n".join(lines), (mid, "ahead", per), top=dec_head(dec), quiet=is_quiet(dec))
        if FORECASTS == "off":
            return
        tr = self.track.setdefault(mid, {"per": {}, "n": 0, "ok": 0})
        if not is_quiet(dec):
            tr["act"] = True
        if dec:
            tr.setdefault("dec", []).append(dec)
        tr["per"].update(per_fc)
        tr["match"] = om
        if tot:
            tr["total"] = tot

    def hk_period_result(self, m, tr, k, d1, d2, names):
        o, o15 = tr["per"].pop(k)
        i, nm = pick3(o, names)
        act = res3(d1 - d2)
        ok = act == i
        side, pp = ("больше", o15) if o15 >= 0.5 else ("меньше", 1 - o15)
        ok15 = (d1 + d2 >= 2) == (side == "больше")
        tr["n"] += 1
        tr["ok"] += ok
        tr.setdefault("log", []).append(f"{'✅' if ok else '❌'} {k}-й период {d1}:{d2} — {names[act]} (прогноз {nm} {pct(o[i])}); "
                                        f"{'✅' if ok15 else '❌'} шайб {d1 + d2} ({side} 1.5)")
        tr.setdefault("perres", {})[k] = (d1, d2)
        dl = act_dl(dec_report(self.db, tr, {"per": tr["perres"]}))
        if QUIET_SKIP and not dl:
            return
        self.tg.send(f"{'✅' if ok else '❌'} 🏒 ИТОГ ПРОГНОЗА · {k}-й период\n{m['t1']} – {m['t2']}\n"
                     f"Период {d1}:{d2} — {names[act]}. Прогноз был: {nm} {pct(o[i])}\n"
                     f"{'✅' if ok15 else '❌'} Шайб в периоде: {d1 + d2} (прогноз: {side} 1.5 — {pct(pp)})"
                     + "".join("\n" + x for x in dl), route=self.sport)

    def ahead_final(self, m):
        """Конец матча: итог по прогнозам (последний период/сет, исход, тотал)."""
        mid = m["id"]
        tr = self.track.pop(mid, None)
        sn = self.snaps.pop(mid, {})
        self.p_open.pop(mid, None)
        if not tr:
            return
        lines = []
        if self.sport == "hockey":
            r1, r2 = self.reg.get(mid, (m["s1"], m["s2"]))
            names = (m["t1"], "ничья", m["t2"])
            if 3 in tr["per"] and sn.get(3):
                self.hk_period_result(m, tr, 3, r1 - sn[3][0], r2 - sn[3][1], names)
            lines.append(f"🏁 🏒 ИТОГ МАТЧА · {m['t1']} – {m['t2']}")
            lines.append(f"Осн. время {r1}:{r2}" + (f", итог {m['s1']}:{m['s2']}" if (m["s1"], m["s2"]) != (r1, r2) else ""))
            lines += sets_summary(tr, "период", m["t1"], m["t2"], None)
            if tr.get("match"):
                i, nm = pick3(tr["match"], names)
                act = res3(r1 - r2)
                lines.append(f"{'✅' if act == i else '❌'} Матч (осн. время): прогноз {nm} {pct(tr['match'][i])} — {names[act]}")
            if tr.get("total"):
                L, over = tr["total"]
                side, pp = ("ТБ", over) if over >= 0.5 else ("ТМ", 1 - over)
                hit = (r1 + r2 > L) == (side == "ТБ")
                lines.append(f"{'✅' if hit else '❌'} Тотал: прогноз {side} {L:g} ({pct(pp)}) — забили {r1 + r2}")
            act = res3(r1 - r2)
            for key, label in (("vd", "⚖️ Вердикт"), ("mk", "Рынок (фаворит по кэфам)")):
                if tr.get(key):
                    i, nm = pick3(tr[key], names)
                    lines.append(f"{'✅' if act == i else '❌'} {label} (осн. время): {nm} {pct(tr[key][i])} — {names[act]}")
                    src_stat(self.db, {"vd": "Вердикт", "mk": "Рынок"}[key], act == i)
            dl = act_dl(dec_report(self.db, tr, {"final": True, "per": tr.get("perres") or {}, "m3": act, "tot": r1 + r2}))
            if dl:
                lines += ["Решения по этому матчу:"] + dl
            lines += dec_summary(self.db)
        else:
            a, b = m["s1"], m["s2"]
            if max(a, b) < self.tn_need(m):
                return          # матч не доигран (снятие/линия пропала) — итог не считаем
            lines.append(f"🏁 🎾 ИТОГ МАТЧА · {m['t1']} – {m['t2']}")
            lines.append(f"Счёт по сетам {a}:{b}" + (f" ({' '.join(f'{x}-{y}' for x, y in m['parts'])})" if m["parts"] else ""))
            lines += sets_summary(tr, "сет", m["t1"], m["t2"], f"{a}:{b}")
            if tr.get("match") is not None:
                w = tr["match"]
                fav, pf = (m["t1"], w) if w >= 0.5 else (m["t2"], 1 - w)
                winner = m["t1"] if a > b else m["t2"]
                lines.append(f"{'✅' if winner == fav else '❌'} Матч: прогноз {fav} {pct(pf)} — выиграл {winner}")
            G = sum(x + y for x, y in m["parts"]) if len(m["parts"]) == a + b else None
            if tr.get("total") and G is not None:
                L, over = tr["total"]
                side, pp = ("ТБ", over) if over >= 0.5 else ("ТМ", 1 - over)
                hit = (G > L) == (side == "ТБ")
                lines.append(f"{'✅' if hit else '❌'} Тотал геймов: прогноз {side} {L:g} ({pct(pp)}) — сыграно {G}")
            setw = dict(tr.get("setw") or {})
            for j, (x, y) in enumerate(m["parts"][:a + b], start=1):
                setw.setdefault(j, 1 if x > y else 2)
            dl = act_dl(dec_report(self.db, tr, {"final": True, "set": setw, "match": 1 if a > b else 2, "tot": G}))
            if dl:
                lines += ["Решения по этому матчу:"] + dl
            lines += dec_summary(self.db)
        if QUIET_SKIP and not tr.get("act"):
            return              # только ⚪ ПРОПУСК — итог посчитан молча
        self.tg.send("\n".join(lines), route=self.sport)

    def process(self, line):
        segs = self.segments(line)
        if not segs:
            return
        now, seen = time.time(), set()
        for e in line.events.values():
            if e.get("parentId") or e.get("sportId") not in segs:
                continue
            if CYBER_NICK.search(str(e.get("team1", ""))) or CYBER_NICK.search(str(e.get("team2", ""))):
                continue
            live = str(e.get("place", "live")).lower() == "live"
            st = e.get("startTime") or 0
            if not live:
                stage = pre_stage(st - now)
                if stage:
                    m = self.parse(e, line.miscs.get(e["id"]) or {}, line, False, segs[e["sportId"]])
                    if self.sport == "hockey":
                        self.hk_set_anchor(m, True)
                        if DOSSIER and 0 < st - now <= DOSSIER_LEAD:
                            DOSSIER.want(m, "hockey")
                    p = (1 / m["p1"]) / (1 / m["p1"] + 1 / m["p2"]) if m["p1"] and m["p2"] else None
                    if pre_gate(self.__dict__.setdefault("pre_gate", {}), m["id"], stage, p):
                        self.fc(m, f"pre{stage}", f"За {stage} мин до начала (старт {datetime.fromtimestamp(st):%H:%M})")
                continue
            misc = line.miscs.get(e["id"])
            if not misc:
                continue
            m = self.parse(e, misc, line, True, segs[e["sportId"]])
            mid, prev = m["id"], self.last.get(m["id"])
            seen.add(mid)
            self.last[mid] = m
            if not (m["fin"] and prev and prev.get("fin")):
                self.ahead(m, prev)
            if not prev and self.sport == "hockey":
                mg = missed_goal(self.db, mid, m, now)
                if mg:
                    self.send(m, "ГОЛ", f"{mg} (пока сканер перезапускался)", (mid, "goal", m["s1"], m["s2"]))
            self.db.execute("""INSERT INTO matches VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET last_ts=excluded.last_ts, minute=excluded.minute,
                s1=excluded.s1, s2=excluded.s2""", (mid, m["t1"], m["t2"], m["league"], now, now, m["minute"],
                                                      m["s1"], m["s2"], None, None))
            tick = (m["minute"], m["s1"], m["s2"], m["p1"], m["x"], m["p2"], m["tline"], m["tover"], m["tunder"])
            if not prev or tick != prev.get("tick"):
                self.db.execute("INSERT INTO ticks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (now, mid, m["minute"], m["s1"], m["s2"], None, None) + tick[3:])
            m["tick"] = tick
            h = self.hist.setdefault(mid, deque())
            if prev and (m["s1"], m["s2"]) != (prev["s1"], prev["s2"]):
                if self.sport == "hockey":
                    who = m["t1"] if m["s1"] > prev["s1"] else m["t2"]
                    self.send(m, "ГОЛ", f"Забил: {who}", (mid, "goal", m["s1"], m["s2"]))
                else:
                    home = m["s1"] > prev["s1"]
                    who = m["t1"] if home else m["t2"]
                    was = prev["p1"] if home else prev["p2"]
                    lead = (m["s1"] - m["s2"]) if home else (m["s2"] - m["s1"])
                    upset = bool(was and was >= TENNIS_UPSET)
                    note = (f"\nАутсайдер берёт сет: кэф на него перед этим был {was:.2f}"
                            + (" — счёт по сетам сравнялся, возможен перелом матча" if lead == 0 else "")) if upset else ""
                    self.send(m, "СЕТ", f"Сет взял {who}{note}", (mid, "set", m["s1"], m["s2"]), hot=upset)
                    if not m["fin"]:
                        self.fc(m, f"set{m['s1'] + m['s2'] + 1}", f"Начинается {m['s1'] + m['s2'] + 1}-й сет")
                h.clear()
            if not h or now - h[-1][0] >= 10:
                h.append((now, m))
            while h and now - h[0][0] > 600:
                h.popleft()
            # КЭФ: падение кэфа на победу без изменения счёта
            ts_old, old = next(((t, x) for t, x in h if now - t <= ODDS_WINDOW), (None, None))
            if old and now - ts_old >= ODDS_WINDOW * 0.6:
                for side, f, name in (("home", "p1", m["t1"]), ("away", "p2", m["t2"])):
                    a, b = old[f], m[f]
                    lim = ODDS_DROP if self.sport == "hockey" else 15
                    if a and b and ODDS_RANGE[0] <= b <= ODDS_RANGE[1] and (a - b) / a * 100 >= lim:
                        why = "давление" if self.sport == "hockey" else "скорее всего брейк или перелом в сете"
                        drop = (a - b) / a * 100
                        big = drop >= (HOT_DROP_HOCKEY if self.sport == "hockey" else HOT_DROP_TENNIS)
                        self.send(m, "КЭФ", f"Кэф на {name}: {a:.2f} → {b:.2f} (−{drop:.0f}%) "
                                  f"за {round((now - ts_old) / 60)} мин без смены счёта — {why}"
                                  + (" (очень сильное движение)" if big else ""), (mid, "odds", side, big), hot=big)
            # хоккей: своя модель, VALUE, ГОЛ НАЗРЕВАЕТ, концовка
            if self.sport == "hockey" and m["minute"] is not None:
                self.hk_set_anchor(m, False)
                if m["minute"] < 60 and not m["fin"]:
                    self.reg[mid] = (m["s1"], m["s2"])
                self.hk_value(m)
            if self.sport == "hockey" and m["minute"] is not None and not m["stopped"] and m["minute"] < 55:
                pr = fb_probs(m, full=60)
                if pr:
                    m["rate"] = pr["lam"] / max(1.0, 60 - m["minute"])
                    # сравниваем с темпом 2–5 минут назад (без гола в этом окне — история чистится на голе)
                    ref = next(((t, x) for t, x in h if 120 <= now - t <= 300 and x.get("rate")), (None, None))
                    if ref[1]:
                        ratio = m["rate"] / ref[1]["rate"]
                        g5 = 1 - math.exp(-m["rate"] * 5)
                        fav = "p1" if (m["p1"] or 99) < (m["p2"] or 99) else "p2"
                        a, b = ref[1].get(fav), m.get(fav)
                        fdrop = (a - b) / a * 100 if a and b else 0
                        if (ratio >= HOCKEY_BREW_SOFT and g5 >= 0.25) or (fdrop >= 8 and g5 >= 0.3):
                            mod = self.hk_model(m)
                            extra = ""
                            if mod:
                                extra = f"\nНаша модель: до конца осн. времени ждём ещё ~{mod[0] + mod[1]:.1f} гола"
                            why = []
                            if ratio >= HOCKEY_BREW_SOFT:
                                why.append(f"темп голов по кэфам вырос в {ratio:.2f} раза")
                            if fdrop >= 8:
                                why.append(f"кэф фаворита упал на {fdrop:.0f}%")
                            self.send(m, "ГОЛ НАЗРЕВАЕТ",
                                      f"{'; '.join(why).capitalize()} за {round((now - ref[0]) / 60)} мин без гола\n"
                                      f"Гол за 5 мин: {pct(g5)} · за 10 мин: {pct(1 - math.exp(-m['rate'] * 10))}{extra}",
                                      (mid, "brew"), hot=ratio >= HOCKEY_BREW or fdrop >= 12)
            # хоккей: концовка — проигрывающий на 1–2 шайбы, скоро пустые ворота
            if (self.sport == "hockey" and m["minute"] is not None and 55 <= m["minute"] <= 58
                    and 1 <= abs(m["s1"] - m["s2"]) <= 2 and not m["fin"]):
                mod = self.hk_model(m)
                if mod:
                    pg = 1 - math.exp(-(mod[0] + mod[1]))
                    trail = m["t1"] if m["s1"] < m["s2"] else m["t2"]
                    self.send(m, "КОНЦОВКА", f"{trail} проигрывает {abs(m['s1'] - m['s2'])} — скоро снимут вратаря\n"
                              f"Ещё хотя бы один гол в осн. время: {pct(pg)} (пустые ворота дают голы в обе стороны)",
                              (mid, "end"), hot=pg >= 0.6)
            # хоккей: прогноз в перерывах и на 10/30/50-й минуте
            if self.sport == "hockey" and m["minute"] is not None:
                if m["stopped"] and m["minute"] >= 19:
                    self.brk.setdefault(mid, now)
                    if now - self.brk[mid] >= 60:
                        per = 1 if m["minute"] < 30 else 2
                        if per == 1 or m["minute"] < 50:
                            self.fc(m, f"br{per}", f"Перерыв после {per}-го периода — что дальше")
                else:
                    self.brk.pop(mid, None)
                for stage in (10, 30, 50):
                    if stage <= m["minute"] < stage + 2 and not m["stopped"]:
                        self.fc(m, stage, f"{m['minute']}' — что дальше")
        for mid in [k for k in self.last if k not in seen]:
            gone = self.last.pop(mid, None)
            self.hist.pop(mid, None)
            if self.sport == "hockey" and gone:
                self.gone[mid] = (now, gone)
            elif gone and AHEAD_ONLY:
                self.ahead_final(gone)
        # рассчитываем ставки, только если матч пропал из live больше чем на 10 минут (не мигание линии)
        for mid in list(self.gone):
            if mid in seen:
                self.gone.pop(mid)
            elif now - self.gone[mid][0] > 600:
                gm = self.gone.pop(mid)[1]
                if AHEAD_ONLY:
                    self.ahead_final(gm)
                self.hk_settle(mid, gm)
                self.reg.pop(mid, None)
                self.anchor.pop(mid, None)
        self.db.commit()


def sport_view(sc, limit=12):
    ms = [m for m in list(sc.last.values()) if not m.get("fin")]
    out = []
    for m in ms[:limit]:
        extra = f"{m['minute']}' " if m.get("minute") is not None else ""
        parts = " (" + " ".join(f"{a}-{b}" for a, b in m["parts"]) + ")" if sc.sport == "tennis" and m["parts"] else ""
        P = (1 / m["p1"]) / (1 / m["p1"] + 1 / m["p2"]) if m["p1"] and m["p2"] else None
        out.append(f"{extra}{short(m['t1'])} {m['s1']}:{m['s2']} {short(m['t2'])}{parts}"
                   + (f" · П1 {pct(P)}" if P is not None else ""))
    return out, len(ms)


# ---------------------- сигналы ----------------------
class Scanner:
    def __init__(self, db, tg, hl=None):
        self.db, self.tg, self.hl = db, tg, hl
        self.frozen = set()      # матчи, где после ставки был гол/удаление (CLV больше не двигаем)
        self.last_scan = time.time()
        self.open_bets = {}      # id -> [(market, sel, line)]
        self.hist = {}      # id -> deque[(ts, snapshot)]
        self.last = {}      # id -> последний снимок
        self.cool = {}
        self.goal_ts = {}   # id -> время последнего гола
        self.alerts = {}    # id -> (время сигнала «БУДЕТ ГОЛ», голов тогда, заголовок, минута)
        self.track, self.ah_sent, self.ht_score = {}, set(), {}     # прогноз наперёд и итог по нему
        self.hl_seen = {}
        self.gm = GoalModel(db)
        self.fc_sent = set()     # (id, этап) — прогнозы, которые уже отправили
        self.ht = {}             # id -> с какого момента минута стоит на 45 (перерыв)
        self.obs_ts = {}         # id -> когда последний раз записали наблюдение
        self.last_resolve = 0

    def signal(self, m, kind, text, side=""):
        if FB_GOALS_ONLY and kind == "ГОЛ НАЗРЕВАЕТ":
            return self.goal_alert(m, text, side)
        key = (m["id"], kind, side)
        if time.time() - self.cool.get(key, 0) < COOLDOWN:
            return
        self.cool[key] = time.time()
        if FB_GOALS_ONLY:          # тихий режим: всё, кроме «БУДЕТ ГОЛ», только в базу (для отчёта и обучения)
            self.db.execute("INSERT INTO signals VALUES(?,?,?,?,?,?,?,?)",
                            (time.time(), m["id"], kind, side, m["minute"], m["s1"], m["s2"], text))
            return
        score = f"{m['s1']}:{m['s2']}"
        corners = f" | угл {m['c1']}-{m['c2']}" if m["c1"] is not None else ""
        head = f"{m['t1']} {score} {m['t2']}"
        col = C[KIND_COLOR.get(kind, "x")]
        emit(f"{col}{C['B']}[{kind}] {m['minute']}'{C['x']} {head}{corners}\n"
             f"      {col}{text}{C['x']}")
        odds = (f"\nП1 {m['p1'] or '-'} · X {m['x'] or '-'} · П2 {m['p2'] or '-'}"
                + (f" · ТБ{m['tline']} {m['tover']} / ТМ {m['tunder']}" if m["tline"] else ""))
        st = ""
        if self.hl and kind in ("КЭФ", "УГЛОВЫЕ", "ТБ", "ТМ", "VALUE"):
            stats = self.hl.get_stats(m)
            st = stats_line(stats)
            if st:
                st = "\n" + st
        pl = fb_prob_line(m)
        pl = "\n" + pl if pl and kind != "ГОЛ" else ""
        hot = "🔥 ВАЖНО · " if kind in HOT else ""
        self.tg.send(f"{hot}{EMOJI.get(kind, '')} {kind} · {m['minute']}'\n{head}{corners}\n{m['league']}\n{text}{st}{pl}{odds}",
                     route="fb")
        self.db.execute("INSERT INTO signals VALUES(?,?,?,?,?,?,?,?)",
                        (time.time(), m["id"], kind, side, m["minute"], m["s1"], m["s2"], text))

    def goal_alert(self, m, text, side):
        now = time.time()
        if now - self.cool.get((m["id"], "goal_alert"), 0) < FB_GOAL_COOL:
            return
        pr = m.get("pr") or {}
        p10 = (pr.get("goal") or {}).get("p10") or pr.get("g10")
        if not p10 or (side != "learn" and p10 < FB_GOAL_BREW_MIN):
            return
        self.cool[(m["id"], "goal_alert")] = now
        head = f"{m['t1']} {m['s1']}:{m['s2']} {m['t2']}"
        emit(f"{C['y']}{C['B']}[БУДЕТ ГОЛ] {m['minute']}'{C['x']} {head} — {pct(p10)}")
        why = [ln[len("Почему: "):] for ln in text.splitlines() if ln.startswith("Почему: ")]
        lvl = "БРАТЬ" if p10 >= 0.45 else "ОСТОРОЖНО" if p10 >= 0.35 else "ПРОПУСК"
        dec = {"lvl": lvl, "label": "гол в ближайшие 10 мин", "p": p10, "key": ("goal10",)}
        if not is_quiet(dec):
            self.tg.send(dec_head(dec) + f"\n⚽ БУДЕТ ГОЛ · {m['minute']}'\n{head}\n{m['league']}\n"
                         f"Гол в ближайшие 10 мин: {pct(p10)}" + (f"\n{why[0]}" if why else ""), route="fb")
        self.alerts[m["id"]] = (now, m["s1"] + m["s2"], head, m["minute"], dec)
        self.db.execute("INSERT INTO signals VALUES(?,?,?,?,?,?,?,?)",
                        (now, m["id"], "ГОЛ НАЗРЕВАЕТ", side, m["minute"], m["s1"], m["s2"], text))

    def goal_alert_check(self, m, now):
        a = self.alerts.get(m["id"])
        if not a:
            return
        ts, goals, head, minute, dec = a
        if m["s1"] + m["s2"] > goals:
            self.alerts.pop(m["id"])
            dl = dec_report(self.db, {"dec": [dec]}, {"goal10": True}, "Решение было")
            if not is_quiet(dec):
              self.tg.send(f"✅ ГОЛ через {max(1, round((now - ts) / 60))} мин · {m['t1']} {m['s1']}:{m['s2']} {m['t2']}\n"
                         + "\n".join(dl), route="fb")
        elif now - ts > 600:
            self.alerts.pop(m["id"])
            dl = dec_report(self.db, {"dec": [dec]}, {"goal10": False}, "Решение было")
            if not is_quiet(dec):
              self.tg.send(f"❌ За 10 мин гола нет · {head} (сигнал на {minute}')\n" + "\n".join(dl), route="fb")

    def fc_send(self, m, stage, title, hot=False):
        if FB_GOALS_ONLY:
            return
        if (m["id"], stage) in self.fc_sent or FORECASTS == "off" or (FORECASTS == "hot" and not hot):
            return
        self.fc_sent.add((m["id"], stage))
        if len(self.fc_sent) > 20000:
            self.fc_sent.clear()
        text = fb_forecast_text(m, title)
        if not text:
            return
        head = f"{m['t1']} {m['s1']}:{m['s2']} {m['t2']}"
        emit(f"{C['c']}{C['B']}[⚽ ПРОГНОЗ] {title}{C['x']} {head}")
        self.tg.send(f"{'🔥 ВАЖНО · ' if hot else ''}🔮 ⚽ ПРОГНОЗ · {title}\n{head}\n{m['league']}\n{text}"
                     f"\nП1 {m['p1'] or '-'} · X {m['x'] or '-'} · П2 {m['p2'] or '-'}"
                     + (f" · ТБ{m['tline']} {m['tover']} / ТМ {m['tunder']}" if m["tline"] else ""), route="fb")

    def pre(self, upcoming):
        """Футбол ДО начала: за 15 мин до старта — исход, голы, первый гол, тотал, счёт."""
        now = time.time()
        gate = self.__dict__.setdefault("pre_gate", {})
        for m in upcoming:
            if DOSSIER and 0 < (m.get("start") or 0) - now <= DOSSIER_LEAD:
                DOSSIER.want(m, "football")
            stage = pre_stage((m.get("start") or 0) - now)
            if not (m["p1"] and m["tline"]) or not stage:
                continue
            p = (1 / m["p1"]) / (1 / m["p1"] + 1 / m["p2"] + (1 / m["x"] if m["x"] else 0)) if m["p2"] else None
            if not pre_gate(gate, m["id"], stage, p):
                continue
            m["pr"] = fb_probs(m)
            when = datetime.fromtimestamp(m["start"]).strftime("%H:%M") if m.get("start") else "скоро"
            self.fc_send(m, f"pre{stage}", f"за {stage} мин до начала (старт {when})")

    def live_fc(self, m, prev, now):
        """Футбол по ходу: прогноз на 15/30/60/75-й минуте и в перерыве."""
        if m["minute"] is None or m["blocked"] or not m.get("pr"):
            return
        mid, minute = m["id"], m["minute"]
        if minute == 45 and prev and prev["minute"] == 45:
            self.ht.setdefault(mid, now)
        else:
            self.ht.pop(mid, None)
        g = (m.get("pr") or {}).get("goal")
        hot = bool(g and g["p10"] >= GOAL_ALERT)
        for st in FB_LIVE_FC:
            if st == 45:
                if mid in self.ht and now - self.ht[mid] >= 120:
                    self.fc_send(m, 45, "перерыв — на 2-й тайм", hot)
            elif st <= minute < st + 3:
                self.fc_send(m, st, f"{minute}' — что дальше", hot)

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
            if FB_GOALS_ONLY:
                self.goal_alert_check(m, now)

            # --- база ---
            tick = (m["minute"], m["s1"], m["s2"], m["c1"], m["c2"], m["p1"], m["x"], m["p2"],
                    m["tline"], m["tover"], m["tunder"])
            if not prev or tick != prev["tick"]:
                self.db.execute("INSERT INTO ticks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (now, mid) + tick)
            if not prev:
                mg = missed_goal(self.db, mid, m, now)
                if mg:
                    self.last[mid] = m
                    self.signal(m, "ГОЛ", f"{mg} (пока сканер перезапускался)", side=f"{m['s1']}-{m['s2']}")
            self.db.execute("""INSERT INTO matches VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET last_ts=excluded.last_ts, minute=excluded.minute,
                s1=excluded.s1, s2=excluded.s2, c1=excluded.c1, c2=excluded.c2""",
                            (mid, m["t1"], m["t2"], m["league"], now, now, m["minute"],
                             m["s1"], m["s2"], m["c1"], m["c2"]))
            m["tick"] = tick
            if prev and prev.get("pr") is not None and tick == prev["tick"] \
                    and now - self.hl_seen.get(mid, 0) > 5:
                m["pr"] = prev["pr"]
            else:
                st = None
                if self.hl and mid in self.hl.stats and now - self.hl.last_stats.get(mid, 0) < 1800:
                    st = self.hl.stats[mid]
                    self.hl_seen[mid] = self.hl.last_stats.get(mid, 0)
                try:
                    m["pr"] = fb_probs(m, st)
                except Exception:
                    m["pr"] = None
            self.last[mid] = m
            if AHEAD_ONLY:
                try:
                    self.ahead(m, prev)
                except Exception as e:
                    emit(f"{C['y']}⚠️ ⚽ прогноз наперёд: {e}{C['x']}")

            # --- УДАЛЕНИЕ: кэфы после красной — с чистого листа ---
            if prev and m["rc"] != prev.get("rc", "") and m["rc"]:
                self.signal(m, "УДАЛЕНИЕ", f"Красные карточки: {m['rc']}", side=m["rc"])
                self.frozen.add(mid)
                h.clear()

            # --- ГОЛ ---
            if prev and (m["s1"], m["s2"]) != (prev["s1"], prev["s2"]):
                if m["s1"] + m["s2"] > prev["s1"] + prev["s2"]:
                    who = m["t1"] if m["s1"] > prev["s1"] else m["t2"]
                    self.signal(m, "ГОЛ", f"Забил: {who}", side=f"{m['s1']}-{m['s2']}")
                self.goal_ts[mid] = now
                if m["s1"] + m["s2"] > prev["s1"] + prev["s2"]:
                    self.db.execute("UPDATE fb_obs SET goal10=1 WHERE id=? AND goal10 IS NULL AND ts>=?",
                                    (mid, now - 600))
                self.frozen.add(mid)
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

            # --- обучение: признаки за последние минуты + запись наблюдения раз в минуту ---
            pr = m.get("pr")
            if pr and pr["src"] != "по среднему" and 3 <= minute <= 88:
                ts5, o5 = self.ago(h, 300)
                rem = max(1.0, 94 - minute)
                rate = 1.0
                if o5 and o5.get("pr") and o5["pr"]["src"] != "по среднему" and now - ts5 >= 120:
                    r_now = pr["lam"] / rem
                    r_old = o5["pr"]["lam"] / max(1.0, 94 - (o5["minute"] or minute))
                    rate = r_now / r_old if r_old > 0 else 1.0
                ts10, o10 = self.ago(h, 600)
                corners = 0
                if o10 and o10["c1"] is not None and m["c1"] is not None:
                    corners = (m["c1"] or 0) + (m["c2"] or 0) - (o10["c1"] or 0) - (o10["c2"] or 0)
                drop = 0.0
                if o5:
                    for f in ("p1", "p2"):
                        if o5[f] and m[f]:
                            drop = max(drop, (o5[f] - m[f]) / o5[f])
                feats = (pr["g10"], rate, corners, drop, minute, 1 if m["rc"] else 0)
                if self.gm.ready():
                    p10 = self.gm.predict(*feats)
                    pr["goal"] = {"p10": p10, "p5": horizon(p10, 5, rem), "p15": horizon(p10, 15, rem),
                                  "n": self.gm.n, "rate": rate, "corners": corners, "drop": drop}
                if now - self.obs_ts.get(mid, 0) >= 60 and minute <= 80:
                    self.obs_ts[mid] = now
                    self.db.execute("INSERT INTO fb_obs VALUES(?,?,?,?,?,?,?,?,?,?,NULL)",
                                    (now, mid, minute, m["s1"], m["s2"], round(pr["g10"], 4), round(rate, 3),
                                     corners, round(drop, 4), 1 if m["rc"] else 0))
                g = pr.get("goal")
                if g and 10 <= minute <= 85 and g["p10"] >= GOAL_ALERT and g["p10"] - pr["g10"] >= GOAL_EDGE:
                    why = []
                    if rate > 1.1:
                        why.append(f"темп по кэфам вырос в {rate:.1f} раза за 5 мин")
                    if corners >= 2:
                        why.append(f"угловых за 10 мин: {corners}")
                    if drop >= 0.05:
                        why.append(f"кэф фаворита упал на {drop * 100:.0f}% за 5 мин")
                    self.signal(m, "ГОЛ НАЗРЕВАЕТ", f"Гол в ближайшие 10 мин: {pct(g['p10'])} "
                                f"(букмекер {pct(pr['g10'])}); за 5 мин {pct(g['p5'])}, за 15 мин {pct(g['p15'])}"
                                + (f"\nПочему: {'; '.join(why)}" if why else ""), side="learn")

            # --- ПЕРЕВЕС / ГОЛ НАЗРЕВАЕТ: как меняется шанс гола (без гола в окне) ---
            if pr and pr["src"] != "по среднему" and 10 <= minute <= 85:
                ts_old, old = self.ago(h, SHIFT_WINDOW)
                if old and old.get("pr") and now - ts_old >= SHIFT_WINDOW * 0.6:
                    for side, key, name in (("home", "home", m["t1"]), ("away", "away", m["t2"])):
                        share_new = pr["share"] if side == "home" else 1 - pr["share"]
                        share_old = old["pr"]["share"] if side == "home" else 1 - old["pr"]["share"]
                        if (share_new - share_old) * 100 >= SHIFT_PP and share_new >= 0.55:
                            self.signal(m, "ПЕРЕВЕС", f"Следующий гол скорее забьёт {name}: "
                                        f"{pct(share_old)} → {pct(share_new)} за "
                                        f"{round((now - ts_old) / 60)} мин", side)
                ts_old, old = self.ago(h, BREW_WINDOW)
                if old and old.get("pr") and now - ts_old >= BREW_WINDOW * 0.6 \
                        and pr["g10"] >= BREW_MIN and pr["g10"] >= old["pr"]["g10"] * BREW_RATIO:
                    self.signal(m, "ГОЛ НАЗРЕВАЕТ", f"Шанс гола за 10 мин: {pct(old['pr']['g10'])} → "
                                f"{pct(pr['g10'])} (букмекер ждёт гол)")

            self.live_fc(m, prev, now)

            # --- ТМ: поздно, голов мало, угловых почти нет ---
            if minute >= TM_MIN and goals <= TM_MAX_GOALS and m["c1"] is not None \
                    and (m["c1"] or 0) + (m["c2"] or 0) <= TM_MAX_CORNERS:
                self.signal(m, "ТМ", f"Пустая игра: голов {goals}, угловых {(m['c1'] or 0) + (m['c2'] or 0)}")

        # CLV: последний кэф по открытым ставкам (до гола/удаления)
        for m in matches:
            if m["id"] in self.open_bets and m["id"] not in self.frozen:
                cur = {("1X2", "П1", ""): m["p1"], ("1X2", "X", ""): m["x"], ("1X2", "П2", ""): m["p2"],
                       ("Тотал", "ТБ", m["tline"]): m["tover"], ("Тотал", "ТМ", m["tline"]): m["tunder"]}
                for key in self.open_bets[m["id"]]:
                    if cur.get(key):
                        self.db.execute("UPDATE bets SET close_odd=? WHERE id=? AND market=? AND sel=? AND line=? "
                                        "AND result IS NULL", (cur[key], m["id"], *key))
        # VALUE: статистика уже есть (после сигнала) или плановый просмотр интересного матча
        if self.hl:
            for m in matches:
                if m["id"] in self.hl.stats and now - self.hl.last_stats.get(m["id"], 0) < 5:
                    self.check_value(m, self.hl.stats[m["id"]])
            if now - self.last_scan > HL_SCAN_EVERY and self.hl.left() > 20:
                self.last_scan = now
                cands = [m for m in matches if m["minute"] and 25 <= m["minute"] <= 80 and not m["rc"]
                         and abs(m["s1"] - m["s2"]) <= 1 and m["p1"]
                         and now - self.hl.last_stats.get(m["id"], 0) > HL_STATS_GAP]
                cands.sort(key=lambda x: (-(x["minute"] >= 45), x["s1"] + x["s2"]))
                for m in cands[:3]:
                    st = self.hl.get_stats(m)
                    if st:
                        self.check_value(m, st)
                        break
        # обучение: «гола не было 10 мин» + переобучение раз в 30 мин
        if now - self.last_resolve > 60:
            self.last_resolve = now
            self.db.execute("""UPDATE fb_obs SET goal10=0 WHERE goal10 IS NULL AND
                ts < (SELECT last_ts FROM matches WHERE matches.id = fb_obs.id) - 600""")
            if now - self.gm.last_fit > 1800:
                self.gm.fit()
        # чистка ушедших матчей + расчёт ставок
        live_ids = {m["id"] for m in matches}
        for mid in [k for k in self.last if k not in live_ids]:
            gone = self.last[mid].setdefault("_gone", now)
            if now - gone > 600:
                self.settle(self.last[mid])
                self.last.pop(mid, None)
                self.hist.pop(mid, None)
                self.frozen.discard(mid)
        self.db.commit()

    def check_value(self, m, st):
        minute = m["minute"] or 0
        if not (VALUE_MIN <= minute <= VALUE_MAX) or m["blocked"]:
            return
        for market, sel, line, odd, pmod, pmkt, p, ev in value_bets(m, st):
            if ev < EV_MIN or not (VALUE_ODDS[0] <= odd <= VALUE_ODDS[1]):
                continue
            kelly = (p * odd - 1) / (odd - 1) * KELLY_FRAC
            stake = round(BANK * min(MAX_STAKE, max(0.0, kelly)))
            cur = self.db.execute("INSERT OR IGNORE INTO bets VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (time.time(), m["id"], f"{m['t1']} - {m['t2']}", market, sel, line or "",
                                   odd, round(p, 4), round(ev, 1), stake, minute, m["s1"], m["s2"],
                                   odd, None, None, None, None))
            if cur.rowcount:
                self.open_bets.setdefault(m["id"], []).append((market, sel, line or ""))
                self.signal(m, "VALUE", f"{sel}{(' ' + line) if line else ''} @ {odd} · наша вероятность "
                            f"{p * 100:.0f}% (модель {pmod * 100:.0f}%, рынок {pmkt * 100:.0f}%)\n"
                            f"EV +{ev:.0f}% · ставка {stake} ({stake / BANK * 100:.1f}% банка)\n"
                            f"Брать, только если кэф не ниже {round((1 + EV_MIN / 100) / p, 2)}", f"{sel}{line}")

    def ahead(self, m, prev):
        """Футбол наперёд: в начале матча — 2-й тайм, исход и тотал; в начале 2-го тайма — исход и тотал."""
        mid, minute = m["id"], m["minute"]
        if minute is None:
            return
        if prev and prev.get("minute") is not None and prev["minute"] < 46 <= minute:
            self.ht_score[mid] = (prev["s1"], prev["s2"])
        if minute <= 5 and (prev is None or prev.get("minute") is None or prev["minute"] <= 5) and m["s1"] + m["s2"] == 0:
            stage = 1
        elif 46 <= minute <= 50 and mid in self.ht_score:
            stage = 2
        else:
            return
        pr = m.get("pr")
        if (mid, stage) in self.ah_sent or not pr:
            return
        self.ah_sent.add((mid, stage))
        lam, share = pr["lam"], pr["share"]
        names = (m["t1"], "ничья", m["t2"])
        lines, half = [], None
        if stage == 1:
            l2 = lam * 0.55                    # во 2-м тайме забивают чуть больше половины голов
            o = outcome(0, 0, l2 * share, l2 * (1 - share))
            o15 = p_at_least(2, l2)
            i, nm = pick3(o, names)
            half = (o, o15)
            lines.append(f"2-й тайм: {m['t1']} {pct(o[0])} · ничья {pct(o[1])} · {m['t2']} {pct(o[2])} → {nm}; "
                         f"голов больше 1.5 — {pct(o15)}")
        om = outcome(m["s1"], m["s2"], lam * share, lam * (1 - share))
        lines.append(f"Исход матча: {m['t1']} {pct(om[0])} · ничья {pct(om[1])} · {m['t2']} {pct(om[2])}")
        tot = None
        over = p_over_line(m["tline"], m["s1"] + m["s2"], lam)
        if over is not None:
            if m["tover"] and m["tunder"]:
                mk = (1 / m["tover"]) / (1 / m["tover"] + 1 / m["tunder"])
                over = 0.35 * over + 0.65 * mk
            tot = (float(m["tline"]), over)
            lines.append(f"Тотал матча: ждём ~{m['s1'] + m['s2'] + lam:.1f}; ТБ {float(m['tline']):g} — {pct(over)}, "
                         f"ТМ — {pct(1 - over)}" + (f" (Фонбет ТБ {m['tover']} / ТМ {m['tunder']})" if m["tover"] else ""))
        title = "Идёт 1-й тайм — прогноз наперёд:" if stage == 1 else "Начался 2-й тайм — прогноз до конца матча:"
        head = f"{m['t1']} {m['s1']}:{m['s2']} {m['t2']}"
        emit(f"{C['c']}{C['B']}[⚽ ПРОГНОЗ] {minute}'{C['x']} {head}\n      {title}")
        if FORECASTS == "off":
            return
        dz = DOSSIER.get("football", mid) if DOSSIER else None
        vd = None
        if stage == 1:
            if dz:
                lines.append(dz["text"])
            if m["p1"] and m["x"] and m["p2"]:
                inv = [1 / m["p1"], 1 / m["x"], 1 / m["p2"]]
                vd, vl, strong = verdict(self.db, [i / sum(inv) for i in inv], dz, names, "football")
                lines += vl
        cands = []
        if half:
            o, o15 = half
            i, nm = pick3(o, names)
            cands.append((f"2-й тайм — {nm}", o[i], 3, ("h2", i)))
            cands.append((f"2-й тайм — {'больше' if o15 >= 0.5 else 'меньше'} 1.5 гола", max(o15, 1 - o15), 2, ("h215", o15 >= 0.5)))
        i, nm = pick3(vd or om, names)
        cands.append((f"исход матча — {nm}", (vd or om)[i], 3, ("m3", i), (m["p1"], m["x"], m["p2"])[i]))
        dg = dog3(vd or om, (m["p1"], m["x"], m["p2"]), names, "исход матча", lambda j: ("m3", j))
        if dg:
            cands[-1] = dg
        if tot:
            cands.append(tot2("тотал", tot[0], tot[1], m["tover"], m["tunder"]))
        dec = decide(calib_cands(self.db, dec_once(self.track.get(mid), cands)), db=self.db)
        if not is_quiet(dec):
            self.tg.send((dec_head(dec) + "\n" if dec else "") +
                         f"🔮 ⚽ ПРОГНОЗ · {minute}'\n{head}\n{m['league']}\n{title}\n" + "\n".join(lines), route="fb")
        tr = self.track.setdefault(mid, {})
        if not is_quiet(dec):
            tr["act"] = True
        tr.setdefault("t0", time.time())
        if stage == 1:
            tr["st1"] = True
        if dec:
            tr.setdefault("dec", []).append(dec)
        if dz and dz.get("pick"):
            tr["af"] = dz["pick"]
        if vd:
            tr["vd"] = vd
            inv = [1 / m["p1"], 1 / m["x"], 1 / m["p2"]]
            tr["mk"] = [i / sum(inv) for i in inv]
        if half:
            tr["half"] = half
        tr["match"] = om
        if tot:
            tr["total"] = tot

    def ahead_final(self, m):
        mid = m["id"]
        tr = self.track.pop(mid, None)
        ht = self.ht_score.pop(mid, None)
        if not tr:
            return
        minute = m.get("minute") or 0
        age = time.time() - tr.get("t0", time.time())
        # доигран: последняя увиденная минута 85+, или с прогноза прошло столько, сколько длится остаток матча
        if minute < 85 and not (minute >= 60 and age >= 30 * 60) and age < (110 if tr.get("st1") else 50) * 60:
            LOG.append(f"{datetime.now():%H:%M} ⚠️ ⚽ итог не отправлен: {m['t1']} – {m['t2']}, "
                       f"последняя минута {minute}, прогноз был {age / 60:.0f} мин назад")
            return
        f1, f2 = m["s1"], m["s2"]
        names = (m["t1"], "ничья", m["t2"])
        lines = [f"🏁 ⚽ ИТОГ МАТЧА · {m['t1']} {f1}:{f2} {m['t2']}"]
        if tr.get("half") and ht:
            o, o15 = tr["half"]
            d1, d2 = f1 - ht[0], f2 - ht[1]
            i, nm = pick3(o, names)
            act = res3(d1 - d2)
            side, pp = ("больше", o15) if o15 >= 0.5 else ("меньше", 1 - o15)
            ok15 = (d1 + d2 >= 2) == (side == "больше")
            lines.append(f"{'✅' if act == i else '❌'} 2-й тайм {d1}:{d2} — {names[act]}. Прогноз был: {nm} {pct(o[i])}")
            lines.append(f"{'✅' if ok15 else '❌'} Голов во 2-м тайме: {d1 + d2} (прогноз: {side} 1.5 — {pct(pp)})")
        if tr.get("match"):
            i, nm = pick3(tr["match"], names)
            act = res3(f1 - f2)
            lines.append(f"{'✅' if act == i else '❌'} Исход: прогноз {nm} {pct(tr['match'][i])} — {names[act]}")
        if tr.get("total"):
            L, over = tr["total"]
            side, pp = ("ТБ", over) if over >= 0.5 else ("ТМ", 1 - over)
            hit = (f1 + f2 > L) == (side == "ТБ")
            lines.append(f"{'✅' if hit else '❌'} Тотал: прогноз {side} {L:g} ({pct(pp)}) — забили {f1 + f2}")
        act = res3(f1 - f2)
        for key, label in (("vd", "⚖️ Вердикт"), ("af", "Мнение API-Football"), ("mk", "Рынок (фаворит по кэфам)")):
            if tr.get(key):
                i, nm = pick3(tr[key], names)
                ok = act == i
                lines.append(f"{'✅' if ok else '❌'} {label}: {nm} {pct(tr[key][i])} — {names[act]}")
                src_stat(self.db, {"vd": "Вердикт", "af": "API-Football", "mk": "Рынок"}[key], ok)
        acc = [(s, *src_acc(self.db, s)) for s in ("Вердикт", "Рынок", "API-Football")]
        acc = [f"{s} {a:.0%} ({n})" for s, a, n in acc if a is not None and n >= 10]
        if acc:
            lines.append("Точность за всё время: " + " · ".join(acc))
        facts = {"final": True, "m3": act, "tot": f1 + f2}
        if ht:
            facts["h2"] = (f1 - ht[0], f2 - ht[1])
        dl = act_dl(dec_report(self.db, tr, facts))
        if QUIET_SKIP and not tr.get("act"):
            return              # только ⚪ ПРОПУСК — итог посчитан молча
        if dl:
            lines += ["Решения по этому матчу:"] + dl
        lines += dec_summary(self.db)
        self.tg.send("\n".join(lines), route="fb")

    def settle(self, m):
        if AHEAD_ONLY:
            self.ahead_final(m)
        rows = self.db.execute("SELECT rowid, market, sel, line, odd, stake FROM bets WHERE id=? AND result IS NULL",
                               (m["id"],)).fetchall()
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
                         f"{sel}{(' ' + line) if line else ''} @ {odd}: {pnl:+.0f}", route="fb")
        self.open_bets.pop(m["id"], None)


# ---------------------- режимы ----------------------
# ---------------------- табло и ответы бота ----------------------
def short(n, k=13):
    n = str(n)
    return n if len(n) <= k else n[:k - 1] + "…"


def fb_view(sc, limit=10, query=None):
    ms = [m for m in list(sc.last.values()) if not m.get("_gone") and m.get("minute") is not None]
    if query:
        ms = [m for m in ms if query in (m["t1"] + " " + m["t2"]).lower()]
    ms.sort(key=lambda m: -(((m.get("pr") or {}).get("goal") or {}).get("p10")
                             or (m.get("pr") or {}).get("g10") or 0))
    out = []
    for m in ms[:limit]:
        pr = m.get("pr")
        out.append(f"{m['minute']}' {short(m['t1'])} {m['s1']}:{m['s2']} {short(m['t2'])}")
        if pr:
            g = pr.get("goal")
            out.append(f"   след.гол {pct(pr['home'])}/{pct(pr['away'])} · нет {pct(pr['none'])} · "
                       f"10мин {pct(g['p10']) if g else pct(pr['g10'])}" + (" 🧠" if g else ""))
    return out, len(ms)


def tt_view(tt, limit=12, query=None):
    ts = [t for t in list(tt.last.values()) if t.get("started") and not t.get("fin") and t.get("pr")]
    if query:
        ts = [t for t in ts if query in (t["t1"] + " " + t["t2"]).lower()]
    ts.sort(key=lambda t: -abs(t["pr"]["set"] - 0.5))
    out = []
    for t in ts[:limit]:
        pr = t["pr"]
        out.append(f"{short(t['t1'], 11)}–{short(t['t2'], 11)} {t['s1']}:{t['s2']} | {t['cur'][0]}:{t['cur'][1]}")
        nx = (pr.get("future") or {}).get(t["cur_no"] + 1)
        out.append(f"   сет {pct(pr['set'])}/{pct(1 - pr['set'])}"
                   + (f" · след. {pct(nx[1])}" if nx else "")
                   + f" · матч {pct(pr['match'])}"
                   + (f" · тотал ~{pr['total']['mean']:.0f}" if pr.get("total") else "")
                   + ("" if pr["known"] else " ~"))
    return out, len(ts)


def render_board(sc, tt, feed):
    lines = [f"{C['B']}{datetime.now():%H:%M:%S}  {getattr(feed, 'rps', 0):.1f} обн/с  {feed.data_kb / 1024:.0f} МБ{C['x']}  "
             + (TG_REF[0].status() if TG_REF else "")]
    fb, nfb = fb_view(sc, 6)
    lines.append(f"{C['g']}{C['B']}⚽ Футбол: {nfb} live — вероятности{C['x']}")
    lines += fb or ["   нет live-матчей"]
    if tt:
        tl, ntt = tt_view(tt, 6)
        nup = sum(1 for t in list(tt.last.values()) if not t.get("started") and t.get("fc"))
        lines.append(f"{C['m']}{C['B']}🏓 Настольный теннис: {ntt} live, скоро начнутся: {nup} "
                     f"(боту: «прогноз»){C['x']}")
        lines += tl or ["   нет live-матчей"]
    if OTHERS:
        lines.append("  ".join(f"{o.icon} live: {len(o.last)}" for o in OTHERS))
    lines.append(f"{C['y']}{C['B']}Последние сигналы:{C['x']}")
    lines += list(LOG) or ["   пока нет"]
    return "\033[H\033[2J" + "\n".join(lines)


def bot_answer(text, sc, tt):
    q = text.strip().lower().lstrip("/")
    if " " not in q and "@" in q:
        q = q.split("@", 1)[0]          # «/odds@myttscan_bot» в группе → «odds»
    if q in ("кибер", "киберфутбол", "cyber"):
        return CY_REF[0].report() if CY_REF else "🎮 Киберфутбол выключен (включить: setup → виды спорта → кибер)."
    if q in ("", "start", "help", "помощь", "?"):
        return ("Напишите:\n• тт — настольный теннис: шансы взять сет и матч\n"
                "• прогноз — теннис ДО начала: шанс на матч, сеты, вероятный счёт\n"
                "• футбол — кто забьёт следующий гол, шанс гола за 10 мин\n"
                "• хоккей · теннис — live с шансами\n"
                "• кибер — киберфутбол: сколько матчей и игроков в базе\n"
                "Чаты: добавьте бота в группу и напишите там /football, /tt, /hockey, /tennis, /cyber или /hot (важное).\n"
                "/where — куда что приходит, /reset — отвязать чат\n"
                "• обучение — насколько точны прогнозы по теннису и чему сканер научился\n"
                "• сводка — все решения за сутки и проверка «серий»\n"
                "• кэфы — на каких кэфах решения заходят и где в плюсе\n"
                "• перешлите мне один или несколько прогнозов — выберу лучший («сброс» — заново)\n"
                "• имя игрока или команды — подробно по матчу")
    if q in ("сброс", "reset pick", "заново"):
        PICK_BUF.clear()
        return "Сравнение очищено. Пересылайте прогнозы — выберу лучший."
    dbs = {"fb": getattr(sc, "db", None), "tt": getattr(tt, "db", None)}
    dbs.update({o.sport: o.db for o in OTHERS})
    ans = pick_best(text, dbs)
    if ans:
        return ans
    if q in ("лесенки", "лесенка", "ladders", "ladder"):
        return (tt.hist.ladder_report() + "\n\n" + lad_report(tt.db)) if getattr(tt, "hist", None) else "Настольный теннис выключен."
    if q in ("автопилот", "autopilot", "самопроверка"):
        if not tt:
            return "Настольный теннис выключен."
        auto_tune(tt)
        return auto_report(tt)
    if q in ("комбо", "combo", "закономерности"):
        return combo_report(tt.db if tt else None)
    if q in ("база", "dbcheck", "проверка базы"):
        return db_check("tt", full=False)
    if q in ("рейтинг", "рейтинг игроков", "rating"):
        if not tt:
            return "Настольный теннис выключен."
        top = sorted(((v[0], k, v[3]) for k, v in tt.rating.r.items() if v[3] >= 10), reverse=True)[:5]
        return (tt.rating.report(tt.learn) + ("\n\nСамые сильные сейчас (по очкам, с учётом формы):\n"
                + "\n".join(f"  {i}. {nm} — {m} матчей" for i, (_, nm, m) in enumerate(top, 1)) if top else ""))
    if q in ("сеты", "по сетам", "номер сета", "setno"):
        return setno_report(tt.db if tt else None)
    if q in ("сравнение", "сравни", "compare", "спорт"):
        return compare_report()
    if q in ("кэфы", "кэф", "коэффициенты", "odds"):
        parts = []
        for route, db in ([("tt", tt.db)] if getattr(tt, "db", None) else []) + ([("fb", sc.db)] if getattr(sc, "db", None) else []) \
                + [(o.sport, o.db) for o in OTHERS] + ([("cyber", CY_REF[0].db)] if CY_REF else []):
            ls = odds_lines(db)
            if ls:
                parts.append(f"💹 {ROUTE_NAMES.get(route, route)}\n" + "\n".join(ls))
        return ("\n\n".join(parts) + "\n\nКэф ниже — заходит чаще, но платит меньше. Важно не «как часто», а ROI: "
                "плюс — значит на этих кэфах сканер зарабатывает.") if parts else "Сыгравших решений с кэфом пока нет."
    if q in ("сводка", "итоги", "серии", "daily"):
        parts = []
        for route, db in ([("fb", sc.db)] if getattr(sc, "db", None) else []) + ([("tt", tt.db)] if getattr(tt, "db", None) else []) + [(o.sport, o.db) for o in OTHERS]:
            if dec_log_rows(db):
                parts.append(f"📊 {ROUTE_NAMES.get(route, route)}\n" + "\n".join(daily_lines(db) + streak_lines(db)))
        return "\n\n".join(parts) or "Сыгравших решений пока нет — сводка появится после первых итогов."
    if q in ("обучение", "learn", "точность") and tt:
        return "📚 🏓 ОБУЧЕНИЕ\n" + tt.learn.stats()
    for o in OTHERS:
        if (o.sport == "hockey" and q in ("хоккей", "hockey")) or \
                (o.sport == "tennis" and q in ("теннис", "большой теннис", "tennis")):
            out, n = sport_view(o, 15)
            return f"{o.icon} Live: {n}\n" + ("\n".join(out) or "нет матчей")
    if q in ("тт", "tt", "настольный", "настольный теннис"):
        out, n = tt_view(tt, 15) if tt else ([], 0)
        return f"🏓 Live: {n}. Сет/матч — шансы 1-го / 2-го игрока\n" + ("\n".join(out) or "нет матчей")
    if q in ("прогноз", "прогнозы", "скоро", "pre"):
        up = [t for t in (list(tt.last.values()) if tt else []) if not t.get("started") and t.get("fc")]
        up.sort(key=lambda t: t.get("start") or 0)
        out = []
        for t in up[:12]:
            fc = t["fc"]
            when = datetime.fromtimestamp(t["start"]).strftime("%H:%M") if t.get("start") else "скоро"
            mark = " ⭐" if fc["elo"] and abs(fc["match"] - fc["mkt"]) >= TT_PRE_EDGE else ""
            out.append(f"{when} {short(t['t1'], 12)}–{short(t['t2'], 12)}{mark}\n   матч {pct(fc['match'])}/"
                       f"{pct(1 - fc['match'])} · сет {pct(fc['set'])} · счёт {fc['dist'][0][0]}"
                       + ("" if fc["elo"] else " ~"))
        return (f"🏓 Скоро начнутся: {len(up)}. ⭐ — мы расходимся с рынком, ~ — только по кэфам\n"
                + ("\n".join(out) or "нет матчей в ближайшие 30 мин"))
    if q in ("футбол", "фут", "fb", "football"):
        out, n = fb_view(sc, 12)
        return f"⚽ Live: {n}. След. гол — хозяева / гости\n" + ("\n".join(out) or "нет матчей")
    parts = []
    for m in list(sc.last.values()):
        if q in (m["t1"] + " " + m["t2"]).lower() and not m.get("_gone"):
            parts.append(f"⚽ {m['minute']}' {m['t1']} {m['s1']}:{m['s2']} {m['t2']}\n{m['league']}\n"
                         + (f"угловые {m['c1']}-{m['c2']}\n" if m["c1"] is not None else "")
                         + fb_prob_line(m) + f"\nП1 {m['p1'] or '-'} · X {m['x'] or '-'} · П2 {m['p2'] or '-'}")
    for t in (list(tt.last.values()) if tt else []):
        if q in (t["t1"] + " " + t["t2"]).lower() and not t.get("started") and t.get("fc"):
            parts.append(f"🏓 {t['t1']} – {t['t2']} (ещё не начался)\n{t['league']}\n" + tt_fc_line(t)
                         + "".join("\n• " + w for w in t["fc"]["why"]))
        if q in (t["t1"] + " " + t["t2"]).lower() and t.get("started") and not t.get("fin"):
            sets = " ".join(f"{a}-{b}" for a, b in t["done"])
            parts.append(f"🏓 {t['t1']} – {t['t2']}\n{t['league']}\nсеты {t['s1']}:{t['s2']} ({sets}) · "
                         f"{t['cur_no']}-й сет {t['cur'][0]}:{t['cur'][1]}\n" + tt_prob_line(t)
                         + "".join("\n• " + w for w in t["pr"].get("why", [])))
    return "\n\n".join(parts[:4]) or "Не нашёл такой live-матч. Напишите «тт» или «футбол»."


def single_instance():
    """Второй экземпляр на этой же машине не запускаем — иначе все сообщения дублируются."""
    try:
        import fcntl
    except ImportError:
        return None
    f = open(os.path.join(DIR, "fonbet.lock"), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Сканер уже запущен на этой машине (например, как служба). Второй не запускаю.\n"
              "Посмотреть: systemctl status scanner   Остановить службу: sudo systemctl stop scanner")
        sys.exit(1)
    return f


STATE_KEEP = 4 * 3600    # состояние старше 4 часов при запуске не подхватываем
STATE_EVERY = 30         # как часто сохранять (с)
CY_MIN = 12          # матчей в базе у КАЖДОГО игрока, после которых шлём прогнозы (до этого — молча учимся)
CY_K = 8             # осторожность рейтинга: столько «средних» матчей подмешано к каждому игроку
CY_DAYS = 7          # рейтинг — по свежим матчам (за 7 дней)


def cy_dur(league):
    """Длина матча в минутах по названию лиги: «2x4 мин», «8 мин», «12 минут»."""
    m = re.search(r"(\d)\s*[xх×]\s*(\d{1,2})", league)
    if m:
        return int(m.group(1)) * int(m.group(2))
    m = re.search(r"(\d{1,2})\s*мин", league.lower())
    return int(m.group(1)) if m else None


CY_REF = []


class CyberScanner:
    """🎮 Киберфутбол 24/7. Рейтинг каждого игрока (ник) по забитым и пропущенным за 7 дней →
    шансы на исход и тотал (распределение Пуассона на оставшееся время) + рынок Фонбета.
    Прогноз — в начале матча и в перерыве, коротко, с решением; итог — с ✅/❌. Пока у игроков мало матчей — молча копит базу."""
    sport, icon = "cyber", "🎮"

    def __init__(self, db, tg):
        self.db, self.tg = db, tg
        db.executescript("""
        CREATE TABLE IF NOT EXISTS cy_match(id INTEGER PRIMARY KEY, ts REAL, league TEXT, dur REAL,
            n1 TEXT, n2 TEXT, g1 INT, g2 INT, p1 REAL, x REAL, p2 REAL, tline REAL, tover REAL, tunder REAL);
        CREATE INDEX IF NOT EXISTS cy_n1 ON cy_match(n1, ts);
        CREATE INDEX IF NOT EXISTS cy_n2 ON cy_match(n2, ts);
        CREATE TABLE IF NOT EXISTS cy_fmt(league TEXT PRIMARY KEY, dur REAL);
        """)
        self.last, self.sent, self.track, self.opens = {}, set(), {}, {}
        self.seen_live, self.rt_ts, self.rt = {}, 0, None

    # --- рейтинг ---
    def ratings(self):
        if self.rt and time.time() - self.rt_ts < 120:
            return self.rt
        rows = self.db.execute("SELECT n1, n2, g1, g2, dur FROM cy_match WHERE ts > ?",
                               (time.time() - CY_DAYS * 86400,)).fetchall()
        st, tot, mins = {}, 0.0, 0.0
        for n1, n2, g1, g2, dur in rows:
            dur = dur or 10
            for a, b, ga, gb in ((n1, n2, g1, g2), (n2, n1, g2, g1)):
                v = st.setdefault(a, [0, 0.0, 0.0, 0.0])   # матчей, забито, пропущено, минут
                v[0] += 1; v[1] += ga; v[2] += gb; v[3] += dur
            tot += g1 + g2; mins += 2 * dur
        mu = tot / mins if mins else 0.25          # голов на игрока в минуту
        self.rt, self.rt_ts = (st, mu), time.time()
        return self.rt

    def lam(self, a, b, minutes):
        st, mu = self.ratings()
        va, vb = st.get(a, [0, 0, 0, 0]), st.get(b, [0, 0, 0, 0])
        k = CY_K * 10
        att = (va[1] + mu * k) / (va[3] + k) / mu if mu else 1
        dfn = (vb[2] + mu * k) / (vb[3] + k) / mu if mu else 1
        return max(0.01, mu * att * dfn * minutes)

    def nmatch(self, n):
        v = self.ratings()[0].get(n)
        return v[0] if v else 0

    def probs(self, m, dur, el):
        rem = max(0.0, dur - (el or 0))
        l1, l2 = self.lam(m["n1"], m["n2"], rem), self.lam(m["n2"], m["n1"], rem)
        g = [[pois(i, l1) * pois(j, l2) for j in range(16)] for i in range(16)]
        w1 = sum(g[i][j] for i in range(16) for j in range(16) if m["s1"] + i > m["s2"] + j)
        w2 = sum(g[i][j] for i in range(16) for j in range(16) if m["s1"] + i < m["s2"] + j)
        out = {"w1": w1, "x": max(0.0, 1 - w1 - w2), "w2": w2, "mean": m["s1"] + m["s2"] + l1 + l2}
        if m.get("tline") is not None:
            need = m["tline"] - (m["s1"] + m["s2"])
            out["over"] = 1 - sum(pois(k, l1 + l2) for k in range(int(math.floor(need)) + 1)) if need > 0 else 1.0
        return out

    # --- поток ---
    def dur_of(self, m):
        d = cy_dur(m["league"])
        if d:
            return d
        r = self.db.execute("SELECT dur FROM cy_fmt WHERE league=?", (m["league"],)).fetchone()
        return r[0] if r and r[0] and r[0] >= 4 else 10

    def process(self, line):
        ms = line.cyber_matches()
        live_ids = set()
        now = time.time()
        for m in ms:
            if not m["live"]:
                if m["p1"] and m["p2"]:
                    self.opens[m["id"]] = (m["p1"], m["x"], m["p2"], m["tline"], m["tover"], m["tunder"])
                continue
            live_ids.add(m["id"])
            self.seen_live.setdefault(m["id"], now)
            if m["el"] is None:
                m["el"] = (now - self.seen_live[m["id"]]) / 60
            if m["id"] not in self.opens and m["p1"] and m["p2"] and m["el"] < 1.5:
                self.opens[m["id"]] = (m["p1"], m["x"], m["p2"], m["tline"], m["tover"], m["tunder"])
            self.last[m["id"]] = dict(m, seen=now)
            dur = self.dur_of(m)
            stage = 1 if m["el"] < dur * 0.15 else 2 if "перерыв" in m["comment"].lower() or dur * 0.45 <= m["el"] < dur * 0.6 else 0
            if stage and (m["id"], stage) not in self.sent:
                self.forecast(m, dur, stage)
        for mid in [k for k, v in self.last.items() if k not in live_ids and now - v["seen"] > 45]:
            self.finish(self.last.pop(mid))
            self.seen_live.pop(mid, None)
        if len(self.opens) > 3000:
            self.opens.clear()
        self.db.commit()

    def forecast(self, m, dur, stage):
        self.sent.add((m["id"], stage))
        if len(self.sent) > 20000:
            self.sent.clear()
        if min(self.nmatch(m["n1"]), self.nmatch(m["n2"])) < CY_MIN:
            return                      # мало данных по игрокам — учимся молча
        pr = self.probs(m, dur, m["el"])
        cands = []
        if m["p1"] and m["p2"] and m["x"]:
            inv = [1 / m["p1"], 1 / m["x"], 1 / m["p2"]]
            mk = [v / sum(inv) for v in inv]
            mod = [pr["w1"], pr["x"], pr["w2"]]
            q = [BLEND * a + (1 - BLEND) * b for a, b in zip(mod, mk)]
            names = (m["n1"], "ничья", m["n2"])
            odds = (m["p1"], m["x"], m["p2"])
            i = max(range(3), key=lambda j: q[j])
            cands.append((f"исход — {names[i]}", q[i], 3, ("m3", i), odds[i], mod[i]))
            dg = dog3(q, odds, names, "исход", lambda j: ("m3", j))
            if dg:
                cands[-1] = dg
        if pr.get("over") is not None and m["tover"] and m["tunder"]:
            mk = (1 / m["tover"]) / (1 / m["tover"] + 1 / m["tunder"])
            q = BLEND * pr["over"] + (1 - BLEND) * mk
            cands.append(tot2("тотал", m["tline"], q, m["tover"], m["tunder"], pr["over"]))
        if not cands:
            return
        cands = calib_cands(self.db, cands)
        decs = [d for d in (decide([c], db=self.db) for c in cands) if d]
        if not decs:
            return
        when = "старт" if stage == 1 else "перерыв"
        rows = []
        for d in decs:
            odd = f" @ {d['odd']}" if d.get("odd") else ""
            rows.append(f"{d['label'][0].upper() + d['label'][1:]}: {pct(d['p'])}{odd} → {DEC_ICON[d['lvl']]}")
        text = (f"🎮 {m['t1']} – {m['t2']} · {m['s1']}:{m['s2']}, {when} ({dur:g} мин)\n"
                f"ждём голов ~{pr['mean']:.1f}\n" + "\n".join(rows))
        emit(f"[🎮 ПРОГНОЗ] {text}")
        if not all(is_quiet(d) for d in decs):
            self.tg.send(text, route="cyber")
        tr = self.track.setdefault(m["id"], {"dec": [], "t": f"{m['t1']} – {m['t2']}"})
        tr["dec"] = dec_merge(tr["dec"], decs)

    def finish(self, m):
        dur = self.dur_of(m)
        if (m["el"] or 0) < dur * 0.8:
            self.track.pop(m["id"], None)
            return                      # матч пропал рано — не знаем итога
        if not cy_dur(m["league"]):
            r = self.db.execute("SELECT dur FROM cy_fmt WHERE league=?", (m["league"],)).fetchone()
            d0 = max(r[0] if r else 0, round(m["el"]))
            self.db.execute("INSERT OR REPLACE INTO cy_fmt VALUES(?,?)", (m["league"], d0))
        o = self.opens.pop(m["id"], None) or (None,) * 6
        self.db.execute("INSERT OR IGNORE INTO cy_match VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (m["id"], time.time(), m["league"], dur, m["n1"], m["n2"], m["s1"], m["s2"], *o))
        self.rt_ts = 0
        tr = self.track.pop(m["id"], None)
        if not tr or not tr["dec"]:
            return
        g1, g2 = m["s1"], m["s2"]

        def ok(key):
            if key[0] == "m3":
                return (g1 > g2, g1 == g2, g1 < g2)[key[1]]
            if key[0] == "tot":
                return (g1 + g2 > key[1]) == (key[2] == "ТБ")
            return None
        lines = []
        for d in tr["dec"]:
            y = ok(d["key"])
            if y is None:
                continue
            dec_log_add(self.db, d, y)
            dec_roi_add(self.db, d.get("rule", "p"), d, y)
            alt = d.get("alt")
            if alt and ok(alt["key"]) is not None:
                dec_roi_add(self.db, alt.get("rule", "ev"), alt, ok(alt["key"]))
            if not is_quiet(d):
                lines.append(f"Решение было: {dec_head(d)} → {'✅ зашло' if y else '❌ не зашло'}")
        if not lines:
            return
        good = all("✅" in x for x in lines)
        text = (f"{'✅' if good else '❌'} 🎮 ИТОГ · {m['t1']} – {m['t2']} {g1}:{g2}\n" + "\n".join(lines))
        emit(text)
        self.tg.send(text, route="cyber")

    def report(self):
        n = self.db.execute("SELECT COUNT(*) FROM cy_match").fetchone()[0]
        st, mu = self.ratings()
        ready = sum(1 for v in st.values() if v[0] >= CY_MIN)
        return (f"🎮 Киберфутбол: матчей в базе {n}, игроков {len(st)}, из них с {CY_MIN}+ матчами — {ready}; "
                f"в среднем {mu * 10:.2f} гола на игрока за 10 мин")


PERSIST = {   # что помнить между перезапусками: обещанные прогнозы и всё, что нужно для их итога
    "fb": ("track", "ah_sent", "ht_score", "fc_sent", "alerts", "last", "goal_ts"),
    "tt": ("track", "fired", "fire_pick", "settot", "last", "p0", "cps", "cdef", "total_bet"),
    "other": ("track", "ah_sent", "snaps", "p_open", "tn_bo5", "reg", "anchor", "gone", "last"),
    "cyber": ("last", "sent", "track", "opens"),
}


def err_where(e):
    """Где упало: функция и строка (для журнала)."""
    import traceback
    tb = traceback.extract_tb(e.__traceback__)
    return " ← ".join(f"{f.name}:{f.lineno}" for f in tb[-3:][::-1]) if tb else "?"


def state_path(name):
    return os.path.join(DIR, f"state_{name}.pkl")


def state_save(obj, name, attrs):
    import pickle
    try:
        tmp = state_path(name) + ".tmp"
        with open(tmp, "wb") as f:
            pickle.dump({a: getattr(obj, a) for a in attrs if hasattr(obj, a)}, f)
        os.replace(tmp, state_path(name))
    except Exception as e:
        LOG.append(f"{datetime.now():%H:%M} ⚠️ сохранение {name}: {e!r}"[:90])


def state_load(obj, name, attrs):
    """После перезапуска (обновление, сбой) — продолжаем следить за начатыми матчами и присылаем их итоги."""
    import pickle
    path = state_path(name)
    if not os.path.exists(path) or time.time() - os.path.getmtime(path) > STATE_KEEP:
        return 0
    try:
        with open(path, "rb") as f:
            d = pickle.load(f)
    except Exception:
        return 0
    for a in attrs:
        if a in d and hasattr(obj, a):
            setattr(obj, a, d[a])
    return len(d.get("track") or {})


def run():
    _lock = single_instance()
    cfg, db = load_cfg(), db_open("football")
    tg = TGRouter(cfg)
    TG_REF[:] = [tg]
    hl = Highlightly(cfg) if cfg.get("hl_key") else None
    global DOSSIER
    DOSSIER = Dossier(cfg) if cfg.get("as_key") else None
    feed, line, sc = Feed(), Line(), Scanner(db, tg, hl)
    on = set(cfg.get("sports") or ("fb", "tt", "hockey", "tennis"))
    fb_on = "fb" in on
    tt = TTScanner(db_open("tt"), tg) if TT_ON and "tt" in on else None
    if "cyber" not in (cfg.get("sports_offered") or []):
        on.add("cyber")          # киберфутбол появился позже — включён, пока его не выключат в setup
    others = [SportScanner(k, db_open(k), tg) for k, v in SPORTS_ON.items() if v and k in on]
    cy = CyberScanner(db_open("cyber"), tg) if "cyber" in on else None
    CY_REF[:] = [cy] if cy else []
    print("Включено: " + ", ".join(ROUTE_NAMES[r] for r in SPORT_ROUTES if r in on))
    OTHERS[:] = others
    persist = ([(sc, "fb", PERSIST["fb"])] if fb_on else []) + ([(tt, "tt", PERSIST["tt"])] if tt else []) \
        + [(o, o.sport, PERSIST["other"]) for o in others] + ([(cy, "cyber", PERSIST["cyber"])] if cy else [])
    restored = {name: state_load(obj, name, attrs) for obj, name, attrs in persist}
    if any(restored.values()):
        print("Продолжаю следить после перезапуска: " +
              ", ".join(f"{ROUTE_NAMES.get(k, k)} — {v}" for k, v in restored.items() if v))

    def save_all(*_):
        for obj, name, attrs in persist:
            state_save(obj, name, attrs)

    def on_term(*_):
        save_all()
        sys.exit(0)
    import signal
    signal.signal(signal.SIGTERM, on_term)     # systemctl restart/stop — сначала сохраняемся
    if hl:
        print(f"Highlightly подключён, осталось запросов сегодня: {hl.left()}")
    if DOSSIER:
        print(f"Досье api-sports подключено: футбол — осталось {DOSSIER.left('football')}, хоккей — {DOSSIER.left('hockey')} запросов")
    print(f"{C['B']}Сканер Фонбета запущен. Обновление {'без перерыва' if INTERVAL == 0 else f'каждые {INTERVAL} с'}. Ctrl+C — выход.{C['x']}")
    tg.send("✅ Сканер запущен. Напишите мне «тт», «футбол» или имя игрока/команды — пришлю шансы.")
    tg.listen(lambda text: main_call(lambda: bot_answer(text, sc, tt)))
    last_status, last_board, fails = 0, 0, 0
    last_clean, last_save = 0, time.time()
    while True:
        t0 = time.time()
        main_jobs()
        try:
            d, full = feed.fetch()
            line.apply(d, full)
            matches = line.matches() if fb_on else []
            if fb_on:
                try:
                    sc.process(matches)
                except Exception as e:
                    LOG.append(f"{datetime.now():%H:%M} ⚠️ футбол: {e!r} @ {err_where(e)}"[:160])
            try:
                if fb_on:
                    sc.pre(line.matches(upcoming=True))
            except Exception as e:
                LOG.append(f"{datetime.now():%H:%M} ⚠️ прогноз футбола: {e!r}"[:90])
            if tt:
                try:
                    tt.process(line)
                except Exception as e:
                    LOG.append(f"{datetime.now():%H:%M} ⚠️ теннис: {e!r} @ {err_where(e)}"[:160])
            for o in others:
                try:
                    o.process(line)
                except Exception as e:
                    LOG.append(f"{datetime.now():%H:%M} ⚠️ {o.icon}: {e!r} @ {err_where(e)}"[:160])
            if cy:
                try:
                    cy.process(line)
                except Exception as e:
                    LOG.append(f"{datetime.now():%H:%M} ⚠️ 🎮: {e!r} @ {err_where(e)}"[:160])
            fails = 0
            if time.time() - last_save > STATE_EVERY:
                last_save = time.time()
                save_all()
            try:
                auto_step(tt, tg)
            except Exception as e:
                LOG.append(f"{datetime.now():%H:%M} ⚠️ автопилот: {e!r} @ {err_where(e)}"[:160])
            try:
                daily_send(cfg, tg, ([("fb", sc.db)] if fb_on else []) + ([("tt", tt.db)] if tt else [])
                           + [(o.sport, o.db) for o in others] + ([("cyber", cy.db)] if cy else []))
            except Exception as e:
                LOG.append(f"{datetime.now():%H:%M} ⚠️ сводка: {e!r}"[:90])
            if time.time() - last_clean > 86400:
                last_clean = time.time()
                for d_ in [sc.db] + ([tt.db] if tt else []) + [o.db for o in others] + ([cy.db] if cy else []):
                    db_retention(d_, tt=bool(tt) and d_ is tt.db)
            if BOARD and time.time() - last_board >= BOARD_EVERY:
                last_board = time.time()
                print(render_board(sc, tt, feed), flush=True)
            elif not BOARD and time.time() - last_status > 60:
                last_status = time.time()
                ntt = sum(1 for t in tt.last.values() if t["started"] and not t["fin"]) if tt else 0
                trk = " · жду итогов: " + ", ".join(f"{n} {len(getattr(o, 'track', {}))}" for o, n, _ in persist)
                print(f"— {datetime.now():%H:%M:%S}{trk} · live-футбол: {len(matches)}, настольный теннис: {ntt}, "
                      f"трафик: {feed.data_kb / 1024:.1f} МБ")
        except KeyboardInterrupt:
            save_all()
            raise
        except Exception as e:
            fails += 1
            wait = min(60, 5 * fails)
            print(f"{C['y']}{e} — повтор через {wait} с{C['x']}")
            LOG.append(f"{datetime.now():%H:%M} ⚠️ Фонбет: {str(e)[:60]}")
            if fails == 6:
                tg.send(f"⚠️ Сканер: Фонбет не отвечает ({e})")
            if fails % 6 == 0:                    # автопилот: пересоздаём подключение (новый адрес линии)
                try:
                    feed = Feed()
                    AUTO["feed_resets"] += 1
                except Exception:
                    pass
            time.sleep(wait)
            continue
        if INTERVAL > 0:
            time.sleep(max(0, INTERVAL - (time.time() - t0)))
        elif not feed.changed:
            time.sleep(IDLE_GAP)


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
        tg = Telegram(load_cfg())   # основной бот; все боты проверяет команда tg
        cid = tg.chat_id()
        if not cid:
            print(f"{C['y']}   Напишите своему боту любое сообщение и повторите test.{C['x']}")
        else:
            tg.api("sendMessage", chat_id=cid, text="✅ Тест: сканер Фонбета на связи")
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
    print("CLV > 0 стабильно — главный признак, что модель обыгрывает рынок.")
    print("О ROI можно судить от ~300 ставок; на 30–50 ставках это в основном везение.")


def other_reports():
    print(f"\n{C['B']}🏓 Настольный теннис (fonbet_tt.db){C['x']}")
    report_bets(db_open("tt"))
    for k, icon in (("hockey", "🏒 Хоккей"), ("tennis", "🎾 Большой теннис")):
        db = db_open(k)
        rows = db.execute("SELECT kind, COUNT(*) FROM signals GROUP BY kind").fetchall()
        n = db.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
        print(f"\n{C['B']}{icon} (fonbet_{k}.db){C['x']}: матчей {n}, сигналы: "
              + (", ".join(f"{a} {b}" for a, b in rows) or "пока нет"))


def goal_report(db):
    rows = db.execute("SELECT g10, rate, corners, odrop, minute, rc, goal10 FROM fb_obs WHERE goal10 IS NOT NULL").fetchall()
    print(f"\n⚽ Прогноз гола за 10 мин — проверено случаев: {len(rows)}")
    if len(rows) < 50:
        print("   Мало данных: каждую минуту каждого матча сканер записывает прогноз и через 10 мин проверяет.")
        return
    gm = GoalModel(db)
    print("   Шанс (букмекер)   случаев   гол был   обученная модель говорила")
    for lo in (0, .1, .2, .3, .4, .5):
        b = [r for r in rows if lo <= r[0] < lo + .1 or (lo == .5 and r[0] >= .5)]
        if len(b) < 10:
            continue
        act = sum(r[6] for r in b) / len(b)
        lm = sum(gm.predict(*r[:6]) for r in b) / len(b) if gm.ready() else None
        print(f"   {lo * 100:3.0f}–{(lo + .1) * 100 if lo < .5 else 100:.0f}%        {len(b):6}   {act * 100:5.0f}%"
              + (f"      {lm * 100:.0f}%" if lm is not None else ""))
    if gm.ready():
        names = ["база", "шанс букмекера", "темп по кэфам", "угловые за 10 мин", "падение кэфа", "минута", "удаление"]
        print("   Чему научилась модель (вес; 0 — признак не помогает):")
        for nm, w0, w in zip(names[1:], GoalModel.PRIOR[1:], gm.w[1:]):
            print(f"     {nm:<18} {w:+.2f}")
    print("   Хорошо, если «гол был» близко к шансу. Если обученная модель ближе к факту, чем букмекер — она полезна.")


def daily_cmd():
    for route, name in (("fb", "football"), ("tt", "tt"), ("hockey", "hockey"), ("tennis", "tennis")):
        if not os.path.exists(db_path(name)):
            continue
        db = db_open(name)
        if dec_log_rows(db):
            print(f"\n📊 {ROUTE_NAMES[route]}")
            print("\n".join(daily_lines(db) + streak_lines(db)))


def report():
    db = db_open("football")
    now = time.time()
    rows = db.execute("""SELECT s.kind, s.side, s.s1, s.s2, m.s1, m.s2 FROM signals s
                         JOIN matches m ON m.id = s.id
                         WHERE m.last_ts < ? AND s.kind IN ('ТБ', 'ТМ', 'УГЛОВЫЕ', 'КЭФ', 'ПЕРЕВЕС', 'ГОЛ НАЗРЕВАЕТ')""",
                      (now - 900,)).fetchall()
    res = {}
    for kind, side, a1, a2, f1, f2 in rows:
        more = f1 + f2 > a1 + a2
        if kind == "ТМ":
            ok = not more
        elif kind in ("ТБ", "ГОЛ НАЗРЕВАЕТ"):
            ok = more
        else:
            ok = (f1 > a1) if side == "home" else (f2 > a2)
        w, n = res.get(kind, (0, 0))
        res[kind] = (w + ok, n + 1)
    if not res:
        print("Пока нет завершённых матчей с сигналами.")
        goal_report(db)
        report_bets(db)
        other_reports()
        return
    print("Сигнал       зашло / всего")
    for k, (w, n) in sorted(res.items()):
        print(f"{k:<12} {w} / {n}  ({w / n * 100:.0f}%)")
    print("ТБ/ГОЛ НАЗРЕВАЕТ — был ещё гол; ТМ — голов больше не было; УГЛОВЫЕ/КЭФ/ПЕРЕВЕС — забила эта команда.")
    print("Итоговый счёт берётся по последнему увиденному — держите сканер до конца матчей.")
    n = db.execute("SELECT COUNT(*) FROM ticks").fetchone()[0]
    print(f"В базе записей: {n}")
    goal_report(db)
    report_bets(db)
    other_reports()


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
    cur = cfg.get("sports") or list(SPORT_ROUTES)
    names = {"fb": "футбол", "tt": "тт", "hockey": "хоккей", "tennis": "теннис", "cyber": "кибер"}
    cfg["sports_offered"] = list(SPORT_ROUTES)
    v = input(f"Какие виды спорта сканировать: футбол, тт, хоккей, теннис, кибер (через пробел; сейчас: "
              f"{' '.join(names[r] for r in cur)}): ").strip().lower().replace(",", " ")
    if v:
        back = {n: r for r, n in names.items()} | {"настольный": "tt", "футбол": "fb", "киберфутбол": "cyber"}
        sel = [back[w] for w in v.split() if w in back]
        if sel:
            cfg["sports"] = sel
        else:
            print(f"{C['y']}Не понял — оставляю как есть.{C['x']}")
    v = input(f"Режим нагрузки: макс / норма / эконом (сейчас: {cfg.get('load', 'макс')}; "
              f"если телефон греется или тормозит — норма или эконом): ").strip().lower()
    if v in LOAD_MODES:
        cfg["load"] = v
    elif v:
        print(f"{C['y']}Не понял — оставляю как есть.{C['x']}")
    bots = cfg.setdefault("bots", {})
    print("\nОтдельный бот для каждого вида спорта (Enter — оставить как есть; «-» — убрать, слать основным):")
    for r in BOT_ROUTES:
        t = input(f"  Бот для «{ROUTE_NAMES[r]}»{' (задан)' if bots.get(r) else ''}: ").strip()
        if t == "-":
            bots.pop(r, None)
            (cfg.get("chats") or {}).pop(r, None)
        elif t:
            if ":" in t:
                if bots.get(r) != t:
                    (cfg.get("chats") or {}).pop(r, None)   # группу привяжете заново командой новому боту
                bots[r] = t
            else:
                print(f"{C['y']}  Не похоже на токен — пропускаю.{C['x']}")
    print()
    k = input(f"Ключ Highlightly{' (уже задан)' if cfg.get('hl_key') else ''}: ").strip()
    if k:
        cfg["hl_key"] = k
    k = input(f"Ключ API-Football / api-sports (досье: травмы, форма, очные){' (уже задан)' if cfg.get('as_key') else ''}"
              f" («-» — убрать): ").strip()
    if k == "-":
        cfg.pop("as_key", None)
    elif k:
        cfg["as_key"] = k
    b = input(f"Ваш банк в рублях [{cfg.get('bank', BANK)}]: ").strip().replace(" ", "")
    if b:
        try:
            cfg["bank"] = float(b)
        except ValueError:
            print(f"{C['y']}Не число — банк не изменён.{C['x']}")
    save_cfg(cfg)
    print(f"{C['g']}Сохранено (только на этом телефоне, в fonbet_cfg.json).{C['x']}")


HL_BASE = "https://soccer.highlightly.net"
DOSSIER = None     # Dossier — создаётся в run(), если задан ключ api-sports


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


def tg_check():
    cfg = load_cfg()
    print(f"Чат (ваш личный): {cfg.get('chat_id') or 'ещё не известен'}")
    bots = [("основной", TG_TOKEN, None)]
    for r, t in (cfg.get("bots") or {}).items():
        if t and t != TG_TOKEN and r in BOT_ROUTES:
            bots.append((ROUTE_NAMES[r], t, r))
    chats = cfg.get("chats") or {}
    for nm, tok, r in bots:
        print(f"\n== Бот: {nm}")
        if not tok:
            print(f"{C['r']}токен НЕ задан — выполните setup{C['x']}")
            continue
        tg = Telegram.__new__(Telegram)
        tg.cfg, tg.token = cfg, tok
        try:
            me = tg.api("getMe").get("result") or {}
            print(f"{C['g']}getMe: ок @{me.get('username')}{C['x']}")
        except urllib.error.HTTPError as e:
            print(f"{C['r']}getMe: ошибка {e.code} {e.read().decode()[:200]} — токен неверный?{C['x']}")
            continue
        except Exception as e:
            print(f"{C['r']}getMe: нет связи с Telegram ({e}){C['x']}")
            continue
        if not cfg.get("chat_id"):
            try:
                res = tg.api("getUpdates", offset=-1).get("result") or []
                ch = (res[-1].get("message") or {}).get("chat", {}) if res else {}
                if ch.get("type") == "private":
                    cfg["chat_id"] = ch["id"]
                    save_cfg(cfg)
                    print(f"{C['g']}Нашёл ваш чат: {ch['id']}{C['x']}")
            except Exception:
                pass
        if not cfg.get("chat_id"):
            print(f"{C['y']}Напишите этому боту любое сообщение и повторите: python3 fonbet_scanner.py tg{C['x']}")
            continue
        targets = [("личный чат", cfg["chat_id"])]
        for rr in ([r] if r else [x for x in BOT_ROUTES if x not in (cfg.get("bots") or {})]):
            if chats.get(rr):
                targets.append((f"группа «{ROUTE_NAMES.get(rr, '🔥 важное')}»", chats[rr]))
        for where, cid in targets:
            try:
                tg.api("sendMessage", chat_id=cid, text=f"✅ Проверка связи: бот «{nm}» → {where}")
                print(f"{C['g']}{where}: сообщение отправлено{C['x']}")
            except urllib.error.HTTPError as e:
                d = e.read().decode()[:200]
                hint = " → нажмите Start в этом боте" if where == "личный чат" else " → добавьте бота в группу"
                print(f"{C['r']}{where}: ошибка {e.code} {d}{hint if e.code in (400, 403) else ''}{C['x']}")
            except Exception as e:
                print(f"{C['r']}{where}: нет связи ({e}){C['x']}")
    print("\nКуда что приходит:")
    for rr, nm in ROUTE_NAMES.items():
        if rr == "hot" and not chats.get(rr):
            continue
        own = "свой бот" if (cfg.get("bots") or {}).get(rr) else "основной бот"
        print(f"  {nm}: {own} → {'своя группа' if chats.get(rr) else 'личный чат'}")


KEEP_SIGNALS, KEEP_TT_PRED, KEEP_TT_CB = 30, 60, 90     # дней: журнал сигналов, прогнозы для обучения, камбэки


def db_retention(db, tt=False):
    """Раз в сутки: убрать то, что уже не нужно (обучение берёт последние дни), индексы для быстрых выборок,
    оптимизация. База не разрастается, а сканер не замедляется со временем."""
    now = time.time()
    jobs = [("DELETE FROM ticks WHERE ts < ?", KEEP_DAYS), ("DELETE FROM signals WHERE ts < ?", KEEP_SIGNALS)]
    if tt:
        jobs += [("DELETE FROM tt_pred WHERE ts < ?", KEEP_TT_PRED), ("DELETE FROM tt_cb2 WHERE ts < ?", KEEP_TT_CB)]
    for q, days in jobs:
        try:
            db.execute(q, (now - days * 86400,))
        except sqlite3.Error:
            pass
    for tb in ("signals", "dec_log", "lad_dec", "settot_log", "fire_log", "tt_cb2"):
        try:
            db.execute(f"CREATE INDEX IF NOT EXISTS {tb}_ts ON {tb}(ts)")
        except sqlite3.Error:
            pass
    try:
        db.commit()
        db.execute("PRAGMA optimize")
    except sqlite3.Error:
        pass


def clean_db(quiet=False):
    """Удалить старые тики (история кэфов) и сжать базы — сканер работает быстрее, файл меньше."""
    cut = time.time() - KEEP_DAYS * 86400
    for name in ("football", "tt", "hockey", "tennis"):
        path = os.path.join(DIR, f"fonbet_{name}.db")
        if not os.path.exists(path):
            continue
        before = os.path.getsize(path)
        db = sqlite3.connect(path)
        try:
            n = db.execute("DELETE FROM ticks WHERE ts < ?", (cut,)).rowcount
            db.commit()
            if not quiet:
                db.execute("VACUUM")
        except sqlite3.Error:
            n = 0
        db.close()
        if not quiet:
            print(f"{name}: удалено старых записей {n}, файл {before / 1e6:.1f} → {os.path.getsize(path) / 1e6:.1f} МБ")


def learn_report():
    db = db_open("tt")
    rt = TTRating(db)
    rt.tune_ts = time.time()
    L = TTLearn(db, rt, backfill=False)
    print("📚 Самообучение — настольный теннис\n" + L.stats() + "\n" + rt.report(L))


def db_check(name="tt", full=True):
    """Проверка базы: цела ли, размер, сколько записей и за какой срок, не застряли ли прогнозы без итога."""
    path = db_path(name)
    if not os.path.exists(path):
        return f"🗄 База {name}: нет файла"
    db = db_open(name)
    wal = path + "-wal"
    out = [f"🗄 База {name}: {os.path.getsize(path) / 1e6:.1f} МБ"
           + (f" (+ журнал записи {os.path.getsize(wal) / 1e6:.1f} МБ)" if os.path.exists(wal) else "")
           + f", режим {db.execute('PRAGMA journal_mode').fetchone()[0]}"]
    if full:
        try:
            r = db.execute("PRAGMA quick_check").fetchone()[0]
            out.append("Целостность: " + ("✅ в порядке" if r == "ok" else f"❌ {r}"))
        except sqlite3.Error as e:
            out.append(f"Целостность: ❌ {e}")
    now = time.time()
    for tb in ("tt_pred", "tt_hist", "tt_cb2", "dec_log", "lad_dec", "fire_log", "settot_log", "signals", "bets", "ticks"):
        try:
            n, lo, hi = db.execute(f"SELECT count(*), min(ts), max(ts) FROM {tb}").fetchone()
        except sqlite3.Error:
            continue
        if n:
            out.append(f"  {tb}: {n} записей за {(hi - lo) / 86400:.1f} дн., последняя {(now - hi) / 60:.0f} мин назад")
    try:
        stuck = db.execute("SELECT count(*) FROM tt_pred WHERE y IS NULL AND kind IN ('set','next') AND ts < ? AND ts > ?",
                           (now - 3 * 3600, now - 2 * 86400)).fetchone()[0]
        tot = db.execute("SELECT count(*) FROM tt_pred WHERE kind IN ('set','next') AND ts < ? AND ts > ?",
                         (now - 3 * 3600, now - 2 * 86400)).fetchone()[0]
        if tot:
            out.append(f"Прогнозы на сет без итога (старше 3 ч): {stuck} из {tot} ({stuck / tot:.0%}) — "
                       + ("норма (матч пропал или прервался)" if stuck / tot < 0.1 else "❗ много — итоги теряются"))
        nul = db.execute("SELECT count(*) FROM tt_pred WHERE c11 IS NULL AND kind IN ('set','next')").fetchone()[0]
        if nul:
            out.append(f"Прогнозы без рейтинга игроков: {nul} (старые, до рейтинга)")
    except sqlite3.Error:
        pass
    return "\n".join(out)


def export_report():
    """Полный отчёт о себе для разбора и улучшений (выкладывается в ветку reports): без ключей и токенов."""
    class _T:
        pass
    t = _T()
    t.db = db_open("tt")
    t.hist, t.rating = SetHistory(t.db), TTRating(t.db)
    t.rating.tune_ts = time.time()          # отчёт не настраивает рейтинг и не пишет в базу — это делает сам сканер
    t.learn = TTLearn(t.db, t.rating, backfill=False)
    auto_tune(t)
    parts = [f"# Отчёт сканера · {datetime.now():%Y-%m-%d %H:%M}", "## Автопилот", auto_report(t),
             "## Сеты по номеру", setno_report(t.db), "## Комбо 2-го и 3-го сета", combo_report(t.db), "## Лесенки по ставкам", lad_report(t.db),
             "## Обучение", t.learn.stats(),
             "## Сравнение видов спорта", compare_report(),
             "## База", db_check("tt")]
    try:
        parts += ["## Кэфы", "\n".join(odds_lines(t.db))]
    except Exception as e:
        parts.append(f"(кэфы: {e!r})")
    print("\n\n".join(str(x) for x in parts))


def autopilot_cli():
    class _T:
        pass
    t = _T()
    t.db = db_open("tt")
    t.hist, t.rating = SetHistory(t.db), TTRating(t.db)
    t.rating.tune_ts = time.time()
    t.learn = TTLearn(t.db, t.rating, backfill=False)
    auto_tune(t)
    print(auto_report(t))


COMBO_MARGIN = 1.07   # примерная маржа Фонбета на сет: кэф ≈ 1 / (шанс × 1.07)


def combo_report(db=None, sets=(2, 3), min_n=40):
    """Закономерности 2-го и 3-го сета: по лигам (зал и все залы), ходу прошлых сетов и разнице очков
    в прошлом сете — всё глазами фаворита Фонбета на этот сет. Сравнивает, как часто фаворит берёт сет,
    с тем, что обещал его кэф. Комбо считается найденным, только если перевес держится на обеих половинах
    истории (старой и свежей) и сильнее случайного (z ≥ 3.5: сочетаний сотни, слабее — бывает и случайно)."""
    db = db or db_open("tt")
    try:
        rows = db.execute("SELECT h.league, h.seq, h.sets, p.stage, p.pk, h.ts FROM tt_hist h "
                          "JOIN tt_pred p ON p.id = h.id AND p.kind = 'set' "
                          "WHERE p.stage IN (%s) AND p.pk IS NOT NULL AND p.pk > 0.05 AND p.pk < 0.95 "
                          "ORDER BY h.ts" % ",".join(str(k) for k in sets)).fetchall()
    except sqlite3.Error as e:
        return f"🧩 Комбо: нет данных ({e})"
    if not rows:
        return "🧩 Комбо 2-го и 3-го сета: в базе пока нет законченных матчей с кэфом на эти сеты."
    groups = {}
    half_ts = rows[len(rows) // 2][5]
    for lg, seq, sc, k, pk, ts in rows:
        k = int(k)
        if not seq or len(seq) < k:
            continue
        fav = "1" if pk >= 0.5 else "2"
        pf = pk if fav == "1" else 1 - pk
        y = 1 if seq[k - 1] == fav else 0
        prev = "".join("В" if c == fav else "П" for c in seq[:k - 1])
        try:
            a, b = (int(x) for x in sc.split()[k - 2].split("-"))
            gap = abs(a - b)
            close = "на балансе (≤2)" if gap <= 2 else ("разгром (≥6)" if gap >= 6 else "средний (3–5)")
        except Exception:
            close = None
        fam = league_family(lg) or lg
        keys = [("все лиги", prev, None), (fam, prev, None)]
        if lg != fam:
            keys.append((lg, prev, None))
        if close:
            keys += [("все лиги", prev, close), (fam, prev, close)]
        for lgk, pv, cl in keys:
            g = groups.setdefault((k, lgk, pv, cl), [0, 0, 0.0, 0.0, [0, 0, 0.0], [0, 0, 0.0]])
            g[0] += 1
            g[1] += y
            g[2] += pf
            g[3] += pf * (1 - pf)
            half = g[4] if ts < half_ts else g[5]
            half[0] += 1
            half[1] += y
            half[2] += pf

    def roi(n, w, pf_sum, side):
        # ROI ставки на фаворита (side=1) или андердога (side=0) по примерному кэфу Фонбета
        pf = pf_sum / n
        if side:
            odd = 1 / (pf * COMBO_MARGIN)
            return (w * odd - n) / n, odd
        odd = 1 / ((1 - pf) * COMBO_MARGIN)
        return ((n - w) * odd - n) / n, odd

    found, watch, seen = [], [], set()
    for (k, lgk, pv, cl), (n, w, pfs, var, h1, h2) in sorted(groups.items(), key=lambda x: "(все залы)" not in x[0][1]):
        if n < min_n or var <= 0 or (k, pv, cl, n, w) in seen:
            continue   # зал, в котором все матчи лиги, — дубль строки «все залы»
        seen.add((k, pv, cl, n, w))
        diff = w - pfs
        z = diff / var ** 0.5
        d1 = h1[1] - h1[2] if h1[0] else 0
        d2 = h2[1] - h2[2] if h2[0] else 0
        both = h1[0] >= 15 and h2[0] >= 15 and d1 * diff > 0 and d2 * diff > 0
        side = 1 if diff > 0 else 0
        r, odd = roi(n, w, pfs, side)
        who = "фаворит" if side else "андердог"
        name = f"{k}-й сет · {lgk} · до этого фаворит: {pv or '—'}" + (f" · прошлый сет {cl}" if cl else "")
        line = (f"{name}\n   {n} матч., фаворит взял {w / n:.0%} при обещанных кэфом {pfs / n:.0%} → "
                f"выгоднее {who} @ ~{odd:.2f}, ROI ≈ {r:+.0%} · z {z:+.1f}"
                + (" · держится на старой и свежей половине" if both else " · на половинах не держится"))
        (found if abs(z) >= 3.5 and both and r > 0 else watch).append((abs(z), r, line))
    found.sort(reverse=True)
    watch.sort(reverse=True)
    out = [f"🧩 КОМБО 2-го и 3-го сета · {len(rows)} сетов с кэфом Фонбета",
           "Всё глазами фаворита Фонбета на этот сет: В — фаворит взял прошлый сет, П — проиграл. "
           "Кэф оценён по шансу Фонбета с маржой ~7%."]
    for k in sets:
        base = groups.get((k, "все лиги", None, None))
        tot = [g for kk, g in groups.items() if kk[0] == k and kk[1] == "все лиги" and kk[3] is None]
        n = sum(g[0] for g in tot)
        if n:
            w = sum(g[1] for g in tot)
            pfs = sum(g[2] for g in tot)
            out.append(f"{k}-й сет в целом: {n} матч., фаворит взял {w / n:.0%}, кэф обещал {pfs / n:.0%}")
    out.append("")
    if found:
        out.append("✅ Найдено (сильнее случайности и держится во времени):")
        out += [x[2] for x in found[:8]]
    else:
        out.append("✅ Надёжных комбо пока нет: ни одно сочетание не обыгрывает кэф стабильно на обеих половинах истории.")
    out.append("")
    out.append("👀 Сильнее всего отклоняются (пока не доказано — может быть случайностью):")
    out += [x[2] for x in watch[:8]] or ["   — данных мало"]
    out.append(f"\nКомбо проверяется, когда у сочетания от {min_n} матчей. Сочетаний много, поэтому часть "
               "отклонений всегда случайна — верим только отмеченным ✅.")
    return "\n".join(out)


def setno_report(db=None):
    """Какой по счёту сет (1-й…7-й) сканер угадывает чаще: прогнозы и решения по номеру сета."""
    db = db or db_open("tt")
    out = ["🏓 Точность по номеру сета"]
    try:
        rows = db.execute("SELECT id, stage, pf, pk, y FROM tt_pred WHERE kind='next' AND y IS NOT NULL "
                          "AND pf IS NOT NULL ORDER BY ts").fetchall()
        cur = db.execute("SELECT stage, pf, pk, y FROM tt_pred WHERE kind='set' AND y IS NOT NULL "
                         "AND pf IS NOT NULL").fetchall()
    except sqlite3.Error:
        rows, cur = [], []
    first = {}
    for mid, st, pf, pk, y in rows:           # прогноз на сет — самый ранний по матчу (из перерыва)
        first.setdefault((mid, st // 10), (pf, pk, y))
    by = {}
    for (mid, k), (pf, pk, y) in first.items():
        by.setdefault(k, []).append((pf, pk, y))
    for st, pf, pk, y in cur:                 # 1-й сет — прогноз до/в начале матча
        if st == 1:
            by.setdefault(1, []).append((pf, pk, y))
    def acc(lst):
        ok = sum(1 for pf, _, y in lst if (pf >= 0.5) == (y >= 0.5))
        conf = [x for x in lst if max(x[0], 1 - x[0]) >= 0.57]
        okc = sum(1 for pf, _, y in conf if (pf >= 0.5) == (y >= 0.5))
        mk = [x for x in lst if x[1]]
        okm = sum(1 for _, pk, y in mk if (pk >= 0.5) == (y >= 0.5))
        return ok, conf, okc, mk, okm
    out.append("Прогноз на сет (наш фаворит взял сет?):")
    if not by:
        out.append("  пока нет сыгравших прогнозов")
    for k in sorted(by):
        lst = by[k]
        ok, conf, okc, mk, okm = acc(lst)
        line = f"  {k}-й сет: {len(lst)} прогн., угадано {ok / len(lst):.0%}"
        if conf:
            line += f" · уверенные (от 57%): {len(conf)}, угадано {okc / len(conf):.0%}"
        if mk:
            line += f" · фаворит Фонбета: {okm / len(mk):.0%}"
        out.append(line + ("  (мало — пока не вывод)" if len(lst) < 50 else ""))
    dec = {}
    for lbl, lvl, odd, ok in db.execute("SELECT label, lvl, odd, ok FROM dec_log").fetchall() if \
            db.execute("SELECT name FROM sqlite_master WHERE name='dec_log'").fetchone() else []:
        m = re.search(r"(\d)-й сет", lbl or "")
        if m:
            dec.setdefault(int(m.group(1)), []).append((lvl, odd, ok))
    if dec:
        out.append("Решения по сетам (все цвета):")
        for k in sorted(dec):
            lst = dec[k]
            hit = sum(o for _, _, o in lst) / len(lst)
            wo = [(odd, o) for _, odd, o in lst if odd]
            line = f"  {k}-й сет: {len(lst)} реш., зашло {hit:.0%}"
            if wo:
                roi = sum((odd - 1) if o else -1 for odd, o in wo) / len(wo)
                line += f" · с кэфом {len(wo)}, ROI {roi:+.0%}"
            out.append(line + ("  (мало — пока не вывод)" if len(lst) < 30 else ""))
    ms = mkt_stats(db)
    verd = []
    for k in sorted(set(by) | set(dec)):
        st = ms.get(f"сет {k}")
        if not st:
            continue
        n, _, r, se = st
        verd.append(f"{k}-й: " + ("✅ плюс подтверждён — 🟢" if n >= MKT_MIN and r - se > 0 else
                                  "⛔ минус — ⚫" if n >= MKT_MIN and r <= MKT_ROI else
                                  f"⏳ {n} ст., ROI {r:+.0%} — 🟡"))
    if verd:
        out.append("Как сканер теперь метит сеты: " + " · ".join(verd))
    out.append("«Угадано» без кэфа — ещё не плюс: решает ROI по кэфу Фонбета.")
    return "\n".join(out)


def sets_report():
    db = db_open("tt")
    h = SetHistory(db)
    print(f"Матчей настольного тенниса в базе: {h.n}")
    if not h.n and not h.cb_glob:
        print("Пока пусто: база копится, пока работает сканер (каждый законченный матч).")
        return
    for risky, title in ((True, "Лиги с риском договорных (Лига Про и т.п.)"), (False, "Остальные лиги")):
        rows = [(k[1], v) for k, v in h.pat.items() if k[0] == risky and v[1] >= 10]
        if not rows:
            continue
        print(f"\n{C['B']}{title}{C['x']}")
        print("Ход сетов → следующий сет берёт A (кто взял 1-й)   [обычно]")
        for pre, (a, n) in sorted(rows, key=lambda x: (len(x[0]), x[0])):
            b = h.base.get((risky, len(pre)), [0, 1])
            pn = pattern_name(pre)
            print(f"  {pre:<5} {pn:<13} A {a / n * 100:4.0f}%  из {n:<5} [{b[0] / b[1] * 100:.0f}%]")
    for risky, title in ((True, "договорные лиги"), (False, "остальные лиги")):
        c = h.cb_glob.get(risky)
        if c:
            print(f"\nКамбэки в сете ({title}): отстающий отыгрался {c[0]} раз из {c[2]}, модель ждала {c[1]:.0f}")
    top = sorted(((k, v) for k, v in h.cb_pl.items() if v[2] >= 8), key=lambda kv: -(kv[1][0] - kv[1][1]))
    if top:
        print("Чаще всех отыгрываются (раз / ждали):")
        for k, v in top[:5]:
            print(f"  {k}: {v[0]} / {v[1]:.1f} из {v[2]} сетов")
    print("\nЕсли % у хода сетов почти равен «обычно», закономерности нет. Разница от 8–10 п.п. на 100+ матчах — уже интересно.")


def dump_tt():
    """Разведка настольного тенниса: сырые данные 3 live-матчей (счёт, сеты, кэфы, подсобытия)."""
    feed, line = Feed(), Line()
    d, full = feed.fetch()
    line.apply(d, full)
    roots = {i for i, s_ in line.sports.items() if "настольный теннис" in str(s_.get("name", "")).lower()}
    segs = {i: s_.get("name") for i, s_ in line.sports.items() if s_.get("parentId") in roots}
    live = [e for e in line.events.values() if e.get("sportId") in segs and not e.get("parentId")
            and str(e.get("place", "")).lower() == "live"]
    print(f"Лиг настольного тенниса: {len(segs)}, live-матчей: {len(live)}")
    out = []
    for e in live[:3]:
        kids = [k for k in line.events.values() if k.get("parentId") == e["id"]]
        fs = line.factors.get(e["id"], {})
        rec = {"league": segs[e["sportId"]], "event": e, "misc": line.miscs.get(e["id"]),
               "factors": list(fs.values())[:25],
               "kids": [{"name": k.get("name"), "kind": k.get("kind"), "misc": line.miscs.get(k["id"]),
                         "factors": list(line.factors.get(k["id"], {}).values())[:8]} for k in kids[:6]]}
        out.append(rec)
        print(f"\n== {e.get('team1')} – {e.get('team2')}  ({segs[e['sportId']]})")
        print("misc:", json.dumps(line.miscs.get(e["id"]), ensure_ascii=False))
        print("кэфы:", " ".join(f"{f.get('f')}={f.get('v')}{('/' + str(f['pt'])) if f.get('pt') else ''}"
                                for f in list(fs.values())[:14]))
        for k in kids[:4]:
            km = line.miscs.get(k["id"]) or {}
            kf = " ".join(f"{f.get('f')}={f.get('v')}" for f in list(line.factors.get(k["id"], {}).values())[:4])
            print(f"  └ {k.get('name')}: счёт {km.get('score1')}-{km.get('score2')}  {kf}")
    with open(os.path.join(DIR, "tt_dump.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


CYBER_SPORT_RE = re.compile(r"кибер|esport|e-sport|киберспорт|fifa|fc 2\d|nba ?2k|nhl ?2\d|виртуал|virtual|"
                            r"counter|cs ?2|dota|valorant|league of legends|mortal|tekken|efootball|ufc ?\d|нард|backgammon|шахмат|chess", re.I)


def dump_cyber():
    """Разведка «игр 24/7»: какие кибер- и виртуальные виды есть в линии Фонбета, сколько live, какие кэфы."""
    feed, line = Feed(), Line()
    d, full = feed.fetch()
    line.apply(d, full)
    sp = line.sports
    def root(i):
        seen = 0
        while sp.get(i, {}).get("parentId") and seen < 10:
            i, seen = sp[i]["parentId"], seen + 1
        return i
    groups = {}
    for e in line.events.values():
        if e.get("parentId"):
            continue
        sid = e.get("sportId")
        lg = str(sp.get(sid, {}).get("name", ""))
        rt = str(sp.get(root(sid), {}).get("name", ""))
        nick = bool(CYBER_NICK.search(str(e.get("team1", ""))) or CYBER_NICK.search(str(e.get("team2", ""))))
        if not (CYBER_SPORT_RE.search(lg) or CYBER_SPORT_RE.search(rt) or nick):
            continue
        key = f"{rt} / {re.sub(r'[.,].*', '', lg)[:40]}" + (" (ники игроков)" if nick else "")
        g = groups.setdefault(key, {"live": 0, "pre": 0, "ex": [], "f": 0, "kids": 0})
        live = str(e.get("place", "")).lower() == "live"
        g["live" if live else "pre"] += 1
        g["f"] = max(g["f"], len(line.factors.get(e["id"], {})))
        g["kids"] = max(g["kids"], sum(1 for k in line.events.values() if k.get("parentId") == e["id"]))
        if live and len(g["ex"]) < 2:
            m = line.miscs.get(e["id"]) or {}
            g["ex"].append(f"{e.get('team1')} – {e.get('team2')} {m.get('score1', '')}:{m.get('score2', '')} "
                           f"{str(m.get('comment', ''))[:40]} {m.get('timerSeconds', '')}")
    if not groups:
        print("Кибер- и виртуальных видов в линии сейчас не нашёл.")
        return
    print(f"Игры 24/7 в линии Фонбета ({datetime.now():%H:%M}):")
    for k, g in sorted(groups.items(), key=lambda kv: -(kv[1]["live"] * 1000 + kv[1]["pre"])):
        print(f"\n▶ {k}\n  live {g['live']} · до начала {g['pre']} · кэфов до {g['f']} · подсобытий до {g['kids']}")
        for x in g["ex"]:
            print(f"   {x}")
    with open(os.path.join(DIR, "cyber_dump.json"), "w", encoding="utf-8") as f:
        json.dump(groups, f, ensure_ascii=False, indent=1)


def apply_cfg():
    global TG_TOKEN, BANK, INTERVAL, IDLE_GAP, BOARD_EVERY
    cfg = load_cfg()
    if cfg.get("load") in LOAD_MODES:
        INTERVAL, IDLE_GAP, BOARD_EVERY = LOAD_MODES[cfg["load"]]
    TG_TOKEN = cfg.get("token") or TG_TOKEN
    BANK = cfg.get("bank") or BANK


def tg_api_cmd():
    """python3 fonbet_scanner.py tgapi https://адрес — задать прокси для Telegram; tgapi - — убрать."""
    cfg = load_cfg()
    v = sys.argv[2].strip() if len(sys.argv) > 2 else ""
    if v == "-":
        cfg.pop("tg_api", None); save_cfg(cfg); print("Telegram: снова напрямую, https://api.telegram.org")
    elif v.startswith("http"):
        cfg["tg_api"] = v.rstrip("/"); save_cfg(cfg); print("Telegram через:", cfg["tg_api"])
    else:
        print("Сейчас:", tg_base(cfg)); print("Задать: python3 fonbet_scanner.py tgapi https://адрес   убрать: tgapi -")


def api_check():
    """Проверка ключа api-sports: доступ, тариф, видно ли сегодняшние матчи и досье."""
    cfg = load_cfg()
    key = cfg.get("as_key")
    if not key:
        print("Ключ api-sports не задан: python3 fonbet_scanner.py setup → «Ключ API-Football»")
        return
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for sport in ("football", "hockey"):
        print(f"\n== {sport} ==")
        try:
            st = as_get(sport, "/status", key)
            if st.get("errors"):
                print(f"{C['r']}✗ {st['errors']}{C['x']}")
                continue
            r = st.get("response") or {}
            sub, req = r.get("subscription") or {}, r.get("requests") or {}
            print(f"✓ ключ работает · тариф {sub.get('plan')} до {str(sub.get('end'))[:10]} · запросов сегодня "
                  f"{req.get('current')} из {req.get('limit_day')}")
            d = as_get(sport, "/fixtures" if sport == "football" else "/games", key, {"date": today})
            if d.get("errors"):
                print(f"{C['r']}✗ матчи на сегодня недоступны: {d['errors']}{C['x']}")
                continue
            res = d.get("response") or []
            print(f"✓ матчей на сегодня: {len(res)}")
            if res and sport == "football":
                fid = res[0]["fixture"]["id"]
                p = as_get(sport, "/predictions", key, {"fixture": fid})
                print("✓ досье (прогнозы/форма/очные) доступно" if p.get("response") else f"✗ досье: {p.get('errors') or 'пусто'}")
        except Exception as e:
            print(f"{C['r']}✗ {e}{C['x']}")


def net_check():
    """Проверка сети сервера: Telegram по IPv4 и IPv6, Фонбет."""
    import socket, ssl
    cfg = load_cfg()
    hosts = []
    for h in (urllib.parse.urlparse(tg_base(cfg)).hostname, "api.telegram.org", "script.google.com", "script.googleusercontent.com", "line-lb51.bk6bba-resources.com"):
        if h not in hosts: hosts.append(h)
    for host in hosts:
        try:
            infos = socket.getaddrinfo(host, 443, 0, socket.SOCK_STREAM)
        except Exception as e:
            print(f"{host}: DNS не нашёл адрес ({e})"); continue
        seen = set()
        for fam, _, _, _, addr in infos:
            ip = addr[0]
            if ip in seen: continue
            seen.add(ip)
            kind = "IPv6" if fam == socket.AF_INET6 else "IPv4"
            t0 = time.time()
            try:
                sk = socket.create_connection((ip, 443), timeout=6)
                ssl.create_default_context().wrap_socket(sk, server_hostname=host).close()
                print(f"{host} {kind} {ip}: ✓ {int((time.time()-t0)*1000)} мс")
            except Exception as e:
                print(f"{host} {kind} {ip}: ✗ {e}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    apply_cfg()
    if not sys.stdout.isatty():      # на сервере (служба, журнал) табло не нужно — только лента сигналов
        BOARD = False
        C = {k: "" for k in C}
    try:
        {"test": test, "report": report, "setup": setup, "hl": hl_probe, "hl2": hl_probe2, "dump": dump, "tt": dump_tt, "cyber": dump_cyber, "sets": sets_report, "setno": lambda: print(setno_report()), "combo": lambda: print(combo_report()), "autopilot": autopilot_cli, "export": export_report, "tg": tg_check, "compare": lambda: print(compare_report()), "ladders": lambda: print(SetHistory(db_open("tt")).ladder_report() + "\n\n" + lad_report(db_open("tt"))),
         "learn": learn_report, "dbcheck": lambda: print(db_check("tt")), "clean": clean_db, "tgapi": tg_api_cmd, "net": net_check, "api": api_check, "daily": daily_cmd}.get(cmd, run)()
    except KeyboardInterrupt:
        print("\nВыход.")
