#!/usr/bin/env bash
# Hẹn giờ sao lưu hằng ngày lúc 2 giờ sáng bằng systemd của người dùng hiện tại. Máy tắt lúc đó thì chạy bù khi bật lại.
#
#   ./scripts/install_backup_timer.sh            bật
#   ./scripts/install_backup_timer.sh --remove   tắt, không xóa bản sao lưu nào
set -euo pipefail

SCRIPTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNITS="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
NAME=eduagent-backup

if [[ "${1:-}" == "--remove" ]]; then
  systemctl --user disable --now "$NAME.timer"
  rm -f "$UNITS/$NAME.timer" "$UNITS/$NAME.service"
  systemctl --user daemon-reload
  echo "Đã tắt lịch sao lưu."
  exit 0
fi

mkdir -p "$UNITS"
cat > "$UNITS/$NAME.service" <<UNIT
[Unit]
Description=Sao lưu EduAgent

[Service]
Type=oneshot
ExecStart="$SCRIPTS/backup_all.sh"
Environment=BACKUP_RETRY_SECONDS=600
UNIT
cat > "$UNITS/$NAME.timer" <<UNIT
[Unit]
Description=Sao lưu EduAgent hằng ngày

[Timer]
OnCalendar=*-*-* 02:00:00
Persistent=true

[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now "$NAME.timer"
systemctl --user list-timers "$NAME.timer" --no-pager
echo "Xem kết quả: journalctl --user -u $NAME"
