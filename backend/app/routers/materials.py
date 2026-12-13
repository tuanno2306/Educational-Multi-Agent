import io
from uuid import UUID

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile
from psycopg.types.json import Jsonb
from pypdf import PdfReader

from app.db import get_conn
from app.schemas import DocumentCreate, QuestionCreate
from app.storage import storage_service

router = APIRouter(prefix="/api", tags=["materials"])


def _extract_text_from_upload(data: bytes, filename: str, content_type: str | None) -> str | None:
    lower = filename.lower()
    if lower.endswith(".pdf") or (content_type and "pdf" in content_type):
        try:
            reader = PdfReader(io.BytesIO(data))
            pages = [page.extract_text() or "" for page in reader.pages]
            text = "\n\n".join(p.strip() for p in pages if p.strip())
            return text or None
        except Exception:
            return None
    if lower.endswith((".txt", ".md")):
        try:
            return data.decode("utf-8", errors="ignore").strip() or None
        except Exception:
            return None
    return None


@router.post("/files/upload")
async def upload_file(
    file: UploadFile = File(...),
    folder: str = Form("questions"),
):
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="File tải lên bị rỗng")
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="File vượt quá giới hạn 50MB")

    try:
        uploaded = storage_service.upload_bytes(
            data=data,
            filename=file.filename or "upload.bin",
            folder=folder,
            content_type=file.content_type,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    extracted_text = _extract_text_from_upload(data, file.filename or "", file.content_type)
    return {
        **uploaded,
        "filename": file.filename,
        "extracted_text": extracted_text,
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
                SELECT id, title, doc_type, grade_level, topic_name, storage_path,
                       extracted_text, metadata, created_at
                FROM public.documents
                WHERE grade_level = %s
                ORDER BY created_at DESC
                """,
                (grade_level,),
            )
        else:
            cur.execute(
                """
                SELECT id, title, doc_type, grade_level, topic_name, storage_path,
                       extracted_text, metadata, created_at
                FROM public.documents
                ORDER BY created_at DESC
                """
            )
        return {"items": cur.fetchall()}


@router.post("/documents", status_code=201)
def create_document(payload: DocumentCreate):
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
        conn.commit()
        return row


@router.delete("/documents/{document_id}")
def delete_document(document_id: UUID):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM public.documents WHERE id = %s RETURNING id", (document_id,))
        deleted = cur.fetchone()
        conn.commit()
        if not deleted:
            raise HTTPException(status_code=404, detail="Không tìm thấy học liệu")
        return {"deleted": True, "id": str(document_id)}


@router.get("/questions")
def list_questions(grade_level: int | None = None, document_id: UUID | None = None):
    with get_conn() as conn, conn.cursor() as cur:
        clauses: list[str] = []
        params: list[object] = []
        if grade_level is not None:
            clauses.append("q.grade_level = %s")
            params.append(grade_level)
        if document_id is not None:
            clauses.append("q.document_id = %s")
            params.append(document_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cur.execute(
            f"""
            SELECT q.id, q.document_id, d.title AS document_title, q.grade_level, q.topic_name,
                   q.question_type, q.content, q.reference_answer, q.difficulty_level,
                   q.target_dimensions, q.metadata, q.created_at
            FROM public.questions q
            LEFT JOIN public.documents d ON d.id = q.document_id
            {where_sql}
            ORDER BY q.created_at DESC
            """,
            params,
        )
        return {"items": cur.fetchall()}


@router.post("/questions", status_code=201)
def create_question(payload: QuestionCreate):
    meta = dict(payload.metadata or {})
    if payload.image_object_key:
        meta["image_object_key"] = payload.image_object_key
        meta["image_url"] = f"/api/files/{payload.image_object_key}"

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.questions (
              document_id, grade_level, topic_name, question_type, content,
              reference_answer, difficulty_level, target_dimensions, metadata
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)
            RETURNING id, document_id, grade_level, topic_name, question_type, content,
                      reference_answer, difficulty_level, target_dimensions, metadata, created_at
            """,
            (
                payload.document_id,
                payload.grade_level,
                payload.topic_name,
                payload.question_type,
                payload.content,
                payload.reference_answer,
                payload.difficulty_level,
                Jsonb(payload.target_dimensions),
                Jsonb(meta),
            ),
        )
        row = cur.fetchone()
        conn.commit()
        return row


@router.delete("/questions/{question_id}")
def delete_question(question_id: UUID):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM public.questions WHERE id = %s RETURNING id", (question_id,))
        deleted = cur.fetchone()
        conn.commit()
        if not deleted:
            raise HTTPException(status_code=404, detail="Không tìm thấy câu hỏi")
        return {"deleted": True, "id": str(question_id)}
