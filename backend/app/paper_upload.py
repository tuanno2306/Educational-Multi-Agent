import asyncio
from collections.abc import Iterable
import io
import logging
from typing import Any
import warnings

from fastapi import HTTPException, Response, UploadFile
import pypdfium2 as pdfium
# PDFium không an toàn đa luồng; dùng chung khóa của docling để tránh đụng khi chạy song song.
from docling.utils.locks import pypdfium2_lock
from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader, PdfWriter

from app.multimodal import MAX_PDF_PAGES, inspect_upload

logger = logging.getLogger("eduagent")

MAX_UPLOAD_FILES = MAX_PDF_PAGES
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 1024 * 1024
MAX_IMAGE_PIXELS = 50_000_000
MAX_IMAGE_EDGE = 2200
JPEG_QUALITY = 85
ALLOWED_IMAGE_FORMATS = frozenset({"JPEG", "MPO", "PNG", "WEBP"})
_MERGE_ERROR = "Không ghép được các tệp thành bài nộp. Hãy thử chụp lại ảnh hoặc xuất lại PDF."


class _PaperUploadError(ValueError):
    pass


def _is_pdf_bytes(data: bytes) -> bool:
    return data.lstrip(b"\xef\xbb\xbf").startswith(b"%PDF-")


def _to_rgb_white_bg(image: Image.Image) -> Image.Image:
    if image.mode.startswith("I") or image.mode == "F":
        source = image if image.mode in ("I", "F") else image.convert("I")
        try:
            scaled = source.point(lambda v: v / 256.0)
            try:
                gray = scaled.convert("L")
                try:
                    return gray.convert("RGB")
                finally:
                    gray.close()
            finally:
                scaled.close()
        finally:
            if source is not image:
                source.close()
    has_alpha = image.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in image.info
    if has_alpha:
        rgba = image.convert("RGBA")
        try:
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.getchannel("A"))
            return background
        finally:
            rgba.close()
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


def _open_image(data: bytes, index: int) -> Image.Image:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP"))
    except Image.DecompressionBombError as exc:
        raise ValueError(
            f"Tệp thứ {index} có kích thước ảnh quá lớn (tối đa 50 triệu điểm ảnh)."
        ) from exc
    except UnidentifiedImageError as exc:
        raise ValueError(
            f"Tệp thứ {index} không phải ảnh JPG, PNG, WEBP hoặc PDF hợp lệ."
        ) from exc
    except (OSError, SyntaxError, ValueError) as exc:
        raise ValueError(f"Tệp thứ {index} bị hỏng hoặc không đọc được.") from exc

    if image.format not in ALLOWED_IMAGE_FORMATS:
        image.close()
        raise ValueError(
            f"Tệp thứ {index} không phải ảnh JPG, PNG, WEBP hoặc PDF hợp lệ."
        )

    width, height = image.size
    if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
        image.close()
        raise ValueError(
            f"Tệp thứ {index} có kích thước ảnh quá lớn (tối đa 50 triệu điểm ảnh)."
        )
    return image


def _image_to_pdf_bytes(data: bytes, index: int) -> bytes:
    image = _open_image(data, index)
    transposed: Image.Image | None = None
    rgb: Image.Image | None = None
    resized: Image.Image | None = None
    try:
        if getattr(image, "n_frames", 1) > 1:
            image.seek(0)
        image.load()
        transposed = ImageOps.exif_transpose(image)
        rgb = _to_rgb_white_bg(transposed)
        target = rgb
        if max(target.size) > MAX_IMAGE_EDGE:
            resized = target.copy()
            resized.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE), Image.Resampling.LANCZOS)
            target = resized
        output = io.BytesIO()
        # Giữ 72 dpi để trang to; bước chấm render tỉ lệ 1.5 rồi thu về 1800px giúp chữ viết tay rõ.
        target.save(output, format="PDF", quality=JPEG_QUALITY, resolution=72.0)
        return output.getvalue()
    except Image.DecompressionBombError as exc:
        raise ValueError(
            f"Tệp thứ {index} có kích thước ảnh quá lớn (tối đa 50 triệu điểm ảnh)."
        ) from exc
    except (OSError, SyntaxError, ValueError) as exc:
        raise ValueError(f"Tệp thứ {index} bị hỏng hoặc không đọc được.") from exc
    finally:
        seen: set[int] = set()
        for img in (resized, rgb, transposed, image):
            if img is not None and id(img) not in seen:
                seen.add(id(img))
                try:
                    img.close()
                except Exception:
                    pass


