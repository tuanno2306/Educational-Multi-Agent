import base64
import io
import mimetypes
import uuid
from pathlib import Path

from minio import Minio
from minio.error import S3Error

from app.config import get_settings


class MinIOStorageService:
    """Quản lý lưu trữ ảnh đề bài & học liệu trên MinIO (S3-compatible)."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self._client: Minio | None = None

    @property
    def client(self) -> Minio:
        if self._client is None:
            self._client = Minio(
                endpoint=self.settings.minio_endpoint,
                access_key=self.settings.minio_access_key,
                secret_key=self.settings.minio_secret_key,
                secure=self.settings.minio_secure,
            )
        return self._client

    def ensure_bucket(self) -> None:
        bucket = self.settings.minio_bucket
        if not self.client.bucket_exists(bucket):
            self.client.make_bucket(bucket)

    def check_health(self) -> tuple[bool, str]:
        try:
            exists = self.client.bucket_exists(self.settings.minio_bucket)
            if not exists:
                self.client.make_bucket(self.settings.minio_bucket)
            return True, f"MinIO sẵn sàng (bucket: {self.settings.minio_bucket})"
        except Exception as exc:
            return (
                False,
                f"MinIO chưa sẵn sàng tại {self.settings.minio_endpoint} "
                f"(chạy `docker compose up -d` để bật): {exc}",
            )

    def upload_bytes(
        self,
        data: bytes,
        filename: str,
        folder: str = "uploads",
        content_type: str | None = None,
    ) -> dict[str, str | int]:
        try:
            self.ensure_bucket()
        except Exception as exc:
            raise RuntimeError(
                f"Không thể kết nối MinIO ({self.settings.minio_endpoint}). "
                f"Hãy chạy `docker compose up -d` trước khi tải ảnh/file lên. Chi tiết: {exc}"
            ) from exc

        ext = Path(filename).suffix.lower() or ".bin"
        object_key = f"{folder.strip('/')}/{uuid.uuid4().hex}{ext}"
        mime = content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"

        self.client.put_object(
            bucket_name=self.settings.minio_bucket,
            object_name=object_key,
            data=io.BytesIO(data),
            length=len(data),
            content_type=mime,
        )
        return {
            "bucket": self.settings.minio_bucket,
            "object_key": object_key,
            "content_type": mime,
            "size": len(data),
            "url": f"/api/files/{object_key}",
        }

    def get_object_bytes(self, object_key: str) -> tuple[bytes, str]:
        response = None
        try:
            response = self.client.get_object(self.settings.minio_bucket, object_key)
            data = response.read()
            content_type = response.headers.get("Content-Type") or (
                mimetypes.guess_type(object_key)[0] or "application/octet-stream"
            )
            return data, content_type
        except S3Error as exc:
            raise FileNotFoundError(f"Không tìm thấy object `{object_key}` trên MinIO: {exc}") from exc
        finally:
            if response is not None:
                response.close()
                response.release_conn()

    def get_image_data_url(self, object_key: str) -> str:
        data, content_type = self.get_object_bytes(object_key)
        encoded = base64.b64encode(data).decode("ascii")
        return f"data:{content_type};base64,{encoded}"


storage_service = MinIOStorageService()
