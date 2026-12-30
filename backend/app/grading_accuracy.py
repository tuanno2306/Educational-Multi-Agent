"""Đo độ chính xác của máy khi chấm bài.

    python -m app.grading_accuracy samples      chấm bộ bài mẫu bằng model đang cấu hình (gọi Gemini)
    python -m app.grading_accuracy published    so kết quả gốc của máy với kết quả giáo viên đã công bố (chỉ đọc database)

Chạy `samples` mỗi khi đổi prompt hoặc model. Thử model khác: đặt biến môi trường ASSESSMENT_MODEL trước lệnh.
"""

import argparse
import asyncio
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any, NamedTuple

import httpx

from app.config import ROOT_DIR, configured_ai_key, get_settings
from app.submission_grading import grade_online, result_questions

CASES_FILE = Path(__file__).resolve().parent.parent / "evals" / "grading_cases.json"
REPORT_DIR = ROOT_DIR / "output" / "evals"
RANK = {"incorrect": 0, "partially_correct": 1, "correct": 2}
LABELS = {"correct": "đúng", "partially_correct": "đúng một phần", "incorrect": "sai", "unknown": "chưa rõ"}


class Verdict(NamedTuple):
    group: str
    machine: str
    truth: str


def summarize(verdicts: list[Verdict]) -> dict[str, dict[str, int]]:
    """Theo từng nhóm và "Tất cả". Câu máy để "chưa rõ" không tính là sai vì giáo viên sẽ quyết định."""
    summary: dict[str, Counter] = defaultdict(Counter)
    for verdict in verdicts:
        if verdict.machine not in RANK:
            outcome = "unknown"
        else:
            gap = RANK[verdict.machine] - RANK[verdict.truth]
            outcome = "match" if gap == 0 else "too_lenient" if gap > 0 else "too_harsh"
        for group in (verdict.group, "Tất cả"):
            summary[group][outcome] += 1
            summary[group]["total"] += 1
    keys = ("total", "match", "too_lenient", "too_harsh", "unknown")
    return {group: {key: counts[key] for key in keys} for group, counts in sorted(summary.items(), key=lambda x: x[0] == "Tất cả")}


def format_summary(summary: dict[str, dict[str, int]]) -> str:
    lines = [f"{'Nhóm':<28}{'Số câu':>8}{'Khớp':>14}{'Chấm rộng':>12}{'Chấm chặt':>12}{'Chưa rõ':>10}"]
    for group, row in summary.items():
        match = f"{row['match']} ({row['match'] / row['total']:.0%})"
        lines.append(f"{group:<28}{row['total']:>8}{match:>14}{row['too_lenient']:>12}{row['too_harsh']:>12}{row['unknown']:>10}")
    return "\n".join(lines)


# --- Bộ bài mẫu -------------------------------------------------------------------------------

def load_cases(path: Path = CASES_FILE) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


def build_submissions(cases: list[dict[str, Any]], size: int = 8) -> list[tuple[dict, dict]]:
    """Gom bài mẫu thành các bài nộp cùng khối lớp, để chấm đúng đường mà bài thật đi qua.

    Các bài làm của cùng một câu được chia ra nhiều bài nộp, vì ngoài đời một bài nộp không có câu lặp lại.
    """
    by_grade: dict[int, list[dict]] = defaultdict(list)
    for case in cases:
        by_grade[case["grade_level"]].append(case)
    submissions = []
    for grade, items in sorted(by_grade.items()):
        papers: list[list[dict]] = []
        for case in items:
            paper = next((p for p in papers if len(p) < size and all(c["question"] != case["question"] for c in p)), None)
            if paper is None:
                papers.append(paper := [])
            paper.append(case)
        for paper in papers:
            sections = [{"question_type": case["question_type"], "exercises": [{
                "exercise_id": case["id"], "question": case["question"], "answer": case["answer"],
                "solution": case["solution"], **({"options": case["options"]} if case.get("options") else {}),
            }]} for case in paper]
            submissions.append((
                {"answers": {case["id"]: case["student_answer"] for case in paper}},
                {"paper": {"sections": sections}, "grade_level": grade},
            ))
    return submissions


