#!/bin/bash
# Один раз: sudo bash ~/scanner/ops/install.sh
# Ставит автообновление с откатом (каждые 30 мин) и отчёт в GitHub (каждые 6 ч), создаёт ключ для отчётов.
set -eu
cat > /etc/systemd/system/scanner-update.service <<'U'
[Unit]
Description=Scanner auto-update with health check and rollback
[Service]
Type=oneshot
ExecStart=/bin/bash -c 'cp /home/scan/scanner/ops/update.sh /tmp/scanner-update.sh && exec /bin/bash /tmp/scanner-update.sh'
U
cat > /etc/systemd/system/scanner-update.timer <<'U'
[Unit]
Description=Scanner auto-update every 30 min
[Timer]
OnBootSec=5min
OnUnitActiveSec=30min
[Install]
WantedBy=timers.target
U
cat > /etc/systemd/system/scanner-report.service <<'U'
[Unit]
Description=Scanner self-report to GitHub
[Service]
Type=oneshot
User=scan
ExecStart=/bin/bash /home/scan/scanner/ops/report.sh
U
cat > /etc/systemd/system/scanner-report.timer <<'U'
[Unit]
Description=Scanner self-report every 6 hours
[Timer]
OnBootSec=15min
OnUnitActiveSec=6h
[Install]
WantedBy=timers.target
U
usermod -aG systemd-journal scan || true
touch /home/scan/scanner_ops.log && chown scan:scan /home/scan/scanner_ops.log
if [ ! -f /home/scan/.ssh/scanner_reports ]; then
  sudo -u scan mkdir -p /home/scan/.ssh
  sudo -u scan ssh-keygen -q -t ed25519 -N "" -C "scanner-reports" -f /home/scan/.ssh/scanner_reports
fi
systemctl daemon-reload
systemctl enable --now scanner-update.timer scanner-report.timer
echo
echo "=== Готово. Осталось одно: добавить ОТКРЫТЫЙ ключ в GitHub ==="
echo "GitHub → репозиторий Scanner → Settings → Deploy keys → Add deploy key"
echo "Title: scanner-reports · галочка «Allow write access» · Key — строка ниже:"
echo
cat /home/scan/.ssh/scanner_reports.pub
