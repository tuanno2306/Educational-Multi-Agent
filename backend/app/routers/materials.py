import io
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import ValidationError
from psycopg.types.json import Jsonb
from app.auth import User, require_staff
from app.db import get_conn
from app.multimodal import inspect_upload
from app.schemas import DocumentCreate, DocumentLibrary
from app.storage import storage_service
from app.config import get_settings
from app.routers.vectors import delete_document_points, document_collection, index_document, qdrant_request
from app import material_jobs

router = APIRouter(prefix="/api", tags=["materials"])
_material_queue = ThreadPoolExecutor(max_workers=2, thread_name_prefix="materials")
logger = logging.getLogger("eduagent")
DOCUMENT_FORBIDDEN_DETAIL = "Chỉ người tải lên hoặc quản trị viên được thực hiện thao tác này."


def _can_manage_document(user: User, uploaded_by: UUID | None) -> bool:
    return user.role == "admin" or (uploaded_by is not None and uploaded_by == user.id)


def _is_allowed_file_key(object_key: str) -> bool:
    if not object_key or "\\" in object_key or "\x00" in object_key:
        return False
    parts = object_key.split("/")
    if len(parts) < 2 or parts[0] not in ("documents", "materials"):
        return False
    return not any(part in ("", ".", "..") for part in parts)


@router.post("/material-jobs", status_code=202)
async def start_material_job(
    file: UploadFile = File(...), title: str = Form(...), doc_type: str = Form(...),
    grade_level: int = Form(...), topic_name: str = Form(""), extracted_text: str = Form(""),
    library: DocumentLibrary = Form("materials"),
    user: User = Depends(require_staff),
):
    if Path(file.filename or "").suffix.lower() != ".pdf":
        raise HTTPException(400, "Học liệu chỉ hỗ trợ PDF")
    data = await file.read(50 * 1024 * 1024 + 1)
    if not data or len(data) > 50 * 1024 * 1024:
        raise HTTPException(400, "PDF rỗng hoặc vượt quá 50 MB")
    try:
        file_info = inspect_upload(data, file.filename or "")
    except Exception as exc:  # pypdf báo tệp hỏng bằng nhiều loại lỗi khác nhau
        raise HTTPException(400, "Không đọc được tệp PDF. Hãy kiểm tra lại tệp.") from exc
    try:
        payload = DocumentCreate(
            title=title.strip(), doc_type="reference" if library == "reference_exams" else doc_type,
            grade_level=grade_level, topic_name=topic_name.strip() or None,
            extracted_text=extracted_text.strip() or None, storage_path="temporary.pdf",
            metadata={"library": library},
        )
    except (ValueError, ValidationError) as exc:
        raise HTTPException(400, "Thông tin hoặc tệp học liệu không hợp lệ") from exc
    return {"id": material_jobs.start(data, payload, file_info, owner_id=user.id)}


@router.get("/material-jobs/{job_id}")
def material_job_status(job_id: UUID, user: User = Depends(require_staff)):
    result = material_jobs.get(job_id, user=user)
    if not result:
        raise HTTPException(404, "Không tìm thấy lượt xử lý tạm")
    return result


@router.post("/material-jobs/{job_id}/cancel")
def cancel_material_job(job_id: UUID, user: User = Depends(require_staff)):
    status = material_jobs.cancel(job_id, user=user)
    if status is None:
        raise HTTPException(404, "Không tìm thấy lượt xử lý tạm")
    return {"status": status}


