#!/usr/bin/env bash
# Sao lưu database (schema public) thành một tệp pg_dump đã nén.
#
#   ./scripts/backup_db.sh [thư_mục_đích]      mặc định: backups/
#
# Kết nối lấy từ BACKUP_DATABASE_URL, nếu không có thì từ SUPABASE_DB_URL trong .env. Script chỉ đọc database.
# Giữ BACKUP_KEEP bản gần nhất (mặc định 14). Tệp PDF ở Storage do backup_storage.py lo; backup_all.sh chạy cả hai.
set -euo pipefail
umask 077

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET_DIR="${1:-$ROOT_DIR/backups}"
KEEP="${BACKUP_KEEP:-14}"
[[ "$KEEP" =~ ^[1-9][0-9]*$ ]] || { echo "BACKUP_KEEP phải là số nguyên dương." >&2; exit 2; }

if [[ -z "${BACKUP_DATABASE_URL:-}" && -f "$ROOT_DIR/.env" ]]; then
  BACKUP_DATABASE_URL="$(sed -n 's/^SUPABASE_DB_URL=//p' "$ROOT_DIR/.env" | tail -n 1 | tr -d '\r')"
  BACKUP_DATABASE_URL="${BACKUP_DATABASE_URL#[\"\']}"
  BACKUP_DATABASE_URL="${BACKUP_DATABASE_URL%[\"\']}"
fi
[[ -n "${BACKUP_DATABASE_URL:-}" ]] || { echo "Thiếu BACKUP_DATABASE_URL hoặc SUPABASE_DB_URL trong .env." >&2; exit 2; }
export BACKUP_DATABASE_URL

mkdir -p "$TARGET_DIR"
FILE="$TARGET_DIR/eduagent-$(date +%Y%m%d-%H%M%S).dump"
PARTIAL="$FILE.partial"
trap 'rm -f "$PARTIAL"' EXIT

# Chỉ truyền TÊN biến cho Docker để mật khẩu không hiện trong danh sách tiến trình của máy.
docker run --rm --network host -e BACKUP_DATABASE_URL postgres:17 \
  sh -c 'exec pg_dump "$BACKUP_DATABASE_URL" --format=custom --schema=public --no-owner --no-privileges' > "$PARTIAL"
docker run --rm -i postgres:17 pg_restore --list < "$PARTIAL" > /dev/null  # đọc lại được mới tính là xong
mv "$PARTIAL" "$FILE"
echo "Đã sao lưu: $FILE ($(du -h "$FILE" | cut -f1))"

# Chỉ xóa tệp do chính script này đặt tên.
find "$TARGET_DIR" -maxdepth 1 -type f -name 'eduagent-[0-9]*-[0-9]*.dump' -printf '%f\n' | sort -r | tail -n "+$((KEEP + 1))" |
  while IFS= read -r old; do rm -f -- "$TARGET_DIR/$old"; done
