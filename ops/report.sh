#!/bin/bash
# Раз в 6 часов: отчёт о себе (самопроверка, статистика, ошибки) — в ветку reports на GitHub.
# Без ключей и токенов: ссылки, токены и длинные ключи вычищаются перед отправкой.
set -u
DIR=/home/scan/scanner
R=/home/scan/scanner-reports
export GIT_SSH_COMMAND="ssh -i /home/scan/.ssh/scanner_reports -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
REPO=git@github.com:rej0icej/Scanner.git
if [ ! -d "$R/.git" ]; then
  if ! timeout 180 git clone -q --branch reports "$REPO" "$R" 2>/dev/null; then
    timeout 180 git clone -q "$REPO" "$R" || exit 1
    git -C "$R" checkout -q --orphan reports
    git -C "$R" rm -rqf . >/dev/null 2>&1
    rm -rf "$R"/*
  fi
fi
cd "$R" || exit 1
# сеть может зависнуть — у каждой операции с GitHub свой предел, чтобы следующий отчёт не встал в очередь навсегда
git rebase --abort >/dev/null 2>&1 || true
timeout 120 git pull -q --rebase origin reports 2>/dev/null || { git rebase --abort >/dev/null 2>&1; true; }
mkdir -p reports/history
( cd "$DIR" && timeout 300 python3 fonbet_scanner.py export ) > reports/latest.md 2>&1
{
  echo "# Журнал за 6 часов (предупреждения и ошибки)"
  journalctl -u scanner --since "6 hours ago" -q --no-pager | grep -E "⚠️|Traceback|Error" | grep -v "договорные" | tail -100
  echo; echo "# Обновления и откаты"; tail -30 /home/scan/scanner_ops.log 2>/dev/null
  echo; echo "# Версия"; git -C "$DIR" log --oneline -5
  echo; echo "# Сервер"; uptime; df -h / | tail -1; free -m | head -2
} > reports/journal.md 2>&1
sed -i -E 's#https?://[^ )"]+#<url>#g; s#[0-9]{8,10}:[A-Za-z0-9_-]{30,}#<token>#g; s#\b[0-9a-f]{32,}\b#<key>#g' reports/*.md
cp reports/latest.md "reports/history/$(date +%Y%m%d-%H%M).md"
ls -1t reports/history/*.md | tail -n +29 | xargs -r rm -f
git add -A reports
git -c user.name=scanner -c user.email=scanner@localhost commit -qm "report $(date '+%F %H:%M')" >/dev/null 2>&1 \
  ; timeout 120 git push -q origin reports || timeout 120 git push -q origin reports