@router.post("/files/upload")
async def upload_file(
    file: UploadFile = File(...),
    folder: str = Form("documents"),
):
    if folder != "documents":
        raise HTTPException(status_code=400, detail="Thư mục tải lên không được hỗ trợ.")
    if Path(file.filename or "").suffix.lower() != ".pdf":
        raise HTTPException(status_code=400, detail="Học liệu chỉ hỗ trợ PDF. Hãy chuyển tệp sang PDF trước khi tải lên.")

    data = await file.read(50 * 1024 * 1024 + 1)
    if not data:
        raise HTTPException(status_code=400, detail="File tải lên bị rỗng")
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="File vượt quá giới hạn 50MB")

    try:
        file_info = inspect_upload(data, file.filename or "")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Không đọc được tệp: {exc}") from exc

    try:
        uploaded = storage_service.upload_bytes(
            data=data,
            filename=file.filename or "upload.bin",
            folder=folder,
            content_type=file.content_type,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    return {
        **uploaded,
        "filename": file.filename,
        "file_info": file_info,
    }


@router.get("/files/{object_key:path}")
def get_file(object_key: str):
    if not _is_allowed_file_key(object_key):
        raise HTTPException(status_code=404, detail="Không tìm thấy tệp.")
    try:
        data, content_type = storage_service.get_object_bytes(object_key)
        return Response(
            content=data,
            media_type=content_type,
            headers={"X-Content-Type-Options": "nosniff"},
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Không thể đọc file từ Supabase Storage: {exc}") from exc


@router.get("/documents")
def list_documents(
    grade_level: int | None = None,
    library: DocumentLibrary = "materials",
    user: User = Depends(require_staff),
):
    # Existing documents predate the library marker and belong to Học liệu.
    filters = ["COALESCE(d.metadata->>'library', 'materials') = %s"]
    params = [library]
    if grade_level is not None:
        filters.append("d.grade_level = %s")
        params.append(grade_level)
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT d.*, u.full_name AS uploaded_by_name,
                   i.status AS index_status, i.error_message AS index_error, i.chunk_count, i.collection_name, i.embedding_model
            FROM public.documents d
            LEFT JOIN public.users u ON u.id = d.uploaded_by
            LEFT JOIN public.document_indexes i ON i.document_id = d.id
            WHERE {' AND '.join(filters)}
            ORDER BY d.created_at DESC
            """,
            params,
        )
        items = cur.fetchall()
    settings = get_settings()
    expected_collection = document_collection(settings, library)
    for item in items:
        item["can_manage"] = _can_manage_document(user, item.get("uploaded_by"))
        if item["index_status"] == "ready" and (item["collection_name"] != expected_collection or item.get("embedding_model") != settings.embedding_model):
            item.update(index_status="needs_reindex", index_error="Lập chỉ mục lại bằng model embedding hiện tại.")
    return {"items": items}


def _index_in_background(document_id: UUID):
    try:
        index_document(document_id)
    except Exception:
        logger.exception("Tác vụ lập chỉ mục học liệu %s thất bại", document_id)
        # Catch failures before index_document can update the status itself.
        try:
            with get_conn() as conn, conn.cursor() as cur:
                cur.execute("UPDATE public.document_indexes SET status='failed', error_message=COALESCE(error_message, 'Không thể xử lý học liệu; vui lòng thử lại.'), updated_at=now() WHERE document_id=%s AND status IN ('pending', 'indexing')", (document_id,))
                conn.commit()
        except Exception:
            pass


def _enqueue_document(document_id: UUID):
    logger.info("Học liệu %s: đã vào hàng chờ xử lý", document_id)
    _material_queue.submit(_index_in_background, document_id)


@router.post("/documents", status_code=201)
def create_document(
    payload: DocumentCreate,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_staff),
):
    # Chỉ nhận tệp do /files/upload tạo: học liệu trỏ tới tệp khác sẽ đọc và xóa được đề hoặc bài làm của người khác.
    if not (_is_allowed_file_key(payload.storage_path) and payload.storage_path.startswith("documents/")):
        raise HTTPException(400, "Tệp học liệu không hợp lệ. Hãy tải tệp lên lại.")
    settings = get_settings()
    collection = document_collection(settings, payload.metadata.get("library"))
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.documents (
              title, doc_type, grade_level, topic_name, storage_path, extracted_text, metadata, uploaded_by
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)
            RETURNING id, title, doc_type, grade_level, topic_name, storage_path, extracted_text, metadata, uploaded_by, created_at
            """,
            (
                payload.title,
                payload.doc_type,
                payload.grade_level,
                payload.topic_name,
                payload.storage_path,
                payload.extracted_text,
                Jsonb(payload.metadata),
                user.id,
            ),
        )
        row = cur.fetchone()
        cur.execute("INSERT INTO public.document_indexes (document_id, status, collection_name, embedding_model) VALUES (%s, 'pending', %s, %s)", (row["id"], collection, settings.embedding_model))
        conn.commit()
    background_tasks.add_task(_enqueue_document, row["id"])
    return {
        **row,
        "uploaded_by_name": user.full_name,
        "can_manage": True,
        "index_status": "pending",
        "index_error": None,
        "chunk_count": 0,
    }


@router.post("/documents/{document_id}/retry-index", status_code=202)
def retry_index(
    document_id: UUID,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_staff),
):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT metadata, uploaded_by FROM public.documents WHERE id=%s FOR UPDATE", (document_id,))
        document = cur.fetchone()
        if not document:
            raise HTTPException(404, "Không tìm thấy học liệu")
        if not _can_manage_document(user, document["uploaded_by"]):
            raise HTTPException(status_code=403, detail=DOCUMENT_FORBIDDEN_DETAIL)
        library = (document["metadata"] or {}).get("library")
        collection = document_collection(get_settings(), library)
        cur.execute(
            """
            UPDATE public.document_indexes SET status='pending', error_message=NULL, updated_at=now()
            WHERE document_id=%s AND (status='failed' OR (status='ready' AND (collection_name<>%s OR embedding_model<>%s)))
            RETURNING document_id
            """,
            (document_id, collection, get_settings().embedding_model),
        )
        if not cur.fetchone():
            raise HTTPException(409, "Học liệu không tồn tại hoặc không ở trạng thái cần thử lại")
        conn.commit()
    background_tasks.add_task(_enqueue_document, document_id)
    return {"status": "pending"}


