from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.agents.simulator import serialize_sse, simulator_agent
from app.config import get_settings
from app.db import get_conn
from app.schemas import SimulationStreamRequest

router = APIRouter(prefix="/api/simulator", tags=["simulator"])


@router.post("/stream")
def stream_simulation(payload: SimulationStreamRequest):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT * FROM public.v_student_simulator_context
            WHERE student_profile_id = ANY(%s)
            ORDER BY student_code NULLS LAST, full_name
            """,
            (payload.student_profile_ids,),
        )
        profiles = cur.fetchall()
        if not profiles:
            raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ học sinh nào để mô phỏng")

        if payload.question_id:
            cur.execute(
                """
                SELECT id, document_id, grade_level, topic_name, content, metadata
                FROM public.questions WHERE id = %s
                """,
                (payload.question_id,),
            )
            question = cur.fetchone()
            if not question:
                raise HTTPException(status_code=404, detail="Không tìm thấy câu hỏi đã chọn")
        else:
            content = (payload.ad_hoc_question_content or "").strip()
            if not content:
                raise HTTPException(status_code=400, detail="Cần chọn hoặc nhập câu hỏi để chạy Simulator")
            question = {
                "content": content,
                "grade_level": payload.ad_hoc_question_grade_level or profiles[0].get("grade_level") or 8,
                "topic_name": payload.ad_hoc_question_topic,
                "metadata": {"image_object_key": payload.ad_hoc_question_image_key},
            }

        document = None
        document_id = payload.document_id or question.get("document_id")
        if document_id:
            cur.execute(
                """
                SELECT id, title, doc_type, grade_level, topic_name, storage_path, extracted_text
                FROM public.documents WHERE id = %s
                """,
                (document_id,),
            )
            document = cur.fetchone()

    settings = get_settings()
    temperature = settings.simulator_temperature if payload.temperature is None else payload.temperature

    def event_generator():
        completed_count = 0
        failed_count = 0
        for index, profile in enumerate(profiles):
            profile_id = str(profile["student_profile_id"])
            yield serialize_sse({
                "type": "student_start",
                "index": index,
                "student_profile_id": profile_id,
                "student_code": profile.get("student_code"),
                "full_name": profile.get("full_name"),
                "differentiation_band": profile.get("differentiation_band"),
                "current_total_score": profile.get("current_total_score"),
            })
            try:
                final_result: dict[str, Any] | None = None
                for event in simulator_agent.stream_student_simulation(
                    profile=profile,
                    question=question,
                    document=document,
                    enable_thinking=payload.enable_thinking,
                    temperature=temperature,
                    max_completion_tokens=payload.max_completion_tokens,
                    seed=payload.seed + index,
                ):
                    if event["type"] in ("thinking_delta", "answer_delta"):
                        yield serialize_sse({
                            "type": event["type"],
                            "student_profile_id": profile_id,
                            "delta": event["delta"],
                        })
                    elif event["type"] == "completed":
                        final_result = event

                if final_result is None:
                    raise RuntimeError("Model không trả về kết quả hoàn chỉnh")
                completed_count += 1
                yield serialize_sse({
                    "type": "student_done",
                    "student_profile_id": profile_id,
                    "latency_ms": final_result["latency_ms"],
                    "token_usage": final_result["token_usage"],
                })
            except Exception as exc:
                failed_count += 1
                yield serialize_sse({"type": "student_error", "student_profile_id": profile_id, "error": str(exc)})

        yield serialize_sse({
            "type": "run_completed",
            "status": "completed" if completed_count else "failed",
            "completed_count": completed_count,
            "failed_count": failed_count,
        })

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )
