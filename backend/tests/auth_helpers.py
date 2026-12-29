from contextlib import contextmanager
from typing import Iterator
from uuid import UUID, uuid4

from fastapi import FastAPI

from app.auth import Role, User, authenticated_user


@contextmanager
def signed_in(
    app: FastAPI,
    role: Role = "teacher",
    user_id: UUID | None = None,
    student_id: UUID | None = None,
) -> Iterator[User]:
    uid = user_id or uuid4()
    sid = student_id if role != "student" else (student_id or uuid4())
    user = User(
        id=uid,
        username=f"test_{role}",
        full_name="Tài khoản kiểm thử",
        role=role,
        student_id=sid,
        must_change_password=False,
    )
    had_previous = authenticated_user in app.dependency_overrides
    previous = app.dependency_overrides.get(authenticated_user)
    app.dependency_overrides[authenticated_user] = lambda: user
    try:
        yield user
    finally:
        if had_previous:
            app.dependency_overrides[authenticated_user] = previous
        else:
            app.dependency_overrides.pop(authenticated_user, None)
