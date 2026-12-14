import io
import json
import uuid
import time
from pathlib import Path
from uuid import UUID

import httpx
import pypdfium2 as pdfium
from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.config import get_settings
from app.db import get_conn
from app.storage import storage_service
from app.multimodal import _image_part

router = APIRouter(prefix="/api/vector", tags=["vector"])


@router.get("/documents")
def document_index_status():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT document_id, status, chunk_count, error_message, updated_at FROM public.document_indexes")
        return {"items": cur.fetchall()}


@router.get("/datasets")
def dataset_sources():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, name, status, created_at FROM public.question_dataset_sources ORDER BY created_at DESC")
        return {"items": cur.fetchall()}


def qdrant_request(method, path, **kwargs):
    settings = get_settings()
    if not settings.qdrant_url or not settings.qdrant_api_key:
        raise HTTPException(503, "Chưa cấu hình QDRANT_URL và QDRANT_API_KEY trong .env")
    try:
        response = httpx.request(method, settings.qdrant_url.rstrip("/") + path, headers={"api-key": settings.qdrant_api_key}, timeout=120, **kwargs)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f"Qdrant trả lỗi HTTP {exc.response.status_code}") from exc
    except httpx.RequestError as exc:
        raise HTTPException(503, "Không kết nối được Qdrant Cloud") from exc


