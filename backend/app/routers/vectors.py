import json
import uuid
import time
import threading
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

import httpx
from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.observability import event, log_step, timed
from app.processing_timings import processing_step
from app.config import get_settings
from app.embeddings import embed_texts, _error_detail
from app.db import get_conn
from app.storage import storage_service
from app.document_layout import LAYOUT_VERSION, parse_pdf

router = APIRouter(prefix="/api/vector", tags=["vector"])

# One document in the parser, one in embedding. Cap in-flight documents so
# parsed documents do not accumulate while embedding is busy.
_parser_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdf-parser")
_embedding_lock = threading.Lock()
_inflight_documents = threading.BoundedSemaphore(2)
EMBEDDING_BATCH_SIZE = 40
logger = logging.getLogger("eduagent")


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
    body = kwargs.get("json") or {}
    if path.endswith("/points/query/batch"):
        step, size, capacity, unit = "vector.search", len(body.get("searches", [])), EMBEDDING_BATCH_SIZE, "queries"
    elif path.endswith("/points/query"):
        step, size, capacity, unit = "vector.search", 1, EMBEDDING_BATCH_SIZE, "queries"
    elif path.endswith("/points/scroll"):
        step, size, capacity, unit = "vector.expand", 1, 1, "requests"
    elif method == "PUT" and path.endswith("/points?wait=true"):
        step, size, capacity, unit = "vector.upsert", len(body.get("points", [])), 64, "nodes"
    else:
        step, size, capacity, unit = "vector.metadata", 1, 1, "requests"
    with processing_step(step, items=size, capacity=capacity, unit=unit):
        try:
            started = time.monotonic()
            response = httpx.request(method, settings.qdrant_url.rstrip("/") + path, headers={"api-key": settings.qdrant_api_key}, timeout=120, **kwargs)
            event("qdrant.response", method=method, path=path, http_status=response.status_code, seconds=round(time.monotonic() - started, 3))
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            raise HTTPException(502, f"Qdrant trả lỗi HTTP {exc.response.status_code}") from exc
        except httpx.RequestError as exc:
            event("qdrant.failed", level=logging.ERROR, method=method, path=path, error_type=type(exc).__name__, seconds=round(time.monotonic() - started, 3))
            raise HTTPException(503, "Không kết nối được Qdrant Cloud") from exc


def embed(texts: list[str], input_type: str) -> list[list[float]]:
    provider = {"nvidia": "NVIDIA", "openrouter": "OpenRouter"}.get(getattr(get_settings(), "llm_provider", "gemini"), "Gemini")
    try:
        return embed_texts(texts, input_type)
    except httpx.HTTPStatusError as exc:
        detail = _error_detail(exc.response)
        raise HTTPException(429 if exc.response.status_code == 429 else 503,
                            f"{provider} embedding HTTP {exc.response.status_code}: {detail}") from exc
    except httpx.RequestError as exc:
        raise HTTPException(503, f"Không kết nối được {provider} embedding") from exc
    except (OSError, RuntimeError, ValueError, ImportError) as exc:
        logger.exception("%s embedding thất bại: %s", provider, type(exc).__name__)
        raise HTTPException(503, f"Không tạo được {provider} embedding; xem log để biết chi tiết") from exc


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
            qdrant_request("PUT", f"/collections/{name}", json={"vectors": {"size": settings.embedding_dimensions, "distance": "Cosine"}})
        else:
            info = qdrant_request("GET", f"/collections/{name}")["result"]["config"]["params"]["vectors"]
            if info.get("size") != settings.embedding_dimensions or info.get("distance", "").lower() != "cosine":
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
            qdrant_request("PUT", f"/collections/{name}", json={"vectors": {"size": settings.embedding_dimensions, "distance": "Cosine"}})
        except HTTPException as exc:
            # Concurrent uploads can create the collection at the same time.
            if exc.status_code != 502 or name not in {item["name"] for item in qdrant_request("GET", "/collections")["result"]["collections"]}:
                raise
    collection_info = qdrant_request("GET", f"/collections/{name}")["result"]
    info = collection_info["config"]["params"]["vectors"]
    if info.get("size") != settings.embedding_dimensions or info.get("distance", "").lower() != "cosine":
        raise HTTPException(409, f"Collection {name} không tương thích với cấu hình embedding hiện tại")
    if "document_id" not in (collection_info.get("payload_schema") or {}):
        qdrant_request("PUT", f"/collections/{name}/index?wait=true", json={"field_name": "document_id", "field_schema": "keyword"})
    if "modality" not in (collection_info.get("payload_schema") or {}):
        qdrant_request("PUT", f"/collections/{name}/index?wait=true", json={"field_name": "modality", "field_schema": "keyword"})
    if "page" not in (collection_info.get("payload_schema") or {}):
        qdrant_request("PUT", f"/collections/{name}/index?wait=true", json={"field_name": "page", "field_schema": "integer"})
    if "has_embedding" not in (collection_info.get("payload_schema") or {}):
        qdrant_request("PUT", f"/collections/{name}/index?wait=true", json={"field_name": "has_embedding", "field_schema": "bool"})


