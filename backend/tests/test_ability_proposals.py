from datetime import datetime, timedelta, timezone
from decimal import Decimal
import threading
import time
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app import ability_jobs, ability_scores, auth
from app.agents.ability_advisor import AbilityChange, AbilityProposal
from app.main import create_app
from app.routers import assignments as assignments_router
from app.routers import classrooms as classrooms_router
from app.routers import history as history_router
from tests.auth_helpers import signed_in
from tests.submission_fixtures import SubmissionTestCase, graded


class AbilityProposalsTests(SubmissionTestCase):
    patched_modules = (auth, history_router, classrooms_router, assignments_router, ability_jobs)

    def setUp(self) -> None:
        super().setUp()
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            self.tree_id = cur.fetchone()["id"]
            cur.execute(
                "SELECT code, name_vi FROM public.ability_dimensions WHERE ability_tree_id = %s ORDER BY display_order",
                (self.tree_id,),
            )
            self.dims = cur.fetchall()
            self.dim_codes = [d["code"] for d in self.dims]
            self.dim_names = {d["code"]: d["name_vi"] for d in self.dims}

            cur.execute(
                """
                INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                VALUES ('admin.h31', 'x', 'Quản trị H31', 'admin', false)
                RETURNING id
                """
            )
            self.admin = cur.fetchone()["id"]
            cur.execute(
                "UPDATE public.users SET full_name = 'Giáo viên Một' WHERE id = %s",
                (self.teacher,),
            )

            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, 'HS Chính', 5) RETURNING id",
                (self.classroom,),
            )
            self.student1 = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.users (username, password_hash, full_name, role, student_id, must_change_password)
                VALUES ('hs.h31', 'x', 'HS Chính', 'student', %s, false)
                RETURNING id
                """,
                (self.student1,),
            )
            self.student1_user = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.student_profiles (student_id, ability_tree_id) VALUES (%s, %s) RETURNING id",
                (self.student1, self.tree_id),
            )
            self.profile1 = cur.fetchone()["id"]
            ability_scores.apply_scores(
                cur,
                self.profile1,
                scores={code: 5.0 for code in self.dim_codes},
                source="initial",
                changed_by=self.teacher,
            )

            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, 'HS Phụ', 5) RETURNING id",
                (self.classroom,),
            )
            self.student2 = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.student_profiles (student_id, ability_tree_id) VALUES (%s, %s) RETURNING id",
                (self.student2, self.tree_id),
            )
            self.profile2 = cur.fetchone()["id"]
            ability_scores.apply_scores(
                cur,
                self.profile2,
                scores={code: 6.0 for code in self.dim_codes},
                source="initial",
                changed_by=self.teacher,
            )
            conn.commit()

        self.app = create_app()
        self.client = TestClient(self.app)

    def _create_submission(
        self,
        *,
        student_id: UUID | None = None,
        kind: str = "practice",
        title: str = "Đề luyện tập",
        parsed_questions: list[dict] | None = None,
    ) -> tuple[UUID, UUID]:
        sid = student_id or self.student1
        with self.connect() as conn, conn.cursor() as cur:
            if kind == "exam":
                cur.execute(
                    """
                    INSERT INTO public.assignments
                      (classroom_id, created_by, kind, title, exam_key, parsed_questions)
                    VALUES (%s, %s, 'exam', %s, 'assignments/e.pdf', %s::jsonb)
                    RETURNING id
                    """,
                    (self.classroom, self.teacher, title, Jsonb(parsed_questions or [])),
                )
            else:
                asg_id = self.add_assignment()
                cur.execute("UPDATE public.assignments SET title = %s WHERE id = %s", (title, asg_id))
                cur.execute("SELECT %s::uuid AS id", (asg_id,))
            assignment_id = cur.fetchone()["id"]
            now = datetime.now(timezone.utc)
            cur.execute(
                """
                INSERT INTO public.submissions
                  (assignment_id, student_id, status, mode, submitted_at, published_at, result, score)
                VALUES (%s, %s, 'published', %s, %s, %s, %s::jsonb, 7.50)
                RETURNING id
                """,
                (
                    assignment_id,
                    sid,
                    "paper" if kind == "exam" else "online",
                    now,
                    now,
                    Jsonb(graded()),
                ),
            )
            submission_id = cur.fetchone()["id"]
            conn.commit()
        return assignment_id, submission_id

    def _create_proposal(
        self,
        *,
        profile_id: UUID | None = None,
        submission_id: UUID,
        changes: list[dict] | None = None,
        summary: str = "Đề xuất tăng điểm.",
        status: str = "pending",
        decided_by: UUID | None = None,
        decided_at: datetime | None = None,
        created_at: datetime | None = None,
    ) -> UUID:
        pid = profile_id or self.profile1
        if changes is None:
            changes = [
                {
                    "dimension_code": self.dim_codes[0],
                    "current_score": 5.0,
                    "proposed_score": 5.5,
                    "reason": "Làm đúng Câu 1.",
                    "evidence_question_ids": ["multiple_choice:1", "da_bi_xoa"],
                },
                {
                    "dimension_code": self.dim_codes[1],
                    "current_score": 5.0,
                    "proposed_score": 4.5,
                    "reason": "Cần luyện thêm Câu 2.",
                    "evidence_question_ids": ["short_answer:1"],
                },
            ]
        ts = created_at or datetime.now(timezone.utc)
        d_at = decided_at if status != "pending" else None
        if status != "pending" and d_at is None:
            d_at = ts
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.ability_proposals
                  (profile_id, submission_id, status, changes, summary, decided_by, decided_at, created_at)
                VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s, %s)
                RETURNING id
                """,
                (pid, submission_id, status, Jsonb(changes), summary, decided_by, d_at, ts),
            )
            prop_id = cur.fetchone()["id"]
            conn.commit()
        return prop_id

    def test_list_proposals_fields_evidence_labels_filters_stale_and_limit_50(self):
        base = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
        _, sub_practice = self._create_submission(kind="practice", title="Bài luyện số 1")
        _, sub_exam = self._create_submission(
            kind="exam",
            title="Kiểm tra giữa kỳ",
            parsed_questions=[
                {
                    "id": "q1",
                    "label": "Bài 1a",
                    "question_type": "written",
                    "text": "Tính diện tích",
                    "options": [],
                    "diagram_description": "",
                    "reference_answer": None,
                }
            ],
        )
        _, sub_dismissed = self._create_submission(kind="practice", title="Bài đã bỏ qua")

        prop_practice = self._create_proposal(
            submission_id=sub_practice,
            summary="Tóm tắt luyện tập",
            created_at=base,
        )
        prop_exam = self._create_proposal(
            submission_id=sub_exam,
            changes=[
                {
                    "dimension_code": self.dim_codes[0],
                    "current_score": 4.0,  # live đang là 5.0 -> is_stale = True
                    "proposed_score": 4.5,
                    "reason": "Tiến bộ ở Bài 1a.",
                    "evidence_question_ids": ["q1", "cau_khong_con"],
                }
            ],
            summary="Tóm tắt kiểm tra",
            created_at=base + timedelta(minutes=1),
        )
        prop_dismissed = self._create_proposal(
            submission_id=sub_dismissed,
            status="dismissed",
            decided_by=self.teacher,
            created_at=base + timedelta(minutes=2),
        )

        with signed_in(self.app, role="teacher", user_id=self.teacher):
            # Sai status -> 422
            self.assertEqual(
                self.client.get(f"/api/profiles/{self.profile1}/ability-proposals?status=invalid").status_code,
                422,
            )

            # Mặc định status=pending, mới nhất trước
            r_pending = self.client.get(f"/api/profiles/{self.profile1}/ability-proposals")
            self.assertEqual(r_pending.status_code, 200, r_pending.text)
            items = r_pending.json()["items"]
            self.assertEqual([i["id"] for i in items], [str(prop_exam), str(prop_practice)])

            expected_keys = {
                "id", "status", "created_at", "decided_at", "decided_by_name",
                "summary", "submission_id", "assignment_title", "is_stale", "changes",
            }
            for item in items:
                self.assertEqual(set(item.keys()), expected_keys)

            # Kiểm tra bài exam: label "Bài 1a", câu mất dùng id, is_stale=True
            exam_item, prac_item = items
            self.assertEqual(exam_item["assignment_title"], "Kiểm tra giữa kỳ")
            self.assertTrue(exam_item["is_stale"])
            c0 = exam_item["changes"][0]
            self.assertEqual(c0["dimension_name"], self.dim_names[self.dim_codes[0]])
            self.assertEqual(c0["current_score"], 4.0)
            self.assertEqual(c0["proposed_score"], 4.5)
            self.assertEqual(c0["live_score"], 5.0)
            self.assertEqual(
                c0["evidence"],
                [
                    {"exercise_id": "q1", "label": "Bài 1a"},
                    {"exercise_id": "cau_khong_con", "label": "cau_khong_con"},
                ],
            )

            # Kiểm tra bài practice: label "Câu 1", câu mất dùng id, is_stale=False
            self.assertEqual(prac_item["assignment_title"], "Bài luyện số 1")
            self.assertFalse(prac_item["is_stale"])
            self.assertEqual(
                prac_item["changes"][0]["evidence"],
                [
                    {"exercise_id": "multiple_choice:1", "label": "Câu 1"},
                    {"exercise_id": "da_bi_xoa", "label": "da_bi_xoa"},
                ],
            )
            self.assertEqual(
                prac_item["changes"][1]["evidence"],
                [{"exercise_id": "short_answer:1", "label": "Câu 2"}],
            )

            # Lọc dismissed và all
            r_dis = self.client.get(f"/api/profiles/{self.profile1}/ability-proposals?status=dismissed")
            self.assertEqual([i["id"] for i in r_dis.json()["items"]], [str(prop_dismissed)])
            self.assertEqual(r_dis.json()["items"][0]["decided_by_name"], "Giáo viên Một")

            r_all = self.client.get(f"/api/profiles/{self.profile1}/ability-proposals?status=all")
            self.assertEqual(
                [i["id"] for i in r_all.json()["items"]],
                [str(prop_dismissed), str(prop_exam), str(prop_practice)],
            )

        # Giới hạn tối đa 50 dòng mới nhất
        created_ids = []
        for idx in range(55):
            _, sub_i = self._create_submission(student_id=self.student2, title=f"Bài {idx}")
            pid = self._create_proposal(
                profile_id=self.profile2,
                submission_id=sub_i,
                created_at=base + timedelta(minutes=idx),
            )
            created_ids.append(str(pid))

        with signed_in(self.app, role="teacher", user_id=self.teacher):
            r_lim = self.client.get(f"/api/profiles/{self.profile2}/ability-proposals?status=pending")
            self.assertEqual(r_lim.status_code, 200)
            lim_ids = [i["id"] for i in r_lim.json()["items"]]
            self.assertEqual(len(lim_ids), 50)
            self.assertEqual(lim_ids, list(reversed(created_ids))[:50])

    def test_accept_default_custom_unchanged_stale_validation_and_dismiss(self):
        # 1. Accept mặc định (không body) -> áp dụng proposed_score, ghi history source='proposal', lưu accepted_score
        _, sub1 = self._create_submission(title="Bài chấp nhận mặc định")
        prop1 = self._create_proposal(submission_id=sub1)

        with signed_in(self.app, role="teacher", user_id=self.teacher):
            resp1 = self.client.post(f"/api/ability-proposals/{prop1}/accept")
            self.assertEqual(resp1.status_code, 200, resp1.text)
            body1 = resp1.json()
            self.assertEqual(body1["status"], "accepted")
            self.assertIsNotNone(body1["decided_at"])
            self.assertEqual(body1["decided_by_name"], "Giáo viên Một")
            self.assertEqual(body1["changes"][0]["accepted_score"], 5.5)
            self.assertEqual(body1["changes"][1]["accepted_score"], 4.5)
            self.assertEqual(body1["changes"][0]["live_score"], 5.5)

            # Đã quyết định -> 409 khi accept/dismiss lại
            self.assertEqual(self.client.post(f"/api/ability-proposals/{prop1}/accept").status_code, 409)
            self.assertEqual(self.client.post(f"/api/ability-proposals/{prop1}/dismiss").status_code, 409)

            # Lịch sử có dòng source='proposal' kèm submission_title
            hist = self.client.get(f"/api/profiles/{self.profile1}/ability-history").json()["items"]
            self.assertEqual(len(hist), 2)
            self.assertEqual(hist[1]["source"], "proposal")
            self.assertEqual(hist[1]["submission_title"], "Bài chấp nhận mặc định")
            self.assertEqual(hist[1]["scores"][self.dim_codes[0]], 5.5)
            self.assertEqual(hist[1]["scores"][self.dim_codes[1]], 4.5)

            # 2. Đề xuất cũ (stale): current_score=5.0 nhưng live_score đang là 5.5
            _, sub2 = self._create_submission(title="Bài stale")
            prop2 = self._create_proposal(submission_id=sub2)

            # Không gửi scores -> 409 đúng thông báo
            stale_resp = self.client.post(f"/api/ability-proposals/{prop2}/accept")
            self.assertEqual(stale_resp.status_code, 409)
            self.assertEqual(
                stale_resp.json()["detail"],
                "Điểm năng lực đã thay đổi sau khi có đề xuất này. Hãy xem lại.",
            )

            # Validation khi gửi scores sai -> 400
            for bad_scores in (
                {},
                {self.dim_codes[2]: 6.0},  # không nằm trong đề xuất
                {"ma_la": 6.0},
                {self.dim_codes[0]: 0.5},
                {self.dim_codes[0]: 10.5},
                {self.dim_codes[0]: True},
                {self.dim_codes[0]: "7"},
            ):
                bad_r = self.client.post(
                    f"/api/ability-proposals/{prop2}/accept",
                    json={"scores": bad_scores},
                )
                self.assertEqual(bad_r.status_code, 400, f"{bad_scores}: {bad_r.text}")

            # Gửi scores rõ ràng vượt qua stale -> 200, lưu accepted_score, ghi lịch sử
            custom_resp = self.client.post(
                f"/api/ability-proposals/{prop2}/accept",
                json={"scores": {self.dim_codes[0]: 6.25}},
            )
            self.assertEqual(custom_resp.status_code, 200, custom_resp.text)
            self.assertEqual(custom_resp.json()["status"], "accepted")
            self.assertEqual(custom_resp.json()["changes"][0]["accepted_score"], 6.25)
            self.assertNotIn("accepted_score", custom_resp.json()["changes"][1])

            hist_after_custom = self.client.get(f"/api/profiles/{self.profile1}/ability-history").json()["items"]
            self.assertEqual(len(hist_after_custom), 3)
            self.assertEqual(hist_after_custom[2]["scores"][self.dim_codes[0]], 6.25)

            # 3. Accept với điểm bằng đúng điểm hiện tại -> vẫn accepted, KHÔNG sinh dòng lịch sử mới
            _, sub3 = self._create_submission(title="Bài giữ nguyên điểm")
            prop3 = self._create_proposal(
                submission_id=sub3,
                changes=[
                    {
                        "dimension_code": self.dim_codes[0],
                        "current_score": 6.25,
                        "proposed_score": 6.75,
                        "reason": "Gợi ý tăng.",
                        "evidence_question_ids": ["multiple_choice:1"],
                    }
                ],
            )
            same_resp = self.client.post(
                f"/api/ability-proposals/{prop3}/accept",
                json={"scores": {self.dim_codes[0]: 6.25}},
            )
            self.assertEqual(same_resp.status_code, 200, same_resp.text)
            self.assertEqual(same_resp.json()["status"], "accepted")
            self.assertEqual(same_resp.json()["changes"][0]["accepted_score"], 6.25)
            hist_same = self.client.get(f"/api/profiles/{self.profile1}/ability-history").json()["items"]
            self.assertEqual(len(hist_same), 3)  # không tăng

            # 4. Dismiss -> đổi trạng thái, không đổi điểm và không sinh lịch sử
            _, sub4 = self._create_submission(title="Bài bỏ qua")
            prop4 = self._create_proposal(submission_id=sub4)
            dis_resp = self.client.post(f"/api/ability-proposals/{prop4}/dismiss")
            self.assertEqual(dis_resp.status_code, 200, dis_resp.text)
            self.assertEqual(dis_resp.json()["status"], "dismissed")
            self.assertEqual(dis_resp.json()["decided_by_name"], "Giáo viên Một")
            self.assertEqual(self.client.post(f"/api/ability-proposals/{prop4}/accept").status_code, 409)
            hist_after_dis = self.client.get(f"/api/profiles/{self.profile1}/ability-history").json()["items"]
            self.assertEqual(len(hist_after_dis), 3)

    def test_pending_proposals_counts_in_classroom_students_and_assignment_detail(self):
        asg_id, sub1 = self._create_submission(student_id=self.student1, title="Đề chung")
        with self.connect() as conn, conn.cursor() as cur:
            now = datetime.now(timezone.utc)
            cur.execute(
                """
                INSERT INTO public.submissions
                  (assignment_id, student_id, status, mode, submitted_at, published_at, result, score)
                VALUES (%s, %s, 'published', 'online', %s, %s, %s::jsonb, 8.00)
                RETURNING id
                """,
                (asg_id, self.student2, now, now, Jsonb(graded())),
            )
            sub2 = cur.fetchone()["id"]
            conn.commit()

        _, sub1_extra = self._create_submission(student_id=self.student1, title="Đề thêm")
        _, sub1_done = self._create_submission(student_id=self.student1, title="Đề đã xử lý")

        self._create_proposal(profile_id=self.profile1, submission_id=sub1, status="pending")
        self._create_proposal(profile_id=self.profile1, submission_id=sub1_extra, status="pending")
        self._create_proposal(profile_id=self.profile1, submission_id=sub1_done, status="accepted", decided_by=self.teacher)
        self._create_proposal(profile_id=self.profile2, submission_id=sub2, status="dismissed", decided_by=self.teacher)

        with signed_in(self.app, role="teacher", user_id=self.teacher):
            # Danh sách học sinh của lớp: student1 có 2 pending, student2 có 0
            r_students = self.client.get(f"/api/classrooms/{self.classroom}/students")
            self.assertEqual(r_students.status_code, 200, r_students.text)
            by_student = {row["student_id"]: row["pending_proposals"] for row in r_students.json()["items"]}
            self.assertEqual(by_student[str(self.student1)], 2)
            self.assertEqual(by_student[str(self.student2)], 0)

            # Chi tiết bài giao: sub1 có 1 pending, sub2 (dismissed) có 0
            r_asg = self.client.get(f"/api/assignments/{asg_id}")
            self.assertEqual(r_asg.status_code, 200, r_asg.text)
            by_sub = {row["id"]: row["pending_proposals"] for row in r_asg.json()["submissions"]}
            self.assertEqual(by_sub[str(sub1)], 1)
            self.assertEqual(by_sub[str(sub2)], 0)

    def test_concurrent_accept_and_save_proposal_never_deadlock_and_serialize_decisions(self):
        # 1. Hai giáo viên bấm accept đồng thời -> một 200, một 409, đúng 1 dòng lịch sử mới
        _, sub1 = self._create_submission(title="Bài tranh chấp 1")
        prop1 = self._create_proposal(submission_id=sub1)

        barrier = threading.Barrier(2)
        statuses: list[int] = []
        errors_seen: list[BaseException] = []

        def click_accept():
            try:
                client = TestClient(self.app)
                barrier.wait(timeout=5)
                resp = client.post(f"/api/ability-proposals/{prop1}/accept")
                statuses.append(resp.status_code)
            except BaseException as exc:
                errors_seen.append(exc)

        with signed_in(self.app, role="teacher", user_id=self.teacher):
            t1 = threading.Thread(target=click_accept)
            t2 = threading.Thread(target=click_accept)
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)

        self.assertEqual(errors_seen, [])
        self.assertEqual(sorted(statuses), [200, 409])
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) AS cnt FROM public.ability_score_history WHERE proposal_id = %s",
                (prop1,),
            )
            self.assertEqual(cur.fetchone()["cnt"], 1)

        # 2. Hai kết nối thật: accept (khóa hồ sơ -> đề xuất) chạy song song với _save_proposal (khóa bài -> hồ sơ -> đề xuất)
        # Chứng minh thứ tự khóa thống nhất không bao giờ gây DeadlockDetected
        for round_idx in range(3):
            _, sub_r = self._create_submission(student_id=self.student2, title=f"Bài kiểm tra khóa {round_idx}")
            prop_r = self._create_proposal(
                profile_id=self.profile2,
                submission_id=sub_r,
                changes=[
                    {
                        "dimension_code": self.dim_codes[0],
                        "current_score": 6.0,
                        "proposed_score": 6.5,
                        "reason": "Đề xuất cũ.",
                        "evidence_question_ids": ["multiple_choice:1"],
                    }
                ],
            )
            # Đặt lại điểm student2 về 6.0 cho từng vòng
            with self.connect() as conn, conn.cursor() as cur:
                ability_scores.apply_scores(
                    cur,
                    self.profile2,
                    scores={code: 6.0 for code in self.dim_codes},
                    source="teacher",
                    changed_by=self.teacher,
                )
                conn.commit()

            sub_result = self.row(sub_r)["result"]
            scores_map = {code: Decimal("6.00") for code in self.dim_codes}
            new_proposal = AbilityProposal(
                changes=[
                    AbilityChange(
                        dimension_code=self.dim_codes[0],
                        current_score=6.0,
                        proposed_score=6.5,
                        reason="Đề xuất mới từ worker.",
                        evidence_question_ids=["multiple_choice:1"],
                    )
                ],
                summary="Cập nhật từ worker.",
            )

            sync = threading.Barrier(2)
            race_errors: list[BaseException] = []
            outcomes: dict[str, object] = {}

            def run_save():
                try:
                    with self.connect() as conn:
                        sync.wait(timeout=5)
                        outcomes["save"] = ability_jobs._save_proposal(
                            conn, sub_r, self.profile2, sub_result, scores_map, new_proposal
                        )
                        time.sleep(0.02)
                        conn.commit()
                except BaseException as exc:
                    race_errors.append(exc)

            def run_accept():
                try:
                    client = TestClient(self.app)
                    sync.wait(timeout=5)
                    outcomes["accept"] = client.post(f"/api/ability-proposals/{prop_r}/accept").status_code
                except BaseException as exc:
                    race_errors.append(exc)

            with signed_in(self.app, role="teacher", user_id=self.teacher):
                ta = threading.Thread(target=run_save)
                tb = threading.Thread(target=run_accept)
                ta.start()
                tb.start()
                ta.join(timeout=10)
                tb.join(timeout=10)

            self.assertEqual(race_errors, [], f"Vòng {round_idx} bị lỗi/deadlock: {race_errors}")
            self.assertEqual(outcomes["accept"], 200)
            self.assertIn(outcomes["save"], ("saved", "scores_changed", "already_decided"))

    def test_access_control_404_matches_missing_and_student_403(self):
        _, sub1 = self._create_submission(title="Bài phân quyền")
        prop1 = self._create_proposal(submission_id=sub1)
        missing_prop = uuid4()
        missing_profile = uuid4()

        # Chưa đăng nhập -> 401
        self.assertEqual(self.client.get(f"/api/profiles/{self.profile1}/ability-proposals").status_code, 401)
        self.assertEqual(self.client.post(f"/api/ability-proposals/{prop1}/accept").status_code, 401)
        self.assertEqual(self.client.post(f"/api/ability-proposals/{prop1}/dismiss").status_code, 401)

        # Học sinh -> 403
        with signed_in(self.app, role="student", user_id=self.student1_user, student_id=self.student1):
            self.assertEqual(self.client.get(f"/api/profiles/{self.profile1}/ability-proposals").status_code, 403)
            self.assertEqual(self.client.post(f"/api/ability-proposals/{prop1}/accept").status_code, 403)
            self.assertEqual(self.client.post(f"/api/ability-proposals/{prop1}/dismiss").status_code, 403)

        # Giáo viên lớp khác -> 404 giống hệt khi không tồn tại
        with signed_in(self.app, role="teacher", user_id=self.other_teacher):
            r_other_list = self.client.get(f"/api/profiles/{self.profile1}/ability-proposals")
            r_miss_list = self.client.get(f"/api/profiles/{missing_profile}/ability-proposals")
            self.assertEqual(r_other_list.status_code, 404)
            self.assertEqual(r_other_list.json(), r_miss_list.json())

            r_other_acc = self.client.post(f"/api/ability-proposals/{prop1}/accept")
            r_miss_acc = self.client.post(f"/api/ability-proposals/{missing_prop}/accept")
            self.assertEqual(r_other_acc.status_code, 404)
            self.assertEqual(r_other_acc.json(), r_miss_acc.json())

            r_other_dis = self.client.post(f"/api/ability-proposals/{prop1}/dismiss")
            r_miss_dis = self.client.post(f"/api/ability-proposals/{missing_prop}/dismiss")
            self.assertEqual(r_other_dis.status_code, 404)
            self.assertEqual(r_other_dis.json(), r_miss_dis.json())

        # Admin -> 200
        with signed_in(self.app, role="admin", user_id=self.admin):
            self.assertEqual(self.client.get(f"/api/profiles/{self.profile1}/ability-proposals").status_code, 200)
            self.assertEqual(self.client.post(f"/api/ability-proposals/{prop1}/dismiss").status_code, 200)


if __name__ == "__main__":
    import unittest

    unittest.main()