def _append_pdf_pages(
    writer: PdfWriter,
    data: bytes,
    index: int,
    current_pages: int,
    readers: list[PdfReader],
) -> int:
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise _PaperUploadError(f"Tệp thứ {index} là PDF có mật khẩu, chưa được hỗ trợ.")
        page_count = len(reader.pages)
        if page_count == 0:
            raise _PaperUploadError(f"Tệp thứ {index} là PDF trống, không có trang nào.")
        if current_pages + page_count > MAX_PDF_PAGES:
            raise _PaperUploadError(
                f"Tổng số trang vượt quá giới hạn {MAX_PDF_PAGES} trang (từ tệp thứ {index})."
            )
        for page in reader.pages:
            writer.add_page(page)
    except _PaperUploadError as exc:
        raise ValueError(str(exc)) from None
    except Exception as exc:
        raise ValueError(f"Tệp thứ {index} là PDF bị hỏng hoặc không đọc được.") from exc

    readers.append(reader)
    return page_count


def verify_pdf_pages(data: bytes, expected_pages: int, *, error_message: str = _MERGE_ERROR) -> None:
    try:
        with pypdfium2_lock:
            pdf = pdfium.PdfDocument(data)
            try:
                actual_pages = len(pdf)
            finally:
                pdf.close()
    except Exception as exc:
        raise ValueError(error_message) from exc
    if actual_pages != expected_pages:
        raise ValueError(error_message)


_verify_pdf_pages = verify_pdf_pages


