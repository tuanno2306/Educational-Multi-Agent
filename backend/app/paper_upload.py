import io
import warnings

import pypdfium2 as pdfium
# PDFium không an toàn đa luồng; dùng chung khóa của docling để tránh đụng khi chạy song song.
from docling.utils.locks import pypdfium2_lock
from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader, PdfWriter

from app.multimodal import MAX_PDF_PAGES

MAX_UPLOAD_FILES = MAX_PDF_PAGES
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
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


def _verify_pdf_pages(data: bytes, expected_pages: int) -> None:
    try:
        with pypdfium2_lock:
            pdf = pdfium.PdfDocument(data)
            try:
                actual_pages = len(pdf)
            finally:
                pdf.close()
    except Exception as exc:
        raise ValueError(_MERGE_ERROR) from exc
    if actual_pages != expected_pages:
        raise ValueError(_MERGE_ERROR)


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