def embed(texts: list[str], input_type: str) -> list[list[float]]:
    settings = get_settings()
    if not settings.nvidia_api_key:
        raise HTTPException(503, "Chưa cấu hình NVIDIA_API_KEY để tạo embedding")
    try:
        response = httpx.post(settings.nvidia_base_url.rstrip("/") + "/embeddings", headers={"Authorization": f"Bearer {settings.nvidia_api_key}"}, json={"model": settings.nvidia_embedding_model, "input": texts, "input_type": input_type, "encoding_format": "float", "dimensions": settings.nvidia_embedding_dimensions}, timeout=120)
        response.raise_for_status()
        data = sorted(response.json()["data"], key=lambda item: item["index"])
        if len(data) != len(texts) or any(len(item["embedding"]) != settings.nvidia_embedding_dimensions for item in data):
            raise ValueError("Embedding không khớp kích thước")
        return [item["embedding"] for item in data]
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f"NVIDIA embedding trả lỗi HTTP {exc.response.status_code}") from exc
    except (httpx.RequestError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(502, "Không tạo được embedding NVIDIA") from exc


@router.get("/status")
def status():
    settings = get_settings()
    if not settings.qdrant_url or not settings.qdrant_api_key:
        return {"configured": False, "collections": [], "message": "Chưa cấu hình Qdrant Cloud"}
    found = qdrant_request("GET", "/collections")["result"]["collections"]
    return {"configured": True, "collections": [item["name"] for item in found], "materials_collection": settings.qdrant_materials_collection, "questions_collection": settings.qdrant_questions_collection}


@router.post("/setup")
def setup():
    settings = get_settings()
    names = (settings.qdrant_materials_collection, settings.qdrant_questions_collection)
    if names[0] == names[1]:
        raise HTTPException(400, "Hai collection phải có tên khác nhau")
    existing = {item["name"] for item in qdrant_request("GET", "/collections")["result"]["collections"]}
    for name in names:
        if name not in existing:
            qdrant_request("PUT", f"/collections/{name}", json={"vectors": {"size": settings.nvidia_embedding_dimensions, "distance": "Cosine"}})
        else:
            info = qdrant_request("GET", f"/collections/{name}")["result"]["config"]["params"]["vectors"]
            if info.get("size") != settings.nvidia_embedding_dimensions or info.get("distance", "").lower() != "cosine":
                raise HTTPException(409, f"Collection {name} không khớp kích thước embedding hoặc khoảng cách Cosine")
    return {"collections": list(names)}


def ensure_materials_collection():
    settings = get_settings()
    name = settings.qdrant_materials_collection
    existing = {item["name"] for item in qdrant_request("GET", "/collections")["result"]["collections"]}
    if name not in existing:
        try:
            qdrant_request("PUT", f"/collections/{name}", json={"vectors": {"size": settings.nvidia_embedding_dimensions, "distance": "Cosine"}})
        except HTTPException as exc:
            # Concurrent uploads can create the collection at the same time.
            if exc.status_code != 502 or name not in {item["name"] for item in qdrant_request("GET", "/collections")["result"]["collections"]}:
                raise
    collection_info = qdrant_request("GET", f"/collections/{name}")["result"]
    info = collection_info["config"]["params"]["vectors"]
    if info.get("size") != settings.nvidia_embedding_dimensions or info.get("distance", "").lower() != "cosine":
        raise HTTPException(409, "Kho học liệu không tương thích với cấu hình embedding hiện tại")
    if "document_id" not in (collection_info.get("payload_schema") or {}):
        qdrant_request("PUT", f"/collections/{name}/index?wait=true", json={"field_name": "document_id", "field_schema": "keyword"})


def _embedding_with_retry(inputs: list[str], attempts: int = 3) -> list[list[float]]:
    for attempt in range(attempts):
        try:
            return embed(inputs, "passage")
        except HTTPException as exc:
            if attempt == attempts - 1 or exc.status_code not in (502, 503):
                raise
            time.sleep(3 * (attempt + 1))
    raise RuntimeError("Không tạo được embedding")


def _index_progress(document_id: UUID, message: str):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("UPDATE public.document_indexes SET error_message=%s, updated_at=now() WHERE document_id=%s AND status='indexing'", (message, document_id))
        conn.commit()


def _render_page_data_url(pdf: pdfium.PdfDocument, index: int) -> str:
    page = pdf[index]
    try:
        bitmap = page.render(scale=1.5)
        try:
            image = bitmap.to_pil()
            image.thumbnail((1120, 1120))
            return _image_part(image)["image_url"]["url"]
        finally:
            bitmap.close()
    finally:
        page.close()


@router.post("/documents/{document_id}/index")
def index_document(document_id: UUID):
    settings = get_settings()
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, title, doc_type, grade_level, topic_name, storage_path, extracted_text, metadata, created_at FROM public.documents WHERE id = %s", (document_id,))
        doc = cur.fetchone()
        if not doc:
            raise HTTPException(404, "Không tìm thấy học liệu")
        cur.execute("INSERT INTO public.document_indexes (document_id, status, collection_name, embedding_model, chunk_count, updated_at) VALUES (%s, 'indexing', %s, %s, 0, now()) ON CONFLICT (document_id) DO UPDATE SET status='indexing', error_message=NULL, updated_at=now()", (document_id, settings.qdrant_materials_collection, settings.nvidia_embedding_model))
        conn.commit()
    try:
        if not doc.get("storage_path") or Path(doc["storage_path"]).suffix.lower() != ".pdf":
            raise ValueError("Học liệu cần có tệp PDF. Vui lòng chuyển tài liệu sang PDF và tải lại.")
        data, _ = storage_service.get_object_bytes(doc["storage_path"])
        ensure_materials_collection()
        file_info = (doc.get("metadata") or {}).get("file_info") or {}
        pdf = pdfium.PdfDocument(data)
        points = []
        try:
            page_count = len(pdf)
            if not page_count:
                raise ValueError("PDF không có trang nào")
            base_metadata = {"document_id": str(document_id), "title": doc["title"], "doc_type": doc["doc_type"], "grade_level": doc["grade_level"], "topic_name": doc["topic_name"], "storage_path": doc["storage_path"], "document_created_at": doc["created_at"].isoformat() if doc.get("created_at") else None, "filename": file_info.get("filename"), "file_kind": "pdf", "page_count": page_count, "embedding_model": settings.nvidia_embedding_model}
            for offset in range(0, page_count, 4):
                end = min(offset + 4, page_count)
                _index_progress(document_id, f"Đang xử lý trang {offset + 1}–{end}/{page_count}")
                images = [_render_page_data_url(pdf, page) for page in range(offset, end)]
                vectors = _embedding_with_retry(images)
                for number, vector in zip(range(offset + 1, end + 1), vectors):
                    points.append({"id": str(uuid.uuid5(document_id, f"page:{number}")), "vector": vector, "payload": {**base_metadata, "modality": "page_image", "page": number}})
        finally:
            pdf.close()
        note = (doc.get("extracted_text") or "").strip()
        if note:
            fragments = [note[start:start + 1200] for start in range(0, len(note), 1200)]
            for offset in range(0, len(fragments), 16):
                vectors = _embedding_with_retry(fragments[offset:offset + 16])
                for n, vector in enumerate(vectors, start=offset):
                    points.append({"id": str(uuid.uuid5(document_id, f"note:{n}")), "vector": vector, "payload": {**base_metadata, "modality": "manual_text", "page": None, "text": fragments[n]}})
        _index_progress(document_id, "Đang lưu dữ liệu tìm kiếm…")
        collection = settings.qdrant_materials_collection
        qdrant_request("POST", f"/collections/{collection}/points/delete?wait=true", json={"filter": {"must": [{"key": "document_id", "match": {"value": str(document_id)}}]}})
        for offset in range(0, len(points), 64):
            qdrant_request("PUT", f"/collections/{collection}/points?wait=true", json={"points": points[offset:offset + 64]})
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("INSERT INTO public.document_indexes (document_id, status, collection_name, embedding_model, chunk_count, error_message, updated_at) VALUES (%s, 'ready', %s, %s, %s, NULL, now()) ON CONFLICT (document_id) DO UPDATE SET status='ready', collection_name=EXCLUDED.collection_name, embedding_model=EXCLUDED.embedding_model, chunk_count=EXCLUDED.chunk_count, error_message=NULL, updated_at=now()", (document_id, collection, settings.nvidia_embedding_model, len(points)))
            conn.commit()
        return {"document_id": str(document_id), "chunks": len(points), "status": "ready"}
    except Exception as exc:
        message = exc.detail if isinstance(exc, HTTPException) else str(exc)
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("UPDATE public.document_indexes SET status='failed', error_message=%s, updated_at=now() WHERE document_id=%s", (str(message)[:500], document_id))
            conn.commit()
        if isinstance(exc, HTTPException):
            raise
        if isinstance(exc, ValueError):
            raise HTTPException(400, str(exc)) from exc
        raise HTTPException(500, "Không thể lập chỉ mục học liệu") from exc


def retrieve_materials(query: str, document_ids: list[str]) -> list[dict]:
    if not document_ids:
        return []
    settings = get_settings()
    vector = embed([query], "query")[0]
    response = qdrant_request("POST", f"/collections/{settings.qdrant_materials_collection}/points/query", json={"query": vector, "filter": {"must": [{"key": "document_id", "match": {"any": document_ids}}]}, "limit": 6, "with_payload": True})
    return [point["payload"] for point in response["result"]["points"]]


@router.post("/datasets/index")
async def index_question_dataset(file: UploadFile = File(...), name: str = Form(...)):
    name = name.strip()
    if not name or len(name) > 240:
        raise HTTPException(400, "Tên bộ dữ liệu không hợp lệ")
    raw = await file.read(50 * 1024 * 1024 + 1)
    if not raw or len(raw) > 50 * 1024 * 1024:
        raise HTTPException(400, "File JSON rỗng hoặc lớn hơn 50 MB")
    try:
        records = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(records, list) or not records or len(records) > 2000:
            raise ValueError("JSON phải là danh sách từ 1 đến 2.000 câu hỏi")
        texts = []
        for record in records:
            if not isinstance(record, dict):
                raise ValueError("Mỗi câu hỏi phải là một object JSON")
            text = next((record.get(key) for key in ("problem", "question", "content") if isinstance(record.get(key), str) and record[key].strip()), None)
            if not text:
                raise ValueError("Mỗi mẫu cần trường problem, question hoặc content dạng văn bản")
            texts.append(text[:4000])
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    source_id = uuid.uuid4()
    settings = get_settings()
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO public.question_dataset_sources (id, name, status) VALUES (%s, %s, 'indexing')", (source_id, name))
        conn.commit()
    try:
        uploaded = storage_service.upload_bytes(raw, file.filename or "dataset.json", folder="datasets", content_type="application/json")
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("UPDATE public.question_dataset_sources SET storage_path=%s WHERE id=%s", (uploaded["object_key"], source_id))
            conn.commit()
        for offset in range(0, len(records), 16):
            vectors = embed(texts[offset:offset + 16], "passage")
            points = [{"id": str(uuid.uuid5(source_id, str(offset + i))), "vector": vector, "payload": {"source_id": str(source_id), "source_name": name, "row_index": offset + i, "record": records[offset + i]}} for i, vector in enumerate(vectors)]
            qdrant_request("PUT", f"/collections/{settings.qdrant_questions_collection}/points?wait=true", json={"points": points})
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("UPDATE public.question_dataset_sources SET status='ready' WHERE id=%s", (source_id,))
            conn.commit()
        return {"source_id": str(source_id), "count": len(records), "status": "ready"}
    except Exception as exc:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("UPDATE public.question_dataset_sources SET status='failed' WHERE id=%s", (source_id,))
            conn.commit()
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(500, "Không thể lập chỉ mục bộ câu hỏi") from exc
