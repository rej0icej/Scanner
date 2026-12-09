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

## Разные чаты для каждого вида спорта
1. Создайте в Telegram 4 группы, например «Футбол», «Настольный теннис», «Хоккей» и «Большой теннис».
2. Добавьте в каждую группу своего бота.
3. В каждой группе отправьте одну команду:
   `/football`, `/tt`, `/hockey` или `/tennis`. По желанию `/hot` — в эту группу будут приходить копии только важных (🔥) сигналов.
4. `/where` показывает, куда что приходит. `/reset` отвязывает группу.

Бот выполняет команды только от вас. Сигналы без назначенного чата приходят в личный чат с ботом.

## Базы
У каждого вида спорта своя база: `fonbet_football.db`, `fonbet_tt.db`, `fonbet_hockey.db`, `fonbet_tennis.db`.
Старая общая `fonbet.db` при первом запуске сама копируется в футбольную и теннисную.

## Свой бот для каждого вида спорта
1. В @BotFather создайте ботов (например, футбольного и для настольного тенниса), в каждом нажмите Start.
2. `python3 fonbet_scanner.py setup` — вставьте токены на вопросы «Бот для …» (Enter — без своего бота, «-» — убрать).
3. Создайте группу, добавьте в неё нужного бота и отправьте ему команду: `/football`, `/tt`, `/hockey`, `/tennis`
   (если бот молчит — `/tt@имя_бота`).
4. Проверка всех ботов: `python3 fonbet_scanner.py tg`.