@router.delete("/documents/{document_id}")
def delete_document(document_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT d.storage_path, d.metadata, d.uploaded_by, i.status, i.collection_name FROM public.documents d LEFT JOIN public.document_indexes i ON i.document_id=d.id WHERE d.id=%s FOR UPDATE OF d", (document_id,))
        document = cur.fetchone()
        if not document:
            raise HTTPException(status_code=404, detail="Không tìm thấy học liệu")
        if not _can_manage_document(user, document["uploaded_by"]):
            raise HTTPException(status_code=403, detail=DOCUMENT_FORBIDDEN_DETAIL)
        if document["status"] in ("pending", "indexing"):
            raise HTTPException(409, "Đang xử lý học liệu; hãy chờ hoàn tất trước khi xóa")
        collection = document_collection(get_settings(), (document["metadata"] or {}).get("library"))
        try:
            names = {item["name"] for item in qdrant_request("GET", "/collections")["result"]["collections"]}
            archived = (document["metadata"] or {}).get("previous_vector_collections", [])
            for name in dict.fromkeys((collection, document["collection_name"], *archived)):
                if name in names:
                    delete_document_points(name, str(document_id))
            cur.execute("SELECT COUNT(*) AS count FROM public.documents WHERE storage_path=%s AND id<>%s", (document["storage_path"], document_id))
            original_key = document["storage_path"] if cur.fetchone()["count"] == 0 else None
            storage_service.delete_material_objects(str(document_id), original_key)
        except (RuntimeError, HTTPException) as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            cur.execute("UPDATE public.document_indexes SET status='failed', error_message=%s, updated_at=now() WHERE document_id=%s", (f"Xóa chưa hoàn tất: {detail}"[:500], document_id))
            conn.commit()
            raise HTTPException(503, f"Xóa chưa hoàn tất: {detail}. Hãy thử xóa lại.") from exc
        cur.execute("DELETE FROM public.documents WHERE id = %s RETURNING id", (document_id,))
        deleted = cur.fetchone()
        conn.commit()
        return {"deleted": True, "id": str(document_id)}


