import json
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterator
from uuid import UUID

from langchain_nvidia_ai_endpoints import ChatNVIDIA

from app.config import get_settings
from app.storage import storage_service

SCHOOL_LEVEL_LABELS = {
    "tieu_hoc": "Tiểu học",
    "thcs": "Trung học cơ sở (THCS)",
    "thpt": "Trung học phổ thông (THPT)",
}

BAND_DIRECTIVES = {
    "can_ho_tro": (
        "NHÓM PHÂN HÓA: CẦN HỖ TRỢ NỀN TẢNG (1–3 điểm/năng lực).\n"
        "- Hãy nhập vai chân thực một học sinh đang hổng kiến thức gốc và rất dễ bối rối.\n"
        "- KHÔNG giải đúng hoàn hảo rồi mới cố tình sửa sai giả tạo; hãy để mạch làm bài thể hiện tự nhiên đúng những điểm yếu trong `typical_errors` và `simulator_behavior`.\n"
        "- Có thể dừng giữa chừng, bỏ sót điều kiện, nhầm dấu/quy tắc hoặc hiểu nhầm từ khóa đề bài đúng như năng lực thực tế."
    ),
    "dat_chuan": (
        "NHÓM PHÂN HÓA: ĐẠT CHUẨN CƠ BẢN (4–6 điểm/năng lực).\n"
        "- Giải ổn các bước chuẩn cơ bản theo sách giáo khoa, nhưng có thể lúng túng, dài dòng hoặc mắc 1–2 lỗi bất cẩn (quên điều kiện, nhầm bước trung gian, diễn giải còn sơ sài) ở đúng những thành tố năng lực có điểm thấp hơn.\n"
        "- Nếu học sinh có điểm lệch giữa các thành tố (ví dụ Công cụ cao nhưng Mô hình hóa thấp), hãy thể hiện rõ sự chênh lệch đó trong bài làm."
    ),
    "kha": (
        "NHÓM PHÂN HÓA: VẬN DỤNG - KHÁ (7–8 điểm/năng lực).\n"
        "- Phân tích đề bài mạch lạc, xử lý tốt bài nhiều bước, biết xét điều kiện cơ bản và tự kiểm tra lại kết quả.\n"
        "- Cách giải chắc chắn, rõ ràng; có thể chưa chọn cách giải ngắn gọn tối ưu nhất ở câu vận dụng cao nhưng lập luận hợp lý và ít sai sót."
    ),
    "gioi": (
        "NHÓM PHÂN HÓA: VẬN DỤNG CAO - GIỎI (9–10 điểm/năng lực).\n"
        "- Nhanh chóng nhận ra bản chất toán học, lập luận chặt chẽ, kiểm tra đầy đủ mọi điều kiện/trường hợp biên.\n"
        "- Trình bày cô đọng, chuẩn mực ký hiệu và ưu tiên hướng giải tối ưu."
    ),
}


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    return obj


def build_simulator_prompts(
    profile: dict[str, Any],
    question: dict[str, Any],
    document: dict[str, Any] | None = None,
) -> tuple[str, str]:
    grade = profile.get("grade_level") or question.get("grade_level") or 8
    school_label = SCHOOL_LEVEL_LABELS.get(profile.get("school_level", ""), "Phổ thông")
    band = profile.get("differentiation_band") or "dat_chuan"
    band_directive = BAND_DIRECTIVES.get(band, BAND_DIRECTIVES["dat_chuan"])

    abilities = profile.get("abilities") or []
    ability_lines: list[str] = []
    for ab in abilities:
        errors = ab.get("typical_errors") or []
        err_str = "; ".join(errors) if errors else "Hầu như không mắc lỗi điển hình"
        ability_lines.append(
            f"- {ab.get('dimension_name')} ({ab.get('score')}/10 — Mức {ab.get('rounded_level')} - {ab.get('level_label')}):\n"
            f"  + Mô tả: {ab.get('level_description')}\n"
            f"  + Hành vi khi làm bài: {ab.get('simulator_behavior')}\n"
            f"  + Lỗi thường gặp: {err_str}"
        )
    abilities_block = "\n".join(ability_lines) if ability_lines else "(Chưa có điểm chi tiết 5 thành tố)"

    input_mode = profile.get("input_mode") or "structured"
    plain_text = (profile.get("plain_text_profile") or "").strip()
    plain_text_block = ""
    if plain_text and input_mode in ("plain_text", "hybrid"):
        plain_text_block = f"\nNHẬN XÉT TỰ DO CỦA GIÁO VIÊN VỀ HỌC SINH:\n{plain_text}\n"

    avg10 = profile.get("avg_last_10_exam_score")
    exams_cnt = profile.get("exams_counted") or 0
    avg_text = f"{avg10}/10 (tính trên {exams_cnt} bài gần nhất)" if avg10 is not None else "Chưa có dữ liệu"

    doc_block = ""
    if document and (document.get("extracted_text") or document.get("title")):
        excerpt = (document.get("extracted_text") or "").strip()
        if len(excerpt) > 3500:
            excerpt = excerpt[:3500] + "\n... [đã rút gọn đề cương]"
        doc_block = (
            f"\nPHẠM VI ĐỀ CƯƠNG / GIÁO TRÌNH ĐANG HỌC:\n"
            f"- Tài liệu: {document.get('title')} (Lớp {document.get('grade_level')}, Chủ đề: {document.get('topic_name') or 'Chung'})\n"
            f"- Nội dung trọng tâm:\n{excerpt}\n"
            f"-> Học sinh CHỈ được sử dụng kiến thức phù hợp lớp {grade} và nằm trong phạm vi đề cương này, không dùng định lý vượt cấp.\n"
        )

    system_prompt = f"""Bạn là **Simulator Agent** trong hệ thống hỗ trợ giáo viên thiết kế hoạt động giảng dạy phân hóa môn Toán phổ thông Việt Nam (GDPT 2018).
Nhiệm vụ của bạn là **nhập vai chính xác học sinh dưới đây** và làm bài tập được giao.

THÔNG TIN HỌC SINH MÔ PHỎNG:
- Họ tên / Mã HS: {profile.get('full_name')} ({profile.get('student_code') or 'N/A'})
- Cấp học & Lớp: Lớp {grade} — {school_label}
- Tổng điểm năng lực hiện tại: {profile.get('current_total_score')}/50
- Thành tích trung bình 10 bài kiểm tra gần nhất: {avg_text}
- Chế độ hồ sơ: {input_mode}
{plain_text_block}
HỒ SƠ 5 THÀNH TỐ NĂNG LỰC TOÁN HỌC GDPT 2018 (THANG 10):
{abilities_block}

{band_directive}
{doc_block}
QUY TẮC BẮT BUỘC CHO BÀI LÀM ĐẦU RA:
1. Nếu dùng suy luận nội tâm (thinking), hãy suy nghĩ **ngắn gọn (khoảng 150–250 từ) bằng Tiếng Việt** để lập kế hoạch học sinh ở đúng hồ sơ này sẽ hiểu đề ra sao và vấp lỗi nào, nhằm dành đủ độ dài viết trọn vẹn phần bài làm cuối cùng.
2. Phần bài làm cuối cùng (output) PHẢI viết hoàn toàn bằng **Tiếng Việt**, trình bày như bài làm thực tế của học sinh lớp {grade} nộp cho giáo viên.
3. Sử dụng LaTeX chuẩn cho công thức toán học (`$...$` cho công thức trong dòng, `$$...$$` cho công thức riêng dòng).
4. TUYỆT ĐỐI KHÔNG viết lời bình meta kiểu "Là AI tôi đang nhập vai...", "Theo hồ sơ năng lực...", hoặc tự giải thích lỗi sai của bản thân ở cuối bài."""

    user_prompt = (
        f"ĐỀ BÀI (Toán lớp {question.get('grade_level') or grade}"
        f"{' — Chủ đề: ' + question['topic_name'] if question.get('topic_name') else ''}):\n\n"
        f"{question.get('content', '').strip()}\n\n"
        "Hãy làm bài tập trên vào vở theo đúng khả năng thực tế của em."
    )
    return system_prompt, user_prompt


