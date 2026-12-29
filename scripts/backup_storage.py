#!/usr/bin/env python3
"""Sao lưu tệp PDF trong Supabase Storage vào backups/storage/. Chỉ đọc kho tệp, chỉ cần Python có sẵn.

    ./scripts/backup_storage.py [thư_mục_đích]      mặc định: backups/

Chỉ tải tệp mới hoặc đã đổi. Tệp đã bị xóa khỏi Storage được giữ thêm BACKUP_STORAGE_KEEP_DAYS ngày
(mặc định 30) rồi mới xóa khỏi bản sao, để dữ liệu học sinh đã xóa không nằm lại mãi.
"""

import json
import os
from pathlib import Path, PurePosixPath
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT_DIR = Path(__file__).resolve().parent.parent
PAGE = 1000


def read_env(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines() if path.is_file() else []:
        name, separator, value = line.strip().partition("=")
        if separator and not name.startswith("#"):
            values[name.strip()] = value.strip().strip("\"'")
    return values


class Bucket:
    def __init__(self, url: str, key: str, name: str) -> None:
        self.base = f"{url.rstrip('/')}/storage/v1/object"
        self.name = quote(name, safe="")
        self.headers = {"apikey": key}
        if not key.startswith("sb_secret_"):  # khóa kiểu cũ là JWT
            self.headers["Authorization"] = f"Bearer {key}"

    def _open(self, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {**self.headers, **({"Content-Type": "application/json"} if data else {})}
        return urlopen(Request(f"{self.base}{path}", data=data, headers=headers), timeout=120)

    def files(self, prefix: str = ""):
        """Mọi tệp trong bucket: (khóa, dấu phiên bản, dung lượng)."""
        offset = 0
        while True:
            with self._open(f"/list/{self.name}", {"prefix": prefix, "limit": PAGE, "offset": offset,
                                                   "sortBy": {"column": "name", "order": "asc"}}) as response:
                items = json.load(response)
            for item in items:
                key = f"{prefix}/{item['name']}" if prefix else item["name"]
                if item.get("id"):
                    metadata = item.get("metadata") or {}
                    yield key, f"{item.get('updated_at')}|{metadata.get('eTag')}", metadata.get("size")
                else:  # thư mục
                    yield from self.files(key)
            if len(items) < PAGE:
                return
            offset += len(items)

    def read(self, key: str) -> bytes:
        with self._open(f"/authenticated/{self.name}/{quote(key, safe='/')}") as response:
            return response.read()


def write_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    partial.write_bytes(data)
    os.replace(partial, target)


def local_path(files_dir: Path, key: str) -> Path:
    parts = key.split("/")
    if "\\" in key or "\x00" in key or PurePosixPath(key).is_absolute() or any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"Khóa tệp không an toàn: {key!r}")
    return files_dir.joinpath(*parts)


def mirror(bucket, target_dir: Path, *, keep_days: int, now: float) -> dict[str, int]:
    files_dir, manifest_path = target_dir / "storage", target_dir / "storage-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    counts = {"downloaded": 0, "unchanged": 0, "failed": 0, "expired": 0}
    remote = list(bucket.files())  # lỗi khi liệt kê thì dừng ở đây, chưa đổi gì
    try:
        for key, version, size in remote:
            try:
                target = local_path(files_dir, key)
                known = manifest.get(key)
                if known and known["version"] == version and target.is_file() and target.stat().st_size == known["size"]:
                    known.pop("missing_since", None)
                    counts["unchanged"] += 1
                    continue
                data = bucket.read(key)
                if size is not None and len(data) != size:
                    raise ValueError(f"tải về {len(data)} byte, cần {size}")
                write_atomic(target, data)
                manifest[key] = {"version": version, "size": len(data)}
                counts["downloaded"] += 1
            except (OSError, ValueError) as exc:  # HTTPError, URLError là OSError
                counts["failed"] += 1
                print(f"Không sao lưu được {key}: {exc}", file=sys.stderr)
        present = {key for key, _, _ in remote}
        for key in [key for key in manifest if key not in present]:
            missing_since = manifest[key].setdefault("missing_since", now)
            if now - missing_since >= keep_days * 86400:
                local_path(files_dir, key).unlink(missing_ok=True)
                del manifest[key]
                counts["expired"] += 1
    finally:
        write_atomic(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=1).encode())
    return counts


def main() -> int:
    os.umask(0o077)
    env = {**read_env(ROOT_DIR / ".env"), **os.environ}
    if env.get("LOCAL_STORAGE_DIR", "").strip():
        print("Kho tệp nằm trên máy (LOCAL_STORAGE_DIR), không cần tải từ Supabase.")
        return 0
    url, key = env.get("SUPABASE_URL", ""), env.get("SUPABASE_SECRET_KEY", "")
    keep = env.get("BACKUP_STORAGE_KEEP_DAYS", "30")
    if not url or not key:
        print("Thiếu SUPABASE_URL hoặc SUPABASE_SECRET_KEY trong .env.", file=sys.stderr)
        return 2
    if not keep.isdigit() or int(keep) < 1:
        print("BACKUP_STORAGE_KEEP_DAYS phải là số nguyên dương.", file=sys.stderr)
        return 2
    target_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT_DIR / "backups"
    bucket = Bucket(url, key, env.get("SUPABASE_STORAGE_BUCKET") or "educational-assets")
    try:
        counts = mirror(bucket, target_dir, keep_days=int(keep), now=time.time())
    except HTTPError as exc:
        print(f"Không đọc được Supabase Storage (HTTP {exc.code}).", file=sys.stderr)
        return 1
    except URLError as exc:
        print(f"Không kết nối được Supabase Storage: {exc.reason}", file=sys.stderr)
        return 1
    print(f"Tệp trong Storage: tải mới {counts['downloaded']}, không đổi {counts['unchanged']}, "
          f"lỗi {counts['failed']}, xóa bản sao quá hạn {counts['expired']}.")
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
