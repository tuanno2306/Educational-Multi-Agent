import io
import json
import uuid
import time
import threading
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

import httpx
import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from PIL import Image

from app.config import get_settings
from app.db import get_conn
from app.storage import storage_service
from app.multimodal import _image_part
from app.document_layout import parse_pdf

router = APIRouter(prefix="/api/vector", tags=["vector"])

# One document in Docling, one in embedding. Cap in-flight documents so
# parsed images do not accumulate in memory while the embedding API is slow.
_docling_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docling")
_embedding_lock = threading.Lock()
_inflight_documents = threading.BoundedSemaphore(2)
EMBEDDING_BATCH_SIZE = 50
EMBEDDING_IMAGE_BATCH_SIZE = 10
logger = logging.getLogger("uvicorn.error")


def _nvidia_error_detail(response):
    """Keep validation messages, never echo input data or credentials."""
    try:
        body = response.json()
        detail = body.get("detail", body.get("message", body.get("title", ""))) if isinstance(body, dict) else ""
        if not detail and isinstance(body, dict) and isinstance(body.get("error"), dict):
            detail = body["error"].get("message", "")
        if isinstance(detail, list):
            parts = []
            for item in detail[:5]:
                if isinstance(item, dict):
                    loc = ".".join(str(x) for x in item.get("loc", []) if isinstance(x, (str, int)))
                    parts.append(f"{loc}: {item.get('msg', item.get('type', 'validation error'))}")
            detail = "; ".join(parts)
        elif not isinstance(detail, str):
            detail = ""
        detail = re.sub(r"data:image/[^\s\"']+", "[image redacted]", detail, flags=re.I)
        detail = re.sub(r"(?:Bearer\s+|nvapi-)[A-Za-z0-9_.-]+", "[credential redacted]", detail, flags=re.I)
        return detail[:500]
    except (ValueError, TypeError):
        return ""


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
        detail = _nvidia_error_detail(exc.response)
        message = f"NVIDIA embedding HTTP {exc.response.status_code}" + (f": {detail}" if detail else "")
        logger.error("%s | model=%s items=%s input_type=%s", message, settings.nvidia_embedding_model, len(texts), input_type)
        status = exc.response.status_code if exc.response.status_code in (400, 413, 422, 429) else 502
        raise HTTPException(status, message) from exc
    except (httpx.RequestError, ValueError, KeyError, TypeError) as exc:
        logger.warning("NVIDIA embedding lỗi %s | model=%s items=%s input_type=%s", type(exc).__name__, settings.nvidia_embedding_model, len(texts), input_type)
        raise HTTPException(502, "Không tạo được embedding NVIDIA") from exc


@router.get("/status")
def status():
    settings = get_settings()
    if not settings.qdrant_url or not settings.qdrant_api_key:
        return {"configured": False, "collections": [], "message": "Chưa cấu hình Qdrant Cloud"}
    found = qdrant_request("GET", "/collections")["result"]["collections"]
    return {"configured": True, "collections": [item["name"] for item in found], "materials_collection": settings.qdrant_materials_collection, "reference_exams_collection": settings.qdrant_reference_exams_collection, "questions_collection": settings.qdrant_questions_collection}


@router.post("/setup")
def setup():
    settings = get_settings()
    names = (settings.qdrant_materials_collection, settings.qdrant_questions_collection, document_collection(settings, "reference_exams"))
    if len(set(names)) != len(names):
        raise HTTPException(400, "Mỗi kho phải có tên collection riêng")
    existing = {item["name"] for item in qdrant_request("GET", "/collections")["result"]["collections"]}
    for name in names:
        if name not in existing:
            qdrant_request("PUT", f"/collections/{name}", json={"vectors": {"size": settings.nvidia_embedding_dimensions, "distance": "Cosine"}})
        else:
            info = qdrant_request("GET", f"/collections/{name}")["result"]["config"]["params"]["vectors"]
            if info.get("size") != settings.nvidia_embedding_dimensions or info.get("distance", "").lower() != "cosine":
                raise HTTPException(409, f"Collection {name} không khớp kích thước embedding hoặc khoảng cách Cosine")
    return {"collections": list(names)}


def document_collection(settings, library: str | None) -> str:
    if library != "reference_exams":
        return settings.qdrant_materials_collection
    name = settings.qdrant_reference_exams_collection
    if not name or name in (settings.qdrant_materials_collection, settings.qdrant_questions_collection):
        raise HTTPException(409, "QDRANT_REFERENCE_EXAMS_COLLECTION phải là tên riêng của Kho đề tham khảo")
    return name


def ensure_materials_collection(collection: str | None = None):
    settings = get_settings()
    name = collection or settings.qdrant_materials_collection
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
        raise HTTPException(409, f"Collection {name} không tương thích với cấu hình embedding hiện tại")
    if "document_id" not in (collection_info.get("payload_schema") or {}):
        qdrant_request("PUT", f"/collections/{name}/index?wait=true", json={"field_name": "document_id", "field_schema": "keyword"})
    if "modality" not in (collection_info.get("payload_schema") or {}):
        qdrant_request("PUT", f"/collections/{name}/index?wait=true", json={"field_name": "modality", "field_schema": "keyword"})
    if "page" not in (collection_info.get("payload_schema") or {}):
        qdrant_request("PUT", f"/collections/{name}/index?wait=true", json={"field_name": "page", "field_schema": "integer"})


def delete_document_points(collection: str, document_id: str):
    qdrant_request("POST", f"/collections/{collection}/points/delete?wait=true", json={
        "filter": {"must": [{"key": "document_id", "match": {"value": document_id}}]},
    })


def _embedding_with_retry(inputs: list[str], attempts: int = 3) -> list[list[float]]:
    for attempt in range(attempts):
        try:
            return embed(inputs, "passage")
        except HTTPException as exc:
            if attempt == attempts - 1 or exc.status_code not in (429, 502, 503):
                raise
            logger.warning("Thử lại NVIDIA embedding lần %s/%s sau lỗi HTTP %s", attempt + 1, attempts, exc.status_code)
            time.sleep(3 * (attempt + 1))
    raise RuntimeError("Không tạo được embedding")


def _index_progress(document_id: UUID, message: str):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("UPDATE public.document_indexes SET error_message=%s, updated_at=now() WHERE document_id=%s AND status='indexing'", (message, document_id))
        conn.commit()
    logger.info("Học liệu %s: %s", document_id, message)


def index_document(document_id: UUID):
    with _inflight_documents:
        return _index_document(document_id)


def _index_document(document_id: UUID):
    settings = get_settings()
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, title, doc_type, grade_level, topic_name, storage_path, extracted_text, metadata, created_at FROM public.documents WHERE id = %s FOR UPDATE", (document_id,))
        doc = cur.fetchone()
        if not doc:
            raise HTTPException(404, "Không tìm thấy học liệu")
        cur.execute("UPDATE public.document_indexes SET status='indexing', error_message='Đang chờ Docling', updated_at=now() WHERE document_id=%s AND status='pending' RETURNING collection_name", (document_id,))
        index = cur.fetchone()
        if not index:
            raise HTTPException(409, "Học liệu không ở trạng thái chờ xử lý")
        conn.commit()
    try:
        if not doc.get("storage_path") or Path(doc["storage_path"]).suffix.lower() != ".pdf":
            raise ValueError("Học liệu cần có tệp PDF. Vui lòng chuyển tài liệu sang PDF và tải lại.")
        data, _ = storage_service.get_object_bytes(doc["storage_path"])
        collection = document_collection(settings, (doc.get("metadata") or {}).get("library"))
        ensure_materials_collection(collection)
        file_info = (doc.get("metadata") or {}).get("file_info") or {}
        started = time.monotonic()
        nodes, page_count, warning = _docling_worker.submit(parse_pdf, data, document_id, lambda message: _index_progress(document_id, message)).result()
        logger.info("Học liệu %s: Docling xong %s trang, %s node sau %.1fs (gồm thời gian chờ)", document_id, page_count, len(nodes), time.monotonic() - started)
        del data
        _index_progress(document_id, "Đang chờ tạo embedding")
        with _embedding_lock:
            return _finish_index(document_id, doc, file_info, nodes, page_count, warning, settings, collection, index.get("collection_name"))
    except Exception as exc:
        message = exc.detail if isinstance(exc, HTTPException) else str(exc)
        logger.exception("Học liệu %s xử lý thất bại: %s", document_id, message)
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("UPDATE public.document_indexes SET status='failed', error_message=%s, updated_at=now() WHERE document_id=%s AND status='indexing'", (str(message)[:500], document_id))
            conn.commit()
        if isinstance(exc, HTTPException):
            raise
        if isinstance(exc, ValueError):
            raise HTTPException(400, str(exc)) from exc
        raise HTTPException(500, "Không thể lập chỉ mục học liệu") from exc


def _embedding_batches(nodes):
    for kind, is_image, size in (("text", False, EMBEDDING_BATCH_SIZE), ("ảnh", True, EMBEDDING_IMAGE_BATCH_SIZE)):
        selected = [node for node in nodes if ("image_bytes" in node) == is_image]
        for offset in range(0, len(selected), size):
            yield kind, offset, len(selected), selected[offset:offset + size]


def _finish_index(document_id, doc, file_info, nodes, page_count, warning, settings, collection, previous_collection):
    base_metadata = {"document_id": str(document_id), "title": doc["title"], "doc_type": doc["doc_type"], "grade_level": doc["grade_level"], "topic_name": doc["topic_name"], "storage_path": doc["storage_path"], "document_created_at": doc["created_at"].isoformat() if doc.get("created_at") else None, "filename": file_info.get("filename"), "file_kind": "pdf", "page_count": page_count, "embedding_model": settings.nvidia_embedding_model, "layout_version": "layout-v1"}
    points = []
    note = (doc.get("extracted_text") or "").strip()
    if note:
        nodes = list(nodes) + [{"node_id": str(uuid.uuid5(document_id, f"note:{n}")), "modality": "manual_text", "page": None, "text": note[start:start + 1200]} for n, start in enumerate(range(0, len(note), 1200))]
    for kind, offset, total, batch in _embedding_batches(nodes):
        _index_progress(document_id, f"Đang tạo embedding {kind} {offset + 1}–{offset + len(batch)}/{total}")
        logger.info("Học liệu %s: batch %s %s-%s/%s, trang=%s", document_id, kind, offset + 1, offset + len(batch), total, sorted({node['page'] for node in batch if node.get('page') is not None}))
        started = time.monotonic()
        inputs = []
        for node in batch:
            if "image_bytes" in node:
                with Image.open(io.BytesIO(node["image_bytes"])) as image:
                    inputs.append(_image_part(image)["image_url"]["url"])
            else:
                inputs.append(node["text"])
        vectors = _embedding_with_retry(inputs)
        logger.info("Học liệu %s: embedding batch %s-%s hoàn tất sau %.1fs", document_id, offset + 1, offset + len(batch), time.monotonic() - started)
        for node, vector in zip(batch, vectors):
            payload = {**base_metadata, **{key: value for key, value in node.items() if key not in ("node_id", "image_bytes")}}
            if "image_bytes" in node:
                key = f"materials/{document_id}/regions/{node['node_id']}.png"
                storage_service.put_object_bytes(key, node["image_bytes"], "image/png")
                payload["image_path"] = key
            points.append({"id": node["node_id"], "vector": vector, "payload": payload})
    _index_progress(document_id, "Đang lưu dữ liệu tìm kiếm…")
    delete_document_points(collection, str(document_id))
    for offset in range(0, len(points), 64):
        qdrant_request("PUT", f"/collections/{collection}/points?wait=true", json={"points": points[offset:offset + 64]})
    if previous_collection and previous_collection != collection:
        names = {item["name"] for item in qdrant_request("GET", "/collections")["result"]["collections"]}
        if previous_collection in names:
            delete_document_points(previous_collection, str(document_id))
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO public.document_indexes (document_id, status, collection_name, embedding_model, chunk_count, error_message, updated_at) VALUES (%s, 'ready', %s, %s, %s, %s, now()) ON CONFLICT (document_id) DO UPDATE SET status='ready', collection_name=EXCLUDED.collection_name, embedding_model=EXCLUDED.embedding_model, chunk_count=EXCLUDED.chunk_count, error_message=EXCLUDED.error_message, updated_at=now()", (document_id, collection, settings.nvidia_embedding_model, len(points), warning))
        conn.commit()
    return {"document_id": str(document_id), "chunks": len(points), "status": "ready"}