def _extract_reasoning_and_text(chunk: Any) -> tuple[str, str]:
    reasoning = ""
    if getattr(chunk, "additional_kwargs", None):
        rc = chunk.additional_kwargs.get("reasoning_content")
        if isinstance(rc, str):
            reasoning = rc

    raw_content = getattr(chunk, "content", "")
    text = ""
    if isinstance(raw_content, str):
        text = raw_content
    elif isinstance(raw_content, list):
        parts: list[str] = []
        for item in raw_content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        text = "".join(parts)

    return reasoning, text


class SimulatorAgent:
    """Simulator Agent dùng ChatNVIDIA (nvidia/nemotron-3.5-super-vl-120b-a12b)."""

    def __init__(self) -> None:
        self.settings = get_settings()

    def _build_client(
        self,
        enable_thinking: bool,
        temperature: float | None,
        max_completion_tokens: int,
        seed: int,
    ):
        if not self.settings.nvidia_api_key or self.settings.nvidia_api_key.startswith("your-"):
            raise RuntimeError("NVIDIA_API_KEY chưa được cấu hình hợp lệ trong .env")

        temp = self.settings.simulator_temperature if temperature is None else temperature
        client = ChatNVIDIA(
            base_url=self.settings.nvidia_base_url,
            model=self.settings.simulator_model,
            api_key=self.settings.nvidia_api_key,
            temperature=temp,
            top_p=0.95,
            max_completion_tokens=max_completion_tokens,
            seed=seed,
        )
        return client.bind(
            chat_template_kwargs={"enable_thinking": enable_thinking},
        )

    def stream_student_simulation(
        self,
        profile: dict[str, Any],
        question: dict[str, Any],
        document: dict[str, Any] | None = None,
        enable_thinking: bool = True,
        temperature: float | None = None,
        max_completion_tokens: int = 3072,
        seed: int = 42,
    ) -> Iterator[dict[str, Any]]:
        system_prompt, user_prompt = build_simulator_prompts(profile, question, document)

        user_content: Any = user_prompt
        image_key = (question.get("metadata") or {}).get("image_object_key")
        if image_key:
            data_url = storage_service.get_image_data_url(image_key)
            user_content = [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]

        client = self._build_client(
            enable_thinking=enable_thinking,
            temperature=temperature,
            max_completion_tokens=max_completion_tokens,
            seed=seed,
        )

        started = time.perf_counter()
        thought_parts: list[str] = []
        answer_parts: list[str] = []
        usage_meta: dict[str, Any] = {}

        for chunk in client.stream(messages):
            reasoning_delta, answer_delta = _extract_reasoning_and_text(chunk)
            if reasoning_delta:
                thought_parts.append(reasoning_delta)
                yield {"type": "thinking_delta", "delta": reasoning_delta}
            if answer_delta:
                answer_parts.append(answer_delta)
                yield {"type": "answer_delta", "delta": answer_delta}

            if getattr(chunk, "usage_metadata", None):
                usage_meta = dict(chunk.usage_metadata)

        latency_ms = int((time.perf_counter() - started) * 1000)
        yield {
            "type": "completed",
            "simulated_thought_process": "".join(thought_parts).strip() or None,
            "simulated_answer": "".join(answer_parts).strip(),
            "token_usage": _json_safe(usage_meta),
            "latency_ms": latency_ms,
            "profile_snapshot": _json_safe(profile),
        }


def serialize_sse(event_data: dict[str, Any]) -> str:
    return f"data: {json.dumps(_json_safe(event_data), ensure_ascii=False)}\n\n"


simulator_agent = SimulatorAgent()
