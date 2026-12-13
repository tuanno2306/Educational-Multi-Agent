import base64
import mimetypes
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx

from app.config import get_settings


def _storage_error_code(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body.get("code") if isinstance(body, dict) else None


class SupabaseStorageService:
    """Lưu học liệu và ảnh đề bài trong Supabase Storage."""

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
            return httpx.request(method, f"{url}/storage/v1{path}", headers=headers, timeout=120, **kwargs)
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

    def get_image_data_url(self, object_key: str) -> str:
        data, content_type = self.get_object_bytes(object_key)
        encoded = base64.b64encode(data).decode("ascii")
        return f"data:{content_type};base64,{encoded}"


storage_service = SupabaseStorageService()
