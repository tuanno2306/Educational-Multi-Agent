from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
import math
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

VALID_SOURCES = frozenset({"initial", "teacher", "proposal"})
TWO_PLACES = Decimal("0.01")
MIN_SCORE = Decimal("1")
MAX_SCORE = Decimal("10")


def _round_score(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _parse_score(code: str, raw: Any) -> Decimal:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, Decimal)):
        raise ValueError(f"Điểm của năng lực {code} phải là số từ 1 đến 10.")
    if isinstance(raw, float):
        if not math.isfinite(raw):
            raise ValueError(f"Điểm của năng lực {code} phải là số hữu hạn từ 1 đến 10.")
        value = Decimal(str(raw))
    elif isinstance(raw, Decimal):
        if not raw.is_finite():
            raise ValueError(f"Điểm của năng lực {code} phải là số hữu hạn từ 1 đến 10.")
        value = raw
    else:
        value = Decimal(raw)

    if value < MIN_SCORE or value > MAX_SCORE:
        raise ValueError(f"Điểm của năng lực {code} phải nằm trong khoảng từ 1 đến 10.")
    return _round_score(value)


def _validate_scores(scores: Any, valid_codes: set[str]) -> dict[str, Decimal]:
    if not isinstance(scores, Mapping):
        raise ValueError("Danh sách điểm năng lực không hợp lệ.")
    normalized: dict[str, Decimal] = {}
    for code, raw in scores.items():
        if not isinstance(code, str) or code not in valid_codes:
            raise ValueError(f"Mã năng lực không hợp lệ: {code}.")
        normalized[code] = _parse_score(code, raw)
    return normalized


def _read_scores(cur: Any, profile_id: UUID | str) -> dict[str, Decimal]:
    cur.execute(
        """
        SELECT ad.code, sas.score
        FROM public.student_ability_scores sas
        JOIN public.ability_dimensions ad ON ad.id = sas.dimension_id
        WHERE sas.student_profile_id = %s
        ORDER BY ad.display_order, ad.id
        """,
        (profile_id,),
    )
    return {row["code"]: _round_score(Decimal(row["score"])) for row in cur.fetchall()}


def apply_scores(
    cur: Any,
    profile_id: UUID | str,
    *,
    scores: Mapping[str, Any] | None,
    plain_text_profile: str | None = None,
    input_mode: str | None = None,
    source: str,
    changed_by: UUID | None,
    proposal_id: UUID | None = None,
) -> bool:
    if source not in VALID_SOURCES:
        raise ValueError("Nguồn cập nhật điểm năng lực không hợp lệ.")

    cur.execute(
        "SELECT id, ability_tree_id FROM public.student_profiles WHERE id = %s FOR UPDATE",
        (profile_id,),
    )
    profile = cur.fetchone()
    if profile is None:
        raise ValueError("Không tìm thấy hồ sơ học sinh.")

    if scores is None:
        cur.execute(
            """
            SELECT public.teacher_update_student_profile(
              %s, NULL, %s, %s, NULL, %s
            )
            """,
            (profile_id, plain_text_profile, input_mode, changed_by),
        )
        return False

    cur.execute(
        "SELECT code FROM public.ability_dimensions WHERE ability_tree_id = %s",
        (profile["ability_tree_id"],),
    )
    valid_codes = {row["code"] for row in cur.fetchall()}
    normalized = _validate_scores(scores, valid_codes)

    old_scores = _read_scores(cur, profile_id)
    cur.execute(
        """
        SELECT public.teacher_update_student_profile(
          %s, %s::jsonb, %s, %s, NULL, %s
        )
        """,
        (
            profile_id,
            Jsonb({code: float(val) for code, val in normalized.items()}),
            plain_text_profile,
            input_mode,
            changed_by,
        ),
    )
    new_scores = _read_scores(cur, profile_id)
    if new_scores == old_scores:
        return False

    cur.execute(
        "SELECT current_total_score FROM public.student_profiles WHERE id = %s",
        (profile_id,),
    )
    total_score = cur.fetchone()["current_total_score"]
    cur.execute(
        """
        INSERT INTO public.ability_score_history
          (profile_id, scores, total_score, source, changed_by, proposal_id, created_at)
        VALUES (%s, %s::jsonb, %s, %s, %s, %s, clock_timestamp())
        """,
        (
            profile_id,
            Jsonb({code: float(val) for code, val in new_scores.items()}),
            total_score,
            source,
            changed_by,
            proposal_id,
        ),
    )
    return True