def retrieve_materials(query: str, document_ids: list[str], limit: int = 5, *, collection: str | None = None) -> list[dict]:
    if not document_ids:
        return []
    collection = collection or get_settings().qdrant_materials_collection
    vector = embed([query], "query")[0]
    modalities = ["text", "table_text", "manual_text"]
    response = qdrant_request("POST", f"/collections/{collection}/points/query", json={"query": vector, "filter": {"must": [{"key": "document_id", "match": {"any": document_ids}}, {"key": "modality", "match": {"any": modalities}}]}, "limit": limit, "with_payload": True})
    return [{**point["payload"], "node_id": str(point["id"]), "similarity_score": point.get("score")} for point in response["result"]["points"] if point.get("payload", {}).get("modality") in modalities]


def retrieve_reference_exams(query: str, *, grade_level: int | None = None, top_k: int = 5) -> list[dict]:
    settings = get_settings()
    collection = document_collection(settings, "reference_exams")
    params = [collection, settings.nvidia_embedding_model]
    grade_filter = ""
    if grade_level is not None:
        grade_filter = "AND d.grade_level = %s"
        params.append(grade_level)
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT d.id, d.title, d.grade_level, d.storage_path
            FROM public.documents d JOIN public.document_indexes i ON i.document_id = d.id
            WHERE d.metadata->>'library' = 'reference_exams' AND i.status = 'ready'
              AND i.collection_name = %s AND i.embedding_model = %s {grade_filter}
            """,
            params,
        )
        documents = {str(row["id"]): row for row in cur.fetchall()}
    hits = retrieve_materials(query, list(documents), limit=top_k, collection=collection)
    items = []
    for hit in hits:
        document_id = hit.get("document_id")
        doc = documents.get(document_id)
        if not doc or not hit.get("text"):
            continue
        items.append({
            "node_id": hit["node_id"], "document_id": document_id,
            "title": doc["title"], "grade_level": doc["grade_level"],
            "storage_path": doc["storage_path"], "page": hit.get("page"),
            "text": hit["text"], "similarity_score": hit.get("similarity_score"),
        })
    return items


def expand_materials(hits: list[dict], document_ids: list[str]) -> list[dict]:
    settings = get_settings()
    existing = {hit["node_id"] for hit in hits}
    page_questions = {}
    for hit in hits:
        document_id, page = hit.get("document_id"), hit.get("page")
        if document_id in document_ids and type(page) is int and page > 0:
            page_questions.setdefault((document_id, page), set()).update(hit.get("for_questions") or [])
    if page_questions:
        # Existing collections may predate the page filter and need its payload index.
        ensure_materials_collection()
    expanded = []
    for (document_id, page), questions in page_questions.items():
        offset = None
        count = 0
        page_nodes = []
        while True:
            body = {"filter": {"must": [{"key": "document_id", "match": {"value": document_id}}, {"key": "page", "match": {"value": page}}, {"key": "modality", "match": {"any": ["text", "table_text", "manual_text"]}}]}, "limit": 256, "with_payload": True, "with_vector": False}
            if offset is not None:
                body["offset"] = offset
            result = qdrant_request("POST", f"/collections/{settings.qdrant_materials_collection}/points/scroll", json=body)["result"]
            for point in result["points"]:
                node_id = str(point["id"])
                payload = point.get("payload") or {}
                if node_id not in existing and payload.get("document_id") == document_id and payload.get("page") == page and payload.get("modality") in ("text", "table_text", "manual_text"):
                    existing.add(node_id)
                    count += 1
                    page_nodes.append({"id": node_id, "type": payload.get("modality")})
                    expanded.append({**payload, "node_id": node_id, "for_questions": sorted(questions), "retrieval_origin": "same_page"})
            offset = result.get("next_page_offset")
            if offset is None:
                break
        logger.info("RAG mở rộng document=%s trang=%s câu=%s thêm=%s node: %s", document_id, page, sorted(questions), count, page_nodes)
    return expanded


def select_top_material_images(hits: list[dict], query_vectors: list[tuple[str, list[float]]], limit: int = 10) -> list[dict]:
    """Rank all candidate images by their best cosine score across the exam questions."""
    image_types = {"image", "table_image", "formula_image", "page_image"}
    images = [hit for hit in hits if hit.get("modality") in image_types]
    if len(images) <= limit:
        return hits
    if not query_vectors:
        raise ValueError("Không có vector câu hỏi để xếp hạng ảnh học liệu")
    settings = get_settings()
    image_ids = [hit["node_id"] for hit in images]
    vectors_by_id = {}
    for offset in range(0, len(image_ids), 64):
        result = qdrant_request("POST", f"/collections/{settings.qdrant_materials_collection}/points", json={"ids": image_ids[offset:offset + 64], "with_payload": False, "with_vector": True})["result"]
        for point in result:
            vectors_by_id[str(point["id"])] = point.get("vector")
    if any(not isinstance(vectors_by_id.get(node_id), list) for node_id in image_ids):
        raise ValueError("Không lấy đủ vector ảnh từ Qdrant để xếp hạng")
    image_matrix = np.asarray([vectors_by_id[node_id] for node_id in image_ids], dtype=np.float32)
    query_matrix = np.asarray([vector for _, vector in query_vectors], dtype=np.float32)
    if image_matrix.ndim != 2 or query_matrix.ndim != 2 or image_matrix.shape[1] != query_matrix.shape[1]:
        raise ValueError("Vector ảnh và câu hỏi không cùng kích thước")
    image_norm = np.linalg.norm(image_matrix, axis=1)
    query_norm = np.linalg.norm(query_matrix, axis=1)
    if not np.all(np.isfinite(image_matrix)) or not np.all(np.isfinite(query_matrix)) or np.any(image_norm == 0) or np.any(query_norm == 0):
        raise ValueError("Vector ảnh hoặc câu hỏi không hợp lệ")
    scores = (image_matrix / image_norm[:, None]) @ (query_matrix / query_norm[:, None]).T
    best_question = np.argmax(scores, axis=1)
    best_scores = scores[np.arange(len(images)), best_question]
    ranked = sorted(range(len(images)), key=lambda index: (-float(best_scores[index]), image_ids[index]))[:limit]
    selected = {image_ids[index] for index in ranked}
    logger.info("RAG chọn %s/%s ảnh theo điểm cosine cao nhất: %s", len(ranked), len(images), [{"id": image_ids[index], "page": images[index].get("page"), "document": images[index].get("document_id"), "score": round(float(best_scores[index]), 6), "question": query_vectors[int(best_question[index])][0]} for index in ranked])
    return [hit for hit in hits if hit.get("modality") not in image_types or hit["node_id"] in selected]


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