def delete_document_points(collection: str, document_id: str):
    qdrant_request("POST", f"/collections/{collection}/points/delete?wait=true", json={
        "filter": {"must": [{"key": "document_id", "match": {"value": document_id}}]},
    })


def _embed_passages(inputs: list[str]) -> list[list[float]]:
    return embed(inputs, "passage")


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
        cur.execute("UPDATE public.document_indexes SET status='indexing', error_message='Đang chờ OpenDataLoader', updated_at=now() WHERE document_id=%s AND status='pending' RETURNING collection_name", (document_id,))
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
        nodes, page_count, warning = _parser_worker.submit(parse_pdf, data, document_id, lambda message: _index_progress(document_id, message)).result()
        logger.info("Học liệu %s: OpenDataLoader xong %s trang, %s node sau %.1fs (gồm thời gian chờ)", document_id, page_count, len(nodes), time.monotonic() - started)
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
    selected = [node for node in nodes if "image_bytes" not in node and node.get("modality") in TEXT_MODALITIES and node.get("text", "").strip()]
    for offset in range(0, len(selected), EMBEDDING_BATCH_SIZE):
        yield "text", offset, len(selected), selected[offset:offset + EMBEDDING_BATCH_SIZE]


TEXT_MODALITIES = ("text", "table_text", "manual_text")


def _build_node_points(nodes, base, vectors_by_id):
    points = []
    for node in nodes:
        if node.get("modality") not in TEXT_MODALITIES or "image_bytes" in node or not node.get("text", "").strip():
            continue
        vector = vectors_by_id.get(node["node_id"])
        if vector is None:
            raise ValueError("Thiếu vector của node văn bản")
        payload = {**base, **{key: value for key, value in node.items()
                   if key not in ("node_id", "image_bytes", "image_path", "nearby_node_ids", "paired_node_id")},
                   "has_embedding": True}
        points.append({"id": node["node_id"], "vector": vector, "payload": payload})
    return points


def _finish_index(document_id, doc, file_info, nodes, page_count, warning, settings, collection, previous_collection):
    base_metadata = {"document_id": str(document_id), "title": doc["title"], "doc_type": doc["doc_type"], "grade_level": doc["grade_level"], "topic_name": doc["topic_name"], "storage_path": doc["storage_path"], "document_created_at": doc["created_at"].isoformat() if doc.get("created_at") else None, "filename": file_info.get("filename"), "file_kind": "pdf", "page_count": page_count, "embedding_model": settings.embedding_model, "layout_version": LAYOUT_VERSION}
    vectors_by_id = {}
    note = (doc.get("extracted_text") or "").strip()
    if note:
        nodes = list(nodes) + [{"node_id": str(uuid.uuid5(document_id, f"note:{n}")), "modality": "manual_text", "page": None, "text": note[start:start + 1200]} for n, start in enumerate(range(0, len(note), 1200))]
    for kind, offset, total, batch in _embedding_batches(nodes):
        _index_progress(document_id, f"Đang tạo embedding {kind} {offset + 1}–{offset + len(batch)}/{total}")
        logger.info("Học liệu %s: batch %s %s-%s/%s, trang=%s", document_id, kind, offset + 1, offset + len(batch), total, sorted({node['page'] for node in batch if node.get('page') is not None}))
        started = time.monotonic()
        vectors = _embed_passages([node["text"] for node in batch])
        logger.info("Học liệu %s: embedding batch %s-%s hoàn tất sau %.1fs", document_id, offset + 1, offset + len(batch), time.monotonic() - started)
        vectors_by_id.update((node["node_id"], vector) for node, vector in zip(batch, vectors, strict=True))
    points = _build_node_points(nodes, base_metadata, vectors_by_id)
    _index_progress(document_id, "Đang lưu dữ liệu tìm kiếm…")
    delete_document_points(collection, str(document_id))
    for offset in range(0, len(points), 64):
        qdrant_request("PUT", f"/collections/{collection}/points?wait=true", json={"points": points[offset:offset + 64]})
    if previous_collection and previous_collection != collection:
        names = {item["name"] for item in qdrant_request("GET", "/collections")["result"]["collections"]}
        if previous_collection in names:
            delete_document_points(previous_collection, str(document_id))
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO public.document_indexes (document_id, status, collection_name, embedding_model, chunk_count, error_message, updated_at) VALUES (%s, 'ready', %s, %s, %s, %s, now()) ON CONFLICT (document_id) DO UPDATE SET status='ready', collection_name=EXCLUDED.collection_name, embedding_model=EXCLUDED.embedding_model, chunk_count=EXCLUDED.chunk_count, error_message=EXCLUDED.error_message, updated_at=now()", (document_id, collection, settings.embedding_model, len(points), warning))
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


