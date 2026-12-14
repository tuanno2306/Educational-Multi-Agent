import io
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, Response, UploadFile
from psycopg.types.json import Jsonb
from app.db import get_conn
from app.multimodal import inspect_upload
from app.schemas import DocumentCreate
from app.storage import storage_service
from app.config import get_settings
from app.routers.vectors import index_document, qdrant_request

router = APIRouter(prefix="/api", tags=["materials"])


@router.post("/files/upload")
async def upload_file(
    file: UploadFile = File(...),
    folder: str = Form("documents"),
):
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="File tải lên bị rỗng")
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="File vượt quá giới hạn 50MB")
    if folder == "documents" and Path(file.filename or "").suffix.lower() != ".pdf":
        raise HTTPException(status_code=400, detail="Học liệu chỉ hỗ trợ PDF. Hãy chuyển tệp sang PDF trước khi tải lên.")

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
    try:
        data, content_type = storage_service.get_object_bytes(object_key)
        return Response(content=data, media_type=content_type)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Không thể đọc file từ Supabase Storage: {exc}") from exc


@router.get("/documents")
def list_documents(grade_level: int | None = None):
    with get_conn() as conn, conn.cursor() as cur:
        if grade_level is not None:
            cur.execute(
                """
                SELECT d.*, i.status AS index_status, i.error_message AS index_error, i.chunk_count
                FROM public.documents d LEFT JOIN public.document_indexes i ON i.document_id = d.id
                WHERE d.grade_level = %s
                ORDER BY d.created_at DESC
                """,
                (grade_level,),
            )
        else:
            cur.execute(
                """
                SELECT d.*, i.status AS index_status, i.error_message AS index_error, i.chunk_count
                FROM public.documents d LEFT JOIN public.document_indexes i ON i.document_id = d.id
                ORDER BY d.created_at DESC
                """
            )
        return {"items": cur.fetchall()}


def _index_in_background(document_id: UUID):
    try:
        index_document(document_id)
    except Exception:
        # Catch failures before index_document can update the status itself.
        try:
            with get_conn() as conn, conn.cursor() as cur:
                cur.execute("UPDATE public.document_indexes SET status='failed', error_message=COALESCE(error_message, 'Không thể xử lý học liệu; vui lòng thử lại.'), updated_at=now() WHERE document_id=%s AND status IN ('pending', 'indexing')", (document_id,))
                conn.commit()
        except Exception:
            pass


@router.post("/documents", status_code=201)
def create_document(payload: DocumentCreate, background_tasks: BackgroundTasks):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.documents (
              title, doc_type, grade_level, topic_name, storage_path, extracted_text, metadata
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
            RETURNING id, title, doc_type, grade_level, topic_name, storage_path, extracted_text, metadata, created_at
            """,
            (
                payload.title,
                payload.doc_type,
                payload.grade_level,
                payload.topic_name,
                payload.storage_path,
                payload.extracted_text,
                Jsonb(payload.metadata),
            ),
        )
        row = cur.fetchone()
        settings = get_settings()
        cur.execute("INSERT INTO public.document_indexes (document_id, status, collection_name, embedding_model) VALUES (%s, 'pending', %s, %s)", (row["id"], settings.qdrant_materials_collection, settings.nvidia_embedding_model))
        conn.commit()
    background_tasks.add_task(_index_in_background, row["id"])
    return {**row, "index_status": "pending", "index_error": None, "chunk_count": 0}


@router.post("/documents/{document_id}/retry-index", status_code=202)
def retry_index(document_id: UUID, background_tasks: BackgroundTasks):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("UPDATE public.document_indexes SET status='pending', error_message=NULL, updated_at=now() WHERE document_id=%s AND status='failed' RETURNING document_id", (document_id,))
        if not cur.fetchone():
            raise HTTPException(409, "Học liệu không tồn tại hoặc không ở trạng thái cần thử lại")
        conn.commit()
    background_tasks.add_task(_index_in_background, document_id)
    return {"status": "pending"}


@router.delete("/documents/{document_id}")
def delete_document(document_id: UUID):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT i.status FROM public.documents d LEFT JOIN public.document_indexes i ON i.document_id=d.id WHERE d.id=%s", (document_id,))
        document = cur.fetchone()
        if not document:
            raise HTTPException(status_code=404, detail="Không tìm thấy học liệu")
        if document["status"] in ("pending", "indexing"):
            raise HTTPException(409, "Đang xử lý học liệu; hãy chờ hoàn tất trước khi xóa")
        settings = get_settings()
        if document["status"] in ("ready", "failed"):
            names = {item["name"] for item in qdrant_request("GET", "/collections")["result"]["collections"]}
            if settings.qdrant_materials_collection in names:
                qdrant_request("POST", f"/collections/{settings.qdrant_materials_collection}/points/delete?wait=true", json={"filter": {"must": [{"key": "document_id", "match": {"value": str(document_id)}}]}})
        cur.execute("DELETE FROM public.documents WHERE id = %s RETURNING id", (document_id,))
        deleted = cur.fetchone()
        conn.commit()
        return {"deleted": True, "id": str(document_id)}


