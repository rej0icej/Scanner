#!/bin/bash
# Автообновление сканера с проверкой: новая версия → перезапуск → 2.5 мин наблюдения → если упал, откат.
set -u
DIR=/home/scan/scanner
U=scan
OPS=/home/scan/scanner_ops.log
g() { sudo -u "$U" git -C "$DIR" "$@"; }
note() { echo "$(date '+%F %H:%M') $*" | sudo -u "$U" tee -a "$OPS" >/dev/null; }

old=$(g rev-parse HEAD)
g fetch -q origin scanners || exit 0
new=$(g rev-parse origin/scanners)
[ "$old" = "$new" ] && exit 0
if ! g merge -q --ff-only origin/scanners; then note "не смог обновиться (локальные правки?) $old → $new"; exit 1; fi
if ! sudo -u "$U" python3 -m py_compile "$DIR/fonbet_scanner.py"; then
  g reset -q --hard "$old"; note "ОТКАТ: ${new:0:7} не компилируется, оставил ${old:0:7}"; exit 1
fi
systemctl restart scanner
sleep 150
errs=$(journalctl -u scanner --since "-150s" -q --no-pager | grep "⚠️" | grep -vc "договорные")
if ! systemctl is-active -q scanner || journalctl -u scanner --since "-150s" -q --no-pager | grep -q "Traceback" || [ "$errs" -gt 30 ]; then
  g reset -q --hard "$old"
  systemctl restart scanner
  note "ОТКАТ: ${new:0:7} сломался после запуска (ошибок: $errs), вернул ${old:0:7}"
  exit 1
fi
note "обновился ${old:0:7} → ${new:0:7}, работает (ошибок за 2.5 мин: $errs)"
