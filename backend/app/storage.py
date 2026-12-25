import mimetypes
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx

from app.observability import log_step
from app.processing_timings import processing_step
from app.config import get_settings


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
        bucket = quote(self.settings.supabase_storage_bucket, safe="")
        for start in range(0, len(keys), 1000):
            response = self._request("DELETE", f"/object/{bucket}", json={"prefixes": keys[start:start + 1000]})
            if response.is_error:
                raise RuntimeError(f"Không thể xóa file học liệu trong Storage (HTTP {response.status_code})")

storage_service = SupabaseStorageService()