@timed("rag.search.total")
def retrieve_materials_batch(queries: list[str], document_ids: list[str], limit: int = 5, *, collection: str | None = None) -> list[list[dict]]:
    if not document_ids:
        return [[] for _ in queries]
    collection = collection or get_settings().qdrant_materials_collection
    modalities = ["text", "table_text", "manual_text"]
    query_filter = {"must": [{"key": "document_id", "match": {"any": document_ids}},
                             {"key": "modality", "match": {"any": modalities}}]}
    event("rag.search.config", collection=collection, queries=len(queries), documents=len(document_ids), top_k=limit, batch_size=EMBEDDING_BATCH_SIZE)
    results = []
    for offset in range(0, len(queries), EMBEDDING_BATCH_SIZE):
        batch_started = time.monotonic()
        vectors = embed(queries[offset:offset + EMBEDDING_BATCH_SIZE], "query")
        body = {"searches": [{"query": vector, "filter": query_filter, "limit": limit, "with_payload": True} for vector in vectors]}
        batches = qdrant_request("POST", f"/collections/{collection}/points/query/batch", json=body)["result"]
        if len(batches) != len(vectors):
            raise ValueError("Qdrant trả thiếu kết quả batch truy vấn")
        event("rag.search.batch", collection=collection, first_query=offset + 1, queries=len(vectors), hits=[len(batch["points"]) for batch in batches], seconds=round(time.monotonic() - batch_started, 3))
        for batch in batches:
            results.append([{**point["payload"], "node_id": str(point["id"]), "similarity_score": point.get("score")}
                            for point in batch["points"] if point.get("payload", {}).get("modality") in modalities])
    return results


def retrieve_reference_exams(query: str, *, grade_level: int | None = None, top_k: int = 5) -> list[dict]:
    return retrieve_reference_exams_batch([query], grade_level=grade_level, top_k=top_k)[0]


@timed("rag.reference.total")
def retrieve_reference_exams_batch(queries: list[str], *, grade_level: int | None = None, top_k: int = 10) -> list[list[dict]]:
    if not queries:
        return []
    settings = get_settings()
    collection = document_collection(settings, "reference_exams")
    params = [collection, settings.embedding_model]
    grade_filter = ""
    if grade_level is not None:
        grade_filter = "AND d.grade_level = %s"
        params.append(grade_level)
    lookup_started = time.monotonic()
    with processing_step("reference.documents"):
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
    event("rag.reference.documents", grade=grade_level, documents=len(documents), queries=len(queries), seconds=round(time.monotonic() - lookup_started, 3))
    batches = retrieve_materials_batch(queries, list(documents), limit=top_k, collection=collection)
    results = []
    for hits in batches:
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
        results.append(items)
    return results


@timed("rag.expand.total")
def expand_materials(hits: list[dict], document_ids: list[str]) -> list[dict]:
    settings = get_settings()
    existing = {hit["node_id"] for hit in hits}
    page_questions = {}
    pages_by_document = {}
    for hit in hits:
        document_id, page = hit.get("document_id"), hit.get("page")
        if document_id in document_ids and type(page) is int and page > 0:
            page_questions.setdefault((document_id, page), set()).update(hit.get("for_questions") or [])
            pages_by_document.setdefault(document_id, set()).add(page)
    if page_questions:
        ensure_materials_collection()
    # Every question that reaches a page gets the same complete page context,
    # including nodes already returned by another question's original search.
    for hit in hits:
        key = (hit.get("document_id"), hit.get("page"))
        if key in page_questions:
            hit["for_questions"] = sorted(page_questions[key])

    expanded = []
    for document_id, pages in pages_by_document.items():
        document_started = time.monotonic()
        event("rag.expand.document.start", document_id=document_id, pages=sorted(pages))
        offset = None
        added = {page: [] for page in pages}
        while True:
            body = {
                "filter": {"must": [
                    {"key": "document_id", "match": {"value": document_id}},
                    {"key": "page", "match": {"any": sorted(pages)}},
                    {"key": "modality", "match": {"any": ["text", "table_text", "manual_text"]}},
                ]},
                "limit": 256, "with_payload": True, "with_vector": False,
            }
            if offset is not None:
                body["offset"] = offset
            result = qdrant_request("POST", f"/collections/{settings.qdrant_materials_collection}/points/scroll", json=body)["result"]
            for point in result["points"]:
                node_id = str(point["id"])
                payload = point.get("payload") or {}
                page = payload.get("page")
                if (node_id not in existing and payload.get("document_id") == document_id
                        and page in pages and payload.get("modality") in ("text", "table_text", "manual_text")):
                    existing.add(node_id)
                    added[page].append(node_id)
                    expanded.append({**payload, "node_id": node_id,
                                     "for_questions": sorted(page_questions[(document_id, page)]),
                                     "retrieval_origin": "same_page"})
            event("rag.expand.scroll", document_id=document_id, returned_nodes=len(result["points"]), has_more=result.get("next_page_offset") is not None)
            offset = result.get("next_page_offset")
            if offset is None:
                break
        event("rag.expand.document.end", document_id=document_id, pages=len(pages), added_nodes=sum(len(nodes) for nodes in added.values()), seconds=round(time.monotonic() - document_started, 3))
        for page, nodes in added.items():
            logger.info("RAG mở rộng document=%s trang=%s câu=%s thêm=%s node: %s",
                        document_id, page, sorted(page_questions[(document_id, page)]), len(nodes), nodes)
    return expanded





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
