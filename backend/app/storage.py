import mimetypes
import os
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import httpx

from app.observability import log_step
from app.processing_timings import processing_step
from app.config import ROOT_DIR, get_settings


def _storage_error_code(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body.get("code") if isinstance(body, dict) else None


class SupabaseStorageService:
    """Lưu PDF học liệu trong Supabase Storage."""

    def __init__(self) -> None:
        self.settings = get_settings()

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        url = self.settings.supabase_url.rstrip("/")
        key = self.settings.supabase_secret_key.strip()
        if not url or not key or "your-" in url.lower() or key.lower().startswith("your-"):
            raise RuntimeError("Cần cấu hình SUPABASE_URL và SUPABASE_SECRET_KEY trong file .env")
        if key.startswith("sb_publishable_"):
            raise RuntimeError(
                "SUPABASE_SECRET_KEY đang là publishable key. "
                "Hãy dùng secret key (sb_secret_...) hoặc legacy service_role key."
            )

        headers = {"apikey": key, **kwargs.pop("headers", {})}
        # Legacy service_role keys are JWTs. New sb_secret keys use apikey only.
        if not key.startswith("sb_secret_"):
            headers["Authorization"] = f"Bearer {key}"
        try:
            with processing_step("storage.upload" if method in ("POST", "PUT") and "/object/" in path else "storage.metadata"), log_step("storage.request", method=method, path=path.split("?", 1)[0],
                          upload_bytes=len(kwargs.get("content") or b"")) as metrics:
                response = httpx.request(method, f"{url}/storage/v1{path}", headers=headers, timeout=120, **kwargs)
                metrics.update(http_status=response.status_code, response_bytes=len(response.content))
                return response
        except httpx.RequestError as exc:
            raise RuntimeError("Không thể kết nối Supabase Storage") from exc

    def _ensure_bucket(self) -> None:
        bucket = self.settings.supabase_storage_bucket
        response = self._request("GET", f"/bucket/{quote(bucket, safe='')}")
        if response.status_code == 404 or _storage_error_code(response) == "NoSuchBucket":
            response = self._request("POST", "/bucket", json={"id": bucket, "name": bucket, "public": False})
            if response.is_error:
                # Another request may have created the bucket at the same time.
                existing = self._request("GET", f"/bucket/{quote(bucket, safe='')}")
                if not existing.is_error:
                    return
        if response.is_error:
            code = _storage_error_code(response)
            detail = f", mã {code}" if code else ""
            raise RuntimeError(f"Không thể truy cập hoặc tạo bucket Supabase Storage (HTTP {response.status_code}{detail})")

    def check_health(self) -> tuple[bool, str]:
        try:
            bucket = self.settings.supabase_storage_bucket
            response = self._request("GET", f"/bucket/{quote(bucket, safe='')}")
            if response.status_code == 404 or _storage_error_code(response) == "NoSuchBucket":
                return True, f"Supabase Storage kết nối được; bucket {bucket} sẽ được tạo khi tải file"
            if response.is_error:
                return False, f"Không thể kiểm tra Supabase Storage (HTTP {response.status_code})"
            return True, f"Supabase Storage sẵn sàng (bucket: {bucket})"
        except RuntimeError as exc:
            return False, str(exc)

    def upload_bytes(
        self,
        data: bytes,
        filename: str,
        folder: str = "uploads",
        content_type: str | None = None,
    ) -> dict[str, str | int]:
        self._ensure_bucket()
        extension = Path(filename).suffix.lower() or ".bin"
        object_key = f"{folder.strip('/')}/{uuid.uuid4().hex}{extension}"
        mime = content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        bucket = quote(self.settings.supabase_storage_bucket, safe="")
        response = self._request(
            "POST", f"/object/{bucket}/{quote(object_key, safe='/')}",
            content=data, headers={"Content-Type": mime, "x-upsert": "false"},
        )
        if response.is_error:
            raise RuntimeError(f"Không thể tải file lên Supabase Storage (HTTP {response.status_code}). Kiểm tra giới hạn kích thước của project và bucket.")
        return {
            "bucket": self.settings.supabase_storage_bucket,
            "object_key": object_key,
            "content_type": mime,
            "size": len(data),
            "url": f"/api/files/{object_key}",
        }

    def get_object_bytes(self, object_key: str) -> tuple[bytes, str]:
        bucket = quote(self.settings.supabase_storage_bucket, safe="")
        response = self._request("GET", f"/object/authenticated/{bucket}/{quote(object_key, safe='/')}")
        if response.status_code == 404 or _storage_error_code(response) in {"NoSuchKey", "NoSuchBucket"}:
            raise FileNotFoundError(f"Không tìm thấy file `{object_key}` trong Supabase Storage")
        if response.is_error:
            raise RuntimeError(f"Không thể đọc file từ Supabase Storage (HTTP {response.status_code})")
        mime = response.headers.get("content-type") or mimetypes.guess_type(object_key)[0] or "application/octet-stream"
        return response.content, mime

    def put_object_bytes(self, object_key: str, data: bytes, content_type: str) -> None:
        """Store an object at a stable key for idempotent PDF uploads."""
        self._ensure_bucket()
        bucket = quote(self.settings.supabase_storage_bucket, safe="")
        response = self._request(
            "POST", f"/object/{bucket}/{quote(object_key, safe='/')}",
            content=data, headers={"Content-Type": content_type, "x-upsert": "true"},
        )
        if response.is_error:
            raise RuntimeError(f"Không thể lưu tệp học liệu (HTTP {response.status_code})")

    def delete_material_objects(self, document_id: str, original_key: str | None) -> None:
        """Delete this document's original PDF and all generated region images."""
        bucket = quote(self.settings.supabase_storage_bucket, safe="")
        prefix = f"materials/{document_id}/regions"
        keys = [original_key] if original_key else []
        offset = 0
        while True:
            response = self._request("POST", f"/object/list/{bucket}", json={
                "prefix": prefix, "limit": 1000, "offset": offset,
                "sortBy": {"column": "name", "order": "asc"},
            })
            if response.is_error:
                raise RuntimeError(f"Không thể liệt kê ảnh học liệu trong Storage (HTTP {response.status_code})")
            items = response.json()
            keys.extend(f"{prefix}/{item['name']}" for item in items if item.get("id") and item.get("name"))
            if len(items) < 1000:
                break
            offset += len(items)
        self.delete_objects(keys)

    def delete_objects(self, keys: list[str]) -> None:
        """Delete exact object keys, never a bucket or a directory prefix."""
        if not keys:
            return
        for key in keys:
            if not isinstance(key, str) or not key.strip():
                raise ValueError("Khóa tệp không hợp lệ")
        bucket = quote(self.settings.supabase_storage_bucket, safe="")
        for start in range(0, len(keys), 1000):
            response = self._request("DELETE", f"/object/{bucket}", json={"prefixes": keys[start:start + 1000]})
            if response.is_error:
                if getattr(response, "status_code", None) == 404 or _storage_error_code(response) in {"NoSuchKey", "NoSuchBucket"}:
                    continue
                raise RuntimeError(f"Không thể xóa file học liệu trong Storage (HTTP {response.status_code})")


def _write_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


class LocalStorageService:
    """Lưu tệp trên đĩa cục bộ khi phát triển."""

    def __init__(self, root_dir: str | Path, bucket: str = "local") -> None:
        raw = root_dir.strip() if isinstance(root_dir, str) else str(root_dir)
        if not raw:
            raise ValueError("Thư mục kho tệp cục bộ không hợp lệ")
        base = Path(raw)
        if not base.is_absolute():
            base = ROOT_DIR / base
        self.root = base.resolve()
        self.bucket = bucket

    @staticmethod
    def _resolve_within_root(path: Path, root: Path) -> Path:
        try:
            resolved = path.resolve()
        except RuntimeError as exc:
            raise ValueError("Khóa tệp không hợp lệ") from exc
        if resolved == root or not resolved.is_relative_to(root):
            raise ValueError("Khóa tệp vượt ra ngoài thư mục lưu trữ")
        return resolved

    def _resolve_path(self, object_key: str) -> Path:
        if not isinstance(object_key, str) or not object_key or not object_key.strip():
            raise ValueError("Khóa tệp không hợp lệ")
        if "\x00" in object_key or "\\" in object_key or object_key.startswith("/"):
            raise ValueError("Khóa tệp không hợp lệ")
        if PurePosixPath(object_key).is_absolute() or Path(object_key).is_absolute():
            raise ValueError("Khóa tệp không hợp lệ")
        parts = object_key.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise ValueError("Khóa tệp không hợp lệ")
        root = self.root.resolve()
        return self._resolve_within_root(root.joinpath(*parts), root)

    def check_health(self) -> tuple[bool, str]:
        probe: Path | None = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            if not self.root.is_dir():
                return False, "Thư mục kho tệp cục bộ không hợp lệ"
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=self.root,
                prefix=".healthcheck-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                probe = Path(handle.name)
                handle.write(b"ok")
            probe.unlink(missing_ok=True)
            probe = None
            return True, "Kho tệp cục bộ sẵn sàng"
        except OSError:
            if probe is not None:
                try:
                    probe.unlink(missing_ok=True)
                except OSError:
                    pass
            return False, "Không thể ghi vào kho tệp cục bộ"

    def upload_bytes(
        self,
        data: bytes,
        filename: str,
        folder: str = "uploads",
        content_type: str | None = None,
    ) -> dict[str, str | int]:
        if not isinstance(folder, str) or not folder.strip() or folder.startswith("/") or "\\" in folder:
            raise ValueError("Thư mục lưu trữ không hợp lệ")
        clean_folder = folder.rstrip("/")
        extension = Path(filename).suffix.lower() or ".bin"
        object_key = f"{clean_folder}/{uuid.uuid4().hex}{extension}"
        target = self._resolve_path(object_key)
        _write_atomic(target, data)
        mime = content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        return {
            "bucket": self.bucket,
            "object_key": object_key,
            "content_type": mime,
            "size": len(data),
            "url": f"/api/files/{object_key}",
        }

    def get_object_bytes(self, object_key: str) -> tuple[bytes, str]:
        target = self._resolve_path(object_key)
        if not target.is_file():
            raise FileNotFoundError(f"Không tìm thấy tệp `{object_key}` trong kho tệp cục bộ")
        mime = mimetypes.guess_type(object_key)[0] or "application/octet-stream"
        return target.read_bytes(), mime

    def put_object_bytes(self, object_key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        _ = content_type
        target = self._resolve_path(object_key)
        _write_atomic(target, data)

    def delete_material_objects(self, document_id: str, original_key: str | None) -> None:
        if (
            not isinstance(document_id, str)
            or not document_id.strip()
            or "/" in document_id
            or "\\" in document_id
            or "\x00" in document_id
            or document_id in (".", "..")
        ):
            raise ValueError("Mã học liệu không hợp lệ")
        root = self.root.resolve()
        regions_dir = self._resolve_path(f"materials/{document_id}/regions")
        keys = [original_key] if original_key else []
        if regions_dir.is_dir():
            for entry in regions_dir.rglob("*"):
                resolved = self._resolve_within_root(entry, root)
                if resolved.is_file():
                    keys.append(resolved.relative_to(root).as_posix())
        self.delete_objects(keys)

    def delete_objects(self, keys: list[str]) -> None:
        if not keys:
            return
        targets = [self._resolve_path(key) for key in keys]
        for target in targets:
            if target.is_dir() and not target.is_symlink():
                continue
            target.unlink(missing_ok=True)


def create_storage_service(settings=None) -> LocalStorageService | SupabaseStorageService:
    active = settings or get_settings()
    local_dir = active.local_storage_dir.strip()
    if local_dir:
        return LocalStorageService(local_dir)
    return SupabaseStorageService()


storage_service = create_storage_service()
