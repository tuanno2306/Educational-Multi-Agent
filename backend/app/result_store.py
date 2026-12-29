"""Persist student assessment outcomes to Postgres."""

import json
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.db import get_conn


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _jsonb(value):
    return None if value is None else Jsonb(value, dumps=_dumps)


def _uuid(value: UUID | str) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _optional_uuid(value: UUID | str | None) -> UUID | None:
    return None if value is None or value == "" else _uuid(value)


def save_assessment(
    record: dict,
    *,
    run_id: UUID | str,
    classroom_id: UUID | str | None,
    created_by: UUID | str | None,
    materials: dict | None = None,
    source: str = "upload",
) -> UUID:
    with get_conn() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            INSERT INTO public.assessment_results (
              run_id, profile_id, classroom_id, created_by,
              source, grading_mode, error,
              assessment, parsed_questions, generation_plan,
              learning_profile, practice_config, materials
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                _uuid(run_id),
                _uuid(record["profile_id"]),
                _optional_uuid(classroom_id),
                _optional_uuid(created_by),
                source,
                record.get("grading_mode") or "self",
                record.get("error"),
                _jsonb(record.get("assessment")),
                _jsonb(record.get("parsed_questions")),
                _jsonb(record.get("generation_plan")),
                _jsonb(record.get("learning_profile")),
                _jsonb(record.get("practice_config")),
                _jsonb(materials),
            ),
        )
        row = cur.fetchone()
        conn.commit()
    return row["id"]
