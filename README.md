# Scanner

Live-сканеры футбольных матчей для iPhone (a-Shell), без платных API.

| Файл | Источник | Что даёт |
|---|---|---|
| `sofa_scanner.py` | Sofascore (нужен VPN) | xG, удары, моменты, график давления, угловые, кэфы, value-модель |
| `fonbet_scanner.py` | Фонбет (без VPN) + Highlightly | счёт, угловые, кэфы каждые 2 с; xG и удары из Highlightly; настольный теннис по сетам; value-модель и журнал ставок |

## Установка или обновление в a-Shell

```
cd ~/Documents
curl -L -o fonbet_scanner.py https://raw.githubusercontent.com/rej0icej/Scanner/scanners/fonbet_scanner.py
```

Sofascore блокирует запросы не из браузера (403), поэтому основной — `fonbet_scanner.py`.

## Команды

```
python3 fonbet_scanner.py setup    # токен Telegram, ключ Highlightly, банк (один раз)
python3 fonbet_scanner.py test     # проверка
python3 fonbet_scanner.py          # запуск
python3 fonbet_scanner.py report   # заходы сигналов, ROI и CLV value-ставок
```

Токен и банк хранятся только на телефоне (`fonbet_cfg.json`), в репозиторий не попадают.
