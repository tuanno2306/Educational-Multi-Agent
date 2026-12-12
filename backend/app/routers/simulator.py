from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb

from app.agents.simulator import serialize_sse, simulator_agent
from app.config import get_settings
from app.db import get_conn
from app.schemas import SimulationStreamRequest

router = APIRouter(prefix="/api/simulator", tags=["simulator"])


def _resolve_question(payload: SimulationStreamRequest, fallback_grade: int) -> dict[str, Any]:
    with get_conn() as conn, conn.cursor() as cur:
        if payload.question_id:
            cur.execute(
                """
                SELECT id, document_id, grade_level, topic_name, question_type,
                       content, reference_answer, difficulty_level, target_dimensions, metadata
                FROM public.questions
                WHERE id = %s
                """,
                (payload.question_id,),
            )
            q = cur.fetchone()
            if not q:
                raise HTTPException(status_code=404, detail="Không tìm thấy câu hỏi đã chọn")
            return q

        if not payload.ad_hoc_question_content or not payload.ad_hoc_question_content.strip():
            raise HTTPException(
                status_code=400,
                detail="Cần chọn câu hỏi có sẵn hoặc nhập nội dung câu hỏi để chạy Simulator",
            )

        meta: dict[str, Any] = {"source": "ad_hoc_simulator"}
        if payload.ad_hoc_question_image_key:
            meta["image_object_key"] = payload.ad_hoc_question_image_key
            meta["image_url"] = f"/api/files/{payload.ad_hoc_question_image_key}"

        cur.execute(
            """
            INSERT INTO public.questions (
              document_id, grade_level, topic_name, question_type, content, metadata
            )
            VALUES (%s, %s, %s, 'essay', %s, %s::jsonb)
            RETURNING id, document_id, grade_level, topic_name, question_type,
                      content, reference_answer, difficulty_level, target_dimensions, metadata
            """,
            (
                payload.document_id,
                payload.ad_hoc_question_grade_level or fallback_grade,
                payload.ad_hoc_question_topic,
                payload.ad_hoc_question_content.strip(),
                Jsonb(meta),
            ),
        )
        q = cur.fetchone()
        conn.commit()
        return q