def validate_pdf_document(data: bytes, label: str) -> int:
    """Kiểm tra tệp PDF (đề hoặc đáp án): ≤ 50 MB, ≤ 20 trang, không mật khẩu, mở được bằng pdfium."""
    if not data:
        raise ValueError(f"Tệp {label} bị rỗng.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError(f"Tệp {label} vượt quá giới hạn 50 MB.")
    if not _is_pdf_bytes(data):
        raise ValueError(f"Tệp {label} không phải PDF hợp lệ.")

    try:
        info = inspect_upload(data, "document.pdf")
    except ValueError as exc:
        if "mật khẩu" in str(exc).lower():
            raise ValueError(f"Tệp {label} là PDF có mật khẩu, chưa được hỗ trợ.") from exc
        raise ValueError(f"Tệp {label} là PDF bị hỏng hoặc không đọc được.") from exc
    except Exception as exc:
        raise ValueError(f"Tệp {label} là PDF bị hỏng hoặc không đọc được.") from exc

    page_count = int(info.get("page_count") or 0)
    if page_count <= 0:
        raise ValueError(f"Tệp {label} là PDF trống, không có trang nào.")
    if page_count > MAX_PDF_PAGES:
        raise ValueError(f"Tệp {label} vượt quá giới hạn {MAX_PDF_PAGES} trang.")

    verify_pdf_pages(
        data,
        page_count,
        error_message=f"Tệp {label} là PDF bị hỏng hoặc không đọc được.",
    )
    return page_count


async def close_uploads(files: Iterable[UploadFile | None]) -> None:
    for upload in files:
        if upload is not None:
            await upload.close()


async def read_upload_limited(
    upload: UploadFile,
    *,
    label: str,
    max_bytes: int | None = None,
) -> bytes:
    limit = MAX_UPLOAD_BYTES if max_bytes is None else max_bytes
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            remaining = limit - total
            chunk = await upload.read(min(UPLOAD_CHUNK_BYTES, remaining + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise HTTPException(413, f"Tệp {label} vượt quá giới hạn 50 MB.")
            chunks.append(chunk)
    finally:
        await upload.close()
    if total == 0:
        raise HTTPException(400, f"Tệp {label} bị rỗng.")
    return b"".join(chunks)


async def read_uploads_limited(files: list[UploadFile]) -> list[tuple[str, bytes]]:
    max_files = MAX_UPLOAD_FILES
    max_bytes = MAX_UPLOAD_BYTES
    try:
        if not files:
            raise HTTPException(400, "Hãy chọn ít nhất một ảnh hoặc tệp PDF để nộp bài.")
        if len(files) > max_files:
            raise HTTPException(400, f"Chỉ được tải lên tối đa {max_files} tệp.")
        items: list[tuple[str, bytes]] = []
        total_bytes = 0
        for index, upload in enumerate(files, start=1):
            chunks: list[bytes] = []
            file_size = 0
            while True:
                remaining = max_bytes - total_bytes
                chunk = await upload.read(min(UPLOAD_CHUNK_BYTES, remaining + 1))
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise HTTPException(413, "Tổng dung lượng các tệp vượt quá 50 MB.")
                file_size += len(chunk)
                chunks.append(chunk)
            if file_size == 0:
                raise HTTPException(400, f"Tệp thứ {index} bị rỗng.")
            items.append((upload.filename or f"tep-{index}", b"".join(chunks)))
        return items
    finally:
        await close_uploads(files)


def pdf_response(data: bytes) -> Response:
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


def fetch_pdf_response(
    storage: Any,
    file_key: str | None,
    *,
    not_found_detail: str = "Không tìm thấy tệp bài nộp.",
    read_error_detail: str = "Không thể đọc tệp bài nộp.",
) -> Response:
    if not (file_key and str(file_key).strip()):
        raise HTTPException(404, not_found_detail)
    try:
        data, _ = storage.get_object_bytes(str(file_key).strip())
    except FileNotFoundError as exc:
        raise HTTPException(404, not_found_detail) from exc
    except Exception as exc:
        raise HTTPException(503, read_error_detail) from exc
    return pdf_response(data)


def delete_storage_keys(storage: Any, keys: Iterable[str | None], *, context: str) -> None:
    cleaned = list(dict.fromkeys(str(k).strip() for k in keys if k and str(k).strip()))
    if not cleaned:
        return
    try:
        storage.delete_objects(cleaned)
    except Exception:
        logger.warning("Không thể xóa tệp (%s)", context, exc_info=True)


async def delete_storage_keys_async(storage: Any, keys: Iterable[str | None], *, context: str) -> None:
    cleaned = list(dict.fromkeys(str(k).strip() for k in keys if k and str(k).strip()))
    if not cleaned:
        return
    await asyncio.to_thread(delete_storage_keys, storage, cleaned, context=context)


def build_submission_pdf(files: list[tuple[str, bytes]]) -> bytes:
    """Ghép các ảnh JPG/PNG/WEBP và tệp PDF thành một tệp PDF duy nhất theo đúng thứ tự."""
    if not files:
        raise ValueError("Hãy chọn ít nhất một ảnh hoặc tệp PDF để nộp bài.")
    if len(files) > MAX_UPLOAD_FILES:
        raise ValueError(f"Chỉ được tải lên tối đa {MAX_UPLOAD_FILES} tệp.")

    total_bytes = 0
    for index, (_name, data) in enumerate(files, start=1):
        if not data:
            raise ValueError(f"Tệp thứ {index} bị rỗng.")
        total_bytes += len(data)
        if total_bytes > MAX_UPLOAD_BYTES:
            raise ValueError("Tổng dung lượng các tệp vượt quá 50 MB.")

    writer = PdfWriter()
    readers: list[PdfReader] = []
    total_pages = 0

    for index, (_name, data) in enumerate(files, start=1):
        if _is_pdf_bytes(data):
            total_pages += _append_pdf_pages(writer, data, index, total_pages, readers)
        else:
            if total_pages + 1 > MAX_PDF_PAGES:
                raise ValueError(
                    f"Tổng số trang vượt quá giới hạn {MAX_PDF_PAGES} trang (từ tệp thứ {index})."
                )
            page_pdf = _image_to_pdf_bytes(data, index)
            page_reader = PdfReader(io.BytesIO(page_pdf))
            writer.add_page(page_reader.pages[0])
            readers.append(page_reader)
            total_pages += 1

    output = io.BytesIO()
    try:
        writer.write(output)
    except Exception as exc:
        raise ValueError(_MERGE_ERROR) from exc

    merged = output.getvalue()
    _verify_pdf_pages(merged, total_pages)
    return merged
