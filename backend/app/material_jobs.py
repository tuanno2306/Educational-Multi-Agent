"""Temporary, process-local ingestion jobs for the materials page."""
import io
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from PIL import Image
from psycopg.types.json import Jsonb

from app.config import get_settings
from app.db import get_conn
from app.document_layout import parse_pdf
from app.multimodal import _image_part
from app.storage import storage_service
from app.routers.vectors import (
    _docling_worker, _embedding_lock, _embedding_batches, _embedding_with_retry,
    delete_document_points, document_collection, ensure_materials_collection, qdrant_request,
)

logger = logging.getLogger("uvicorn.error")
_jobs = {}
_lock = threading.RLock()
_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="material-staging")


class Cancelled(Exception):
    pass


def start(data, payload, file_info):
    job_id = uuid.uuid4()
    job = {"id": str(job_id), "status": "pending", "message": "Đang chờ xử lý", "cancel": threading.Event(), "done": threading.Event()}
    with _lock:
        _jobs[str(job_id)] = job
    future = _workers.submit(_run, job, data, payload, file_info)
    with _lock:
        job["future"] = future
    return str(job_id)


def get(job_id):
    with _lock:
        job = _jobs.get(str(job_id))
        return {k: job[k] for k in ("id", "status", "message") } if job else None


def cancel(job_id):
    with _lock:
        job = _jobs.get(str(job_id))
        if not job:
            return None
        if job["status"] == "ready":
            return "ready"
        if job["status"] == "cleanup_failed":
            job.update(status="indexing", message="Đang thử dọn dữ liệu tạm")
            _workers.submit(_retry_cleanup, job)
            return "cancelling"
        if job["status"] in ("failed", "cancelled"):
            return job["status"]
        job["cancel"].set()
        if job.get("future") and job["future"].cancel():
            job.update(status="cancelled", message="Đã hủy lượt đang chờ")
            job["done"].set()
            return "cancelled"
        job["message"] = "Đang chờ bước hiện tại kết thúc để hủy"
        return "cancelling"


def _check(job):
    if job["cancel"].is_set():
        raise Cancelled()


def _progress(job, message):
    _check(job)
    with _lock:
        job["status"] = "indexing"
        job["message"] = message
    logger.info("Học liệu tạm %s: %s", job["id"], message)


def _cleanup(job):
    failures = []
    if job.get("vectors_written"):
        try:
            delete_document_points(job["collection_name"], job["id"])
            job["vectors_written"] = False
        except Exception:
            logger.exception("Không xóa được vector học liệu tạm %s", job["id"])
            failures.append("Qdrant")
    if job.get("stored"):
        try:
            storage_service.delete_material_objects(job["id"], f"documents/{job['id']}.pdf")
            job["stored"] = False
        except Exception:
            logger.exception("Không xóa được file học liệu tạm %s", job["id"])
            failures.append("Storage")
    return failures


def _retry_cleanup(job):
    failures = _cleanup(job)
    with _lock:
        if failures:
            job.update(status="cleanup_failed", message=f"Chưa dọn được {', '.join(failures)}; thử chuyển trang lại để dọn tiếp")
        else:
            job.update(status="cancelled", message="Đã hủy và dọn dữ liệu tạm")


def _run(job, data, payload, file_info):
    document_id = uuid.UUID(job["id"])
    key = f"documents/{document_id}.pdf"
    settings = get_settings()
    try:
        _check(job)
        collection = document_collection(settings, payload.metadata.get("library"))
        job["collection_name"] = collection
        nodes, page_count, warning = _docling_worker.submit(parse_pdf, data, document_id, lambda msg: _progress(job, msg)).result()
        _progress(job, "Đang chờ tạo embedding")
        note = (payload.extracted_text or "").strip()
        if note:
            nodes += [{"node_id": str(uuid.uuid5(document_id, f"note:{n}")), "modality": "manual_text", "page": None, "text": note[start:start + 1200]} for n, start in enumerate(range(0, len(note), 1200))]
        now = datetime.now(timezone.utc)
        base = {"document_id": str(document_id), "title": payload.title, "doc_type": payload.doc_type, "grade_level": payload.grade_level, "topic_name": payload.topic_name, "storage_path": key, "document_created_at": now.isoformat(), "filename": file_info.get("filename"), "file_kind": "pdf", "page_count": page_count, "embedding_model": settings.nvidia_embedding_model, "layout_version": "layout-v1"}
        points = []
        with _embedding_lock:
            for kind, offset, total, batch in _embedding_batches(nodes):
                _progress(job, f"Đang tạo embedding {kind} {offset + 1}–{offset + len(batch)}/{total}")
                inputs = []
                for node in batch:
                    if "image_bytes" in node:
                        with Image.open(io.BytesIO(node["image_bytes"])) as image:
                            inputs.append(_image_part(image)["image_url"]["url"])
                    else:
                        inputs.append(node["text"])
                vectors = _embedding_with_retry(inputs)
                _check(job)
                for node, vector in zip(batch, vectors):
                    metadata = {**base, **{k: v for k, v in node.items() if k not in ("node_id", "image_bytes")}}
                    if "image_bytes" in node:
                        metadata["image_path"] = f"materials/{document_id}/regions/{node['node_id']}.png"
                    points.append({"id": node["node_id"], "vector": vector, "payload": metadata})

        _progress(job, "Đang lưu học liệu đã xử lý")
        ensure_materials_collection(collection)
        _check(job)
        job["stored"] = True  # cleanup is needed even if an upload fails partway through
        storage_service.put_object_bytes(key, data, "application/pdf")
        for node in nodes:
            if "image_bytes" in node:
                _check(job)
                storage_service.put_object_bytes(f"materials/{document_id}/regions/{node['node_id']}.png", node["image_bytes"], "image/png")
        for offset in range(0, len(points), 64):
            _check(job)
            job["vectors_written"] = True
            qdrant_request("PUT", f"/collections/{collection}/points?wait=true", json={"points": points[offset:offset + 64]})
        # Coordinate the final publish with cancellation: never publish after a confirmed cancel.
        with _lock:
            _check(job)
            with get_conn() as conn, conn.cursor() as cur:
                metadata = {**payload.metadata, "file_info": file_info}
                cur.execute("INSERT INTO public.documents (id, title, doc_type, grade_level, topic_name, storage_path, extracted_text, metadata, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", (document_id, payload.title, payload.doc_type, payload.grade_level, payload.topic_name, key, payload.extracted_text, Jsonb(metadata), now))
                cur.execute("INSERT INTO public.document_indexes (document_id, status, collection_name, embedding_model, chunk_count, error_message) VALUES (%s,'ready',%s,%s,%s,%s)", (document_id, collection, settings.nvidia_embedding_model, len(points), warning))
                conn.commit()
            job.update(status="ready", message="Đã xử lý xong")
    except Exception as exc:
        failures = _cleanup(job)
        with _lock:
            if failures:
                job.update(status="cleanup_failed", message=f"Chưa dọn được {', '.join(failures)}; thử chuyển trang lại để dọn tiếp")
            elif isinstance(exc, Cancelled):
                job.update(status="cancelled", message="Đã hủy và dọn dữ liệu tạm")
            else:
                logger.exception("Học liệu tạm %s thất bại", document_id)
                job.update(status="failed", message=str(getattr(exc, "detail", None) or exc)[:500])
    finally:
        job["done"].set()
