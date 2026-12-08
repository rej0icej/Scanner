# Scanner

Live-сканеры футбольных матчей для iPhone (a-Shell), без платных API.

| Файл | Источник | Что даёт |
|---|---|---|
| `sofa_scanner.py` | Sofascore (нужен VPN) | xG, удары, моменты, график давления, угловые, кэфы, value-модель |
| `fonbet_scanner.py` | Фонбет (без VPN) | счёт, угловые, кэфы каждые 2 с |

## Установка или обновление в a-Shell

```
cd ~/Documents
curl -L -o sofa_scanner.py https://raw.githubusercontent.com/rej0icej/Scanner/scanners/sofa_scanner.py
wc -l sofa_scanner.py
```

## Команды

```
python3 sofa_scanner.py setup    # токен Telegram и банк (один раз)
python3 sofa_scanner.py test     # проверка
python3 sofa_scanner.py          # запуск
python3 sofa_scanner.py report   # ROI, CLV, заходы сигналов
```

Токен и банк хранятся только на телефоне (`sofa_cfg.json`), в репозиторий не попадают.