@router.post("/stream")
def stream_simulation(payload: SimulationStreamRequest):
    settings = get_settings()

    # Tải danh sách hồ sơ học sinh từ View v_student_simulator_context
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT *
            FROM public.v_student_simulator_context
            WHERE student_profile_id = ANY(%s)
            ORDER BY student_code NULLS LAST, full_name
            """,
            (payload.student_profile_ids,),
        )
        profiles = cur.fetchall()
        if not profiles:
            raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ học sinh nào để mô phỏng")

        fallback_grade = profiles[0].get("grade_level") or 8

        document = None
        doc_id = payload.document_id
        if doc_id:
            cur.execute(
                """
                SELECT id, title, doc_type, grade_level, topic_name, storage_path, extracted_text
                FROM public.documents
                WHERE id = %s
                """,
                (doc_id,),
            )
            document = cur.fetchone()

    question = _resolve_question(payload, fallback_grade)
    effective_doc_id = payload.document_id or question.get("document_id")
    if document is None and effective_doc_id:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, title, doc_type, grade_level, topic_name, storage_path, extracted_text
                FROM public.documents
                WHERE id = %s
                """,
                (effective_doc_id,),
            )
            document = cur.fetchone()

    effective_temp = settings.simulator_temperature if payload.temperature is None else payload.temperature
    effective_classroom_id = payload.classroom_id or profiles[0].get("classroom_id")
    run_title = payload.title or f"Mô phỏng: {(question['content'][:60] + '...') if len(question['content']) > 60 else question['content']}"

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.simulation_runs (
              classroom_id, document_id, title, llm_model, prompt_version, config, status
            )
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, 'running')
            RETURNING id
            """,
            (
                effective_classroom_id,
                effective_doc_id,
                run_title,
                settings.simulator_model,
                settings.simulator_prompt_version,
                Jsonb(
                    {
                        "enable_thinking": payload.enable_thinking,
                        "temperature": effective_temp,
                        "max_completion_tokens": payload.max_completion_tokens,
                        "seed": payload.seed,
                        "student_count": len(profiles),
                    }
                ),
            ),
        )
        run_id = cur.fetchone()["id"]
        conn.commit()

    def event_generator():
        yield serialize_sse(
            {
                "type": "run_created",
                "run_id": str(run_id),
                "question_id": str(question["id"]),
                "title": run_title,
                "model": settings.simulator_model,
                "total_students": len(profiles),
            }
        )

        completed_count = 0
        failed_count = 0

        for idx, profile in enumerate(profiles):
            sp_id = str(profile["student_profile_id"])
            yield serialize_sse(
                {
                    "type": "student_start",
                    "index": idx,
                    "student_profile_id": sp_id,
                    "student_code": profile.get("student_code"),
                    "full_name": profile.get("full_name"),
                    "differentiation_band": profile.get("differentiation_band"),
                    "current_total_score": profile.get("current_total_score"),
                }
            )

            try:
                final_result: dict[str, Any] | None = None
                for evt in simulator_agent.stream_student_simulation(
                    profile=profile,
                    question=question,
                    document=document,
                    enable_thinking=payload.enable_thinking,
                    temperature=effective_temp,
                    max_completion_tokens=payload.max_completion_tokens,
                    seed=payload.seed + idx,
                ):
                    if evt["type"] in ("thinking_delta", "answer_delta"):
                        yield serialize_sse(
                            {
                                "type": evt["type"],
                                "student_profile_id": sp_id,
                                "delta": evt["delta"],
                            }
                        )
                    elif evt["type"] == "completed":
                        final_result = evt

                if final_result is None:
                    raise RuntimeError("Model không trả về kết quả hoàn chỉnh")

                with get_conn() as conn, conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO public.simulated_answers (
                          run_id, student_profile_id, question_id,
                          profile_snapshot, simulated_thought_process, simulated_answer,
                          token_usage, latency_ms
                        )
                        VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s)
                        RETURNING id
                        """,
                        (
                            run_id,
                            profile["student_profile_id"],
                            question["id"],
                            Jsonb(final_result["profile_snapshot"]),
                            final_result["simulated_thought_process"],
                            final_result["simulated_answer"] or "(Học sinh bỏ trống bài làm)",
                            Jsonb(final_result["token_usage"]),
                            final_result["latency_ms"],
                        ),
                    )
                    answer_id = cur.fetchone()["id"]
                    conn.commit()

                completed_count += 1
                yield serialize_sse(
                    {
                        "type": "student_done",
                        "student_profile_id": sp_id,
                        "simulated_answer_id": str(answer_id),
                        "latency_ms": final_result["latency_ms"],
                        "token_usage": final_result["token_usage"],
                    }
                )
            except Exception as exc:
                failed_count += 1
                yield serialize_sse(
                    {
                        "type": "student_error",
                        "student_profile_id": sp_id,
                        "error": str(exc),
                    }
                )

        final_status = "completed" if completed_count > 0 else "failed"
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE public.simulation_runs
                SET status = %s, completed_at = now()
                WHERE id = %s
                """,
                (final_status, run_id),
            )
            conn.commit()

        yield serialize_sse(
            {
                "type": "run_completed",
                "run_id": str(run_id),
                "status": final_status,
                "completed_count": completed_count,
                "failed_count": failed_count,
            }
        )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/runs")
def list_simulation_runs(limit: int = 20):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT r.id, r.classroom_id, c.name AS classroom_name,
                   r.document_id, d.title AS document_title,
                   r.title, r.llm_model, r.prompt_version, r.config,
                   r.status, r.created_at, r.completed_at,
                   COUNT(sa.id) AS answer_count
            FROM public.simulation_runs r
            LEFT JOIN public.classrooms c ON c.id = r.classroom_id
            LEFT JOIN public.documents d ON d.id = r.document_id
            LEFT JOIN public.simulated_answers sa ON sa.run_id = r.id
            GROUP BY r.id, c.name, d.title
            ORDER BY r.created_at DESC
            LIMIT %s
            """,
            (limit,),
        )
        return {"items": cur.fetchall()}


@router.get("/runs/{run_id}")
def get_simulation_run_detail(run_id: UUID):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT r.*, c.name AS classroom_name, d.title AS document_title
            FROM public.simulation_runs r
            LEFT JOIN public.classrooms c ON c.id = r.classroom_id
            LEFT JOIN public.documents d ON d.id = r.document_id
            WHERE r.id = %s
            """,
            (run_id,),
        )
        run = cur.fetchone()
        if not run:
            raise HTTPException(status_code=404, detail="Không tìm thấy phiên mô phỏng")

        cur.execute(
            """
            SELECT sa.id, sa.student_profile_id, sa.question_id,
                   q.content AS question_content, q.metadata AS question_metadata,
                   q.grade_level AS question_grade_level, q.topic_name AS question_topic_name,
                   sa.profile_snapshot, sa.simulated_thought_process, sa.simulated_answer,
                   sa.token_usage, sa.latency_ms, sa.created_at
            FROM public.simulated_answers sa
            JOIN public.questions q ON q.id = sa.question_id
            WHERE sa.run_id = %s
            ORDER BY sa.created_at ASC
            """,
            (run_id,),
        )
        run["answers"] = cur.fetchall()
        return run
