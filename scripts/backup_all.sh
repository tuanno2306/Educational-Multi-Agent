#!/usr/bin/env bash
# Sao lưu database rồi tới tệp PDF. Một phần lỗi thì phần kia vẫn chạy; có lỗi thì trả mã khác 0.
# Đặt BACKUP_RETRY_SECONDS để phần bị lỗi được thử lại tối đa 2 lần (vừa bật máy có thể chưa có mạng hoặc Docker).
# Phần đã xong không chạy lại, nên thử lại không đẩy các bản sao lưu cũ ra khỏi danh sách giữ.
set -uo pipefail
SCRIPTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

with_retry() {
  local attempt
  for attempt in 1 2 3; do
    "$@" && return 0
    [[ -n "${BACKUP_RETRY_SECONDS:-}" && "$attempt" -lt 3 ]] || return 1
    echo "Thử lại sau $BACKUP_RETRY_SECONDS giây." >&2
    sleep "$BACKUP_RETRY_SECONDS"
  done
}

status=0
with_retry "$SCRIPTS/backup_db.sh" "$@" || status=1
with_retry python3 "$SCRIPTS/backup_storage.py" "$@" || status=1
exit "$status"
