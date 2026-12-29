import base64
import io
import mimetypes
from pathlib import Path

import pypdfium2 as pdfium
# PDFium không an toàn đa luồng; dùng chung khóa của docling để tránh đụng khi chạy song song.
from docling.utils.locks import pypdfium2_lock
from docx import Document
from lxml import etree
from PIL import Image, ImageOps
from pypdf import PdfReader

from app.storage import storage_service

MAX_PDF_PAGES = 20
MAX_DOCX_IMAGES = 12
MAX_DOCX_CHARS = 100_000


def inspect_upload(data: bytes, filename: str) -> dict:
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ValueError("PDF có mật khẩu chưa được hỗ trợ")
        return {"filename": filename, "kind": "pdf", "page_count": len(reader.pages)}
    if suffix == ".docx":
        Document(io.BytesIO(data))
        return {"filename": filename, "kind": "docx"}
    if suffix in {".png", ".jpg", ".jpeg", ".webp"}:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
        return {"filename": filename, "kind": "image"}
    if suffix in {".txt", ".md"}:
        data.decode("utf-8-sig")
        return {"filename": filename, "kind": "text"}
    raise ValueError("Chỉ hỗ trợ PDF, DOCX, PNG, JPG, WEBP, TXT hoặc Markdown")


def _image_part(image: Image.Image) -> dict:
    image = ImageOps.exif_transpose(image).convert("RGB")
    image.thumbnail((1800, 1800))
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=85, optimize=True)
    encoded = base64.b64encode(output.getvalue()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}}


def file_parts(object_key: str, label: str, page_start: int | None = None, page_end: int | None = None) -> list[dict]:
    data, _ = storage_service.get_object_bytes(object_key)
    return file_parts_from_bytes(data, object_key, label, page_start, page_end)


def file_parts_from_bytes(data: bytes, filename: str, label: str, page_start: int | None = None, page_end: int | None = None) -> list[dict]:
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        with pypdfium2_lock:
            pdf = pdfium.PdfDocument(data)
            try:
                count = len(pdf)
            except Exception:
                pdf.close()
                raise
        try:
            start = page_start or 1
            end = page_end or count  # để trống trang cuối là đọc tới hết tệp
            if start > end or end > count:
                raise ValueError(f"{label}: khoảng trang không hợp lệ. Tệp có {count} trang.")
            if end - start + 1 > MAX_PDF_PAGES:
                raise ValueError(f"{label}: hãy chọn tối đa {MAX_PDF_PAGES} trang mỗi lần. Tệp có {count} trang.")
            parts = []
            for index in range(start - 1, end):
                with pypdfium2_lock:
                    page = pdf[index]
                    try:
                        bitmap = page.render(scale=1.5)
                        try:
                            pil_image = bitmap.to_pil().copy()
                        finally:
                            bitmap.close()
                    finally:
                        page.close()
                try:
                    parts.append({"type": "text", "text": f"{label} — trang {index + 1}:"})
                    parts.append(_image_part(pil_image))
                finally:
                    pil_image.close()
            return parts
        finally:
            with pypdfium2_lock:
                pdf.close()
    if suffix == ".docx":
        document = Document(io.BytesIO(data))
        parts: list[dict] = [{"type": "text", "text": f"{label} — nội dung DOCX; công thức Office Math được biểu diễn bằng XML:"}]
        text_buffer: list[str] = []
        total_chars = 0
        image_count = 0

        def flush_text() -> None:
            nonlocal total_chars
            text = "".join(text_buffer)
            text_buffer.clear()
            total_chars += len(text)
            if total_chars > MAX_DOCX_CHARS:
                raise ValueError(f"{label}: DOCX quá dài cho một lượt đánh giá. Hãy chọn tài liệu ngắn hơn.")
            if text.strip():
                parts.append({"type": "text", "text": text})

        def visit(node) -> None:
            nonlocal image_count
            if node.tag in {
                "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}pict",
                "{urn:schemas-microsoft-com:office:office}OLEObject",
            }:
                raise ValueError(f"{label}: DOCX có đối tượng hoặc hình vẽ chưa hỗ trợ. Hãy xuất tệp sang PDF để giữ nguyên bố cục.")
            if node.tag == "{http://schemas.openxmlformats.org/drawingml/2006/main}graphicData":
                uri = node.get("uri", "")
                if "chart" in uri or "diagram" in uri:
                    raise ValueError(f"{label}: DOCX có biểu đồ hoặc SmartArt chưa hỗ trợ. Hãy xuất tệp sang PDF để giữ nguyên bố cục.")
            if node.tag == "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath":
                text_buffer.append("\n[Office Math] " + etree.tostring(node, encoding="unicode") + "\n")
                return
            if node.tag == "{http://schemas.openxmlformats.org/drawingml/2006/main}blip":
                image_count += 1
                if image_count > MAX_DOCX_IMAGES:
                    raise ValueError(f"{label}: DOCX có quá {MAX_DOCX_IMAGES} ảnh. Hãy chọn tài liệu ngắn hơn.")
                flush_text()
                ref = node.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
                try:
                    blob = document.part.related_parts[ref].blob
                    with Image.open(io.BytesIO(blob)) as image:
                        parts.append({"type": "text", "text": f"{label} — ảnh {image_count}:"})
                        parts.append(_image_part(image))
                except (KeyError, OSError) as exc:
                    raise ValueError(f"{label}: không đọc được ảnh {image_count} trong DOCX") from exc
                return
            if node.tag == "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t":
                text_buffer.append(node.text or "")
            for child in node:
                visit(child)
            if node.tag in {"{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p", "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tc"}:
                text_buffer.append("\n")

        visit(document.element.body)
        flush_text()
        return parts
    if suffix in {".png", ".jpg", ".jpeg", ".webp"}:
        with Image.open(io.BytesIO(data)) as image:
            return [{"type": "text", "text": label}, _image_part(image)]
    if suffix in {".txt", ".md"}:
        text = data.decode("utf-8-sig")
        if len(text) > MAX_DOCX_CHARS:
            raise ValueError(f"{label}: tệp văn bản quá dài cho một lượt đánh giá")
        return [{"type": "text", "text": f"{label}:\n{text}"}]
    raise ValueError(f"{label}: định dạng {mimetypes.guess_type(object_key)[0] or suffix} chưa được hỗ trợ")