async def grade_cases(cases: list[dict[str, Any]], settings, client: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
    limit = asyncio.Semaphore(settings.assessment_concurrency)

    async def grade(submission: dict, assignment: dict) -> list[dict[str, Any]]:
        async with limit:
            return result_questions(await grade_online(submission, assignment, settings, client))

    graded = await asyncio.gather(*(grade(*pair) for pair in build_submissions(cases)))
    return {row["exercise_id"]: row for rows in graded for row in rows}


def sample_group(case: dict[str, Any], result: dict[str, Any]) -> str:
    if result["graded_by"] == "code":
        return "Chấm bằng code"
    kind = {"short_answer": "trả lời ngắn", "fill_blank": "điền khuyết", "written": "tự luận"}.get(case["question_type"], "trắc nghiệm")
    return f"AI, {kind}" if case["answer"] else "AI, không có đáp án mẫu"


async def run_samples() -> int:
    settings, cases = get_settings(), load_cases()
    if not configured_ai_key(settings):
        print("Chưa cấu hình API key cho nhà cung cấp AI.", file=sys.stderr)
        return 2
    async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=30)) as client:
        results = await grade_cases(cases, settings, client)
    verdicts = [Verdict(sample_group(case, results[case["id"]]), results[case["id"]]["correctness"], case["expected"])
                for case in cases]
    summary = summarize(verdicts)
    print(f"Model: {settings.assessment_model}\n\n{format_summary(summary)}")
    wrong = [case for case in cases if results[case["id"]]["correctness"] != case["expected"]]
    for case in wrong:
        machine = results[case["id"]]
        print(f"\n[{case['id']}] {case['question']}\n  Bài làm: {case['student_answer']!r}"
              f"\n  Chuẩn: {LABELS[case['expected']]} ({case['note']}). Máy: {LABELS[machine['correctness']]}."
              f"\n  Nhận xét của máy: {machine['feedback']}")
    now = datetime.now(timezone.utc)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report = REPORT_DIR / f"grading-{now:%Y%m%d-%H%M%S}.json"
    report.write_text(json.dumps({"model": settings.assessment_model, "created_at": now.isoformat(), "summary": summary,
                                  "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nĐã ghi {report}")
    return 0


# --- Bài thật giáo viên đã công bố ------------------------------------------------------------

def published_verdicts(rows: list[dict[str, Any]]) -> tuple[list[Verdict], int]:
    """(kết quả so được, số câu giáo viên đã sửa trước khi hệ thống biết giữ bản gốc của máy)."""
    verdicts, lost = [], 0
    for row in rows:
        result = row["result"] if isinstance(row["result"], dict) else {}
        for item in result_questions(result):
            machine = item.get("machine") if item.get("graded_by") == "teacher" else item
            if item.get("correctness") not in RANK:
                continue
            if not isinstance(machine, dict):
                lost += 1
                continue
            grader = "code" if machine.get("graded_by") == "code" else result.get("model") or "AI, không rõ model"
            mode = "bài giấy" if row["mode"] == "paper" else "bài gõ"
            verdicts.append(Verdict(f"{mode}, {grader}", str(machine.get("correctness")), item["correctness"]))
    return verdicts, lost


def run_published() -> int:
    from app.db import close_pool, get_conn, init_pool

    init_pool()
    try:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT mode, result FROM public.submissions WHERE status = 'published'")
            verdicts, lost = published_verdicts(cur.fetchall())
    finally:
        close_pool()
    if verdicts:
        print(format_summary(summarize(verdicts)))
        print("\nCâu giáo viên không sửa được tính là khớp, nên số này cao hơn thực tế nếu giáo viên duyệt vội.")
    else:
        print("Chưa có câu nào đã công bố để so.")
    if lost:
        print(f"Bỏ qua {lost} câu đã sửa từ trước khi hệ thống giữ kết quả gốc của máy.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Đo độ chính xác của máy khi chấm bài.")
    parser.add_argument("source", choices=("samples", "published"))
    if parser.parse_args(argv).source == "samples":
        return asyncio.run(run_samples())
    return run_published()


if __name__ == "__main__":
    raise SystemExit(main())
