# Danh sách việc: EduAgent 3 vai trò Admin, Giáo viên, Học sinh

## Context

Khi bắt đầu, EduAgent chấm bài, sinh đề và duyệt đề được, nhưng chưa có đăng nhập, kết quả chỉ nằm trong file JSON ở `output/`, và đề duyệt xong chưa giao được cho học sinh. File này chia toàn bộ phần còn thiếu thành việc nhỏ để làm lần lượt hoặc chia cho nhiều người.

**Đã chốt:** một trường · tự quản lý đăng nhập ở FastAPI · học sinh làm online và nộp bài giấy · AI đề xuất điểm năng lực, giáo viên duyệt.
**Tôi giả định, sửa nếu sai:** mỗi lớp một giáo viên · học sinh không tự đăng ký · học sinh chỉ thấy kết quả sau khi giáo viên công bố.

**Cách đọc:** cỡ S/M/L là độ phức tạp tương đối. "Cần" là việc phải xong trước. Mỗi việc nên là một commit hoặc một PR nhỏ.

## Thứ tự và cột mốc

| Mốc | Gồm | Kết quả dùng được |
|---|---|---|
| 1 | A + B | Có đăng nhập, mỗi giáo viên chỉ thấy lớp mình |
| 2 | C + D | Xem lại được kết quả cũ; admin quản lý tài khoản, lớp |
| 3 | E + F | Học sinh làm đề luyện online, có điểm. **Đủ để demo cả 3 vai trò** |
| 4 | G | Nộp bài giấy, giao đề kiểm tra cả lớp |
| 5 | H + I | Đề xuất năng lực, biểu đồ, hoàn thiện triển khai |

Nếu có nhiều người: sau mốc 1, C và D làm song song được; trong E–F, một người làm API, một người làm giao diện.

---

## A. Nền tảng

- [x] **A1. Postgres cục bộ và schema gốc** (S) · Cần: không
  Dump chỉ schema từ Supabase vào `backend/schema/baseline.sql`, thêm `compose.dev.yaml` chạy Postgres 17. Bỏ dòng `/backend/migrations/` trong `.gitignore`.
  *Xong khi:* database trống dựng lên được từ repo và chạy được trang Lớp học với dữ liệu cây năng lực.
- [x] **A2. Migration tài khoản** (S) · Cần: A1
  `backend/migrations/002_accounts.sql`: bảng `users` (username, password_hash, full_name, role, student_id, is_active, must_change_password), `sessions` (token_hash, user_id, expires_at); FK cho `classrooms.teacher_id`; `documents.uploaded_by`. Bật RLS, không tạo policy.
  *Xong khi:* chạy được trên database cục bộ và không xóa dữ liệu nào.
- [x] **A3. Dọn dữ liệu khỏi Git** (S) · Cần: không
  Ignore cả `output/`, `git rm --cached` tệp trong `output/practice-reviews/`. Tệp vẫn còn trong lịch sử Git; bạn quyết định có xóa lịch sử không.
  *Xong khi:* `git ls-files output` không trả gì.

## B. Đăng nhập và phân quyền

- [x] **B1. Lõi xác thực** (M) · Cần: A2
  `backend/app/auth.py`: băm argon2, tạo và hủy phiên (chỉ lưu hash của token), `current_user`, `require_role`. Thêm `argon2-cffi` vào `requirements.txt`.
  *Xong khi:* có test cho mật khẩu sai, phiên hết hạn, tài khoản bị khóa.
- [x] **B2. API đăng nhập** (S) · Cần: B1
  `routers/auth.py`: login, logout, me, đổi mật khẩu. Cookie httpOnly, SameSite=Lax, cờ Secure qua env. Giới hạn số lần đăng nhập sai.
- [x] **B3. Lệnh tạo admin đầu tiên** (S) · Cần: B1
  `python -m app.create_admin`, nhập mật khẩu qua prompt.
- [x] **B4. Chặn mọi API chưa đăng nhập** (S) · Cần: B1
  Gắn dependency khi `include_router` trong `main.py`. Công khai: `/api/live`, login. Chỉ admin: `/api/health`, `/api/vectors/setup`, `/api/vectors/datasets*`.
  *Xong khi:* test duyệt toàn bộ `app.routes` và báo lỗi nếu có route quên bảo vệ.
- [x] **B5. Quyền trên lớp và hồ sơ** (M) · Cần: B4
  `backend/app/access.py`, áp dụng vào `routers/classrooms.py` và `routers/assessment.py`. Tạo lớp thì tự gán `teacher_id`.
  *Xong khi:* giáo viên A nhận 404 với lớp và hồ sơ của giáo viên B.
- [x] **B6. Quyền trên học liệu và tệp** (M) · Cần: B4
  `routers/materials.py`: ghi `uploaded_by`, chỉ xóa tài liệu của mình (admin xóa tất cả), lượt xử lý chỉ người tạo xem/hủy, `/api/files/*` chỉ giáo viên và admin.
- [x] **B7. Quyền khi sinh đề** (S) · Cần: B5
  `routers/generator.py` và tạo phiên duyệt: bắt buộc `student_profile_id` thuộc lớp của giáo viên.
- [x] **B8. Trang đăng nhập** (M) · Cần: B2
  `/login`, đổi mật khẩu lần đầu, `AuthProvider`. Thêm `credentials: "include"` vào `apiFetch` (`lib/api.ts`), `assessment/page.tsx`, `PdfLibrary.tsx`. Gặp 401 thì về trang đăng nhập.
- [x] **B9. Menu theo vai trò** (S) · Cần: B8
  `AppShell.tsx`: menu riêng từng vai trò, tên người dùng, đăng xuất, bỏ mục "Sắp ra mắt". Vào nhầm khu vực thì chuyển về trang của mình.
- [x] **B10. Sửa test hiện có** (S) · Cần: B4–B7
  `test_exercise_generator.py`, `test_material_pipeline.py` dùng người dùng giả qua `dependency_overrides`.

## C. Lưu kết quả vào database

- [x] **C1. Migration kết quả** (S) · Cần: A2
  `003_results.sql`: `practice_reviews` (profile_id, created_by, approved_version_id, `data jsonb`), `assessment_results` (run_id + profile_id, assessment, parsed_questions, generation_plan, learning_profile, practice_config).
- [x] **C2. Phiên duyệt đề dùng database** (M) · Cần: C1, B5
  `practice_reviews.py`: thay phần thân `load_review`/`save_review`, giữ chữ ký hàm. Kiểm tra quyền sở hữu trong `routers/practice_review.py`. Sửa test đang patch `REVIEW_DIR`.
- [x] **C3. Lưu kết quả chấm** (S) · Cần: C1
  `routers/assessment.py`: ghi `assessment_results` sau `save_result`. Vẫn giữ tệp trong `output/` cho debug và học liệu của Generator.
- [x] **C4. API lịch sử** (S) · Cần: C2, C3
  Liệt kê kết quả chấm và đề luyện theo học sinh.
- [x] **C5. Trang hồ sơ học sinh** (M) · Cần: C4
  `/students/[profileId]`: năng lực, lịch sử chấm, đề luyện. Mở lại kết quả cũ và sinh đề từ đó, dùng lại `AssessmentResult`, `ExerciseGenerator`.

## D. Admin

- [x] **D1. API tài khoản** (M) · Cần: B4
  `routers/admin.py`: liệt kê, tạo, khóa, đặt lại mật khẩu (hủy luôn các phiên cũ).
- [x] **D2. Cấp tài khoản cả lớp** (M) · Cần: D1
  Tạo hàng loạt cho học sinh chưa có tài khoản, mật khẩu tạm hiện một lần, bản in được. Giáo viên đặt lại được mật khẩu cho học sinh lớp mình.
- [x] **D3. Trang Tài khoản** (M) · Cần: D1, D2, B9
- [x] **D4. Trang Lớp học và phân công** (S) · Cần: D1, B9
  Gán hoặc đổi giáo viên; lọc lớp chưa có giáo viên.
- [x] **D5. Trang Tổng quan** (S) · Cần: D1, B9
  Số tài khoản, lớp, tình trạng dịch vụ từ `/api/health`.
- [x] **D6. Theo dõi lượt dùng AI** (M) · Cần: C1, B9
  Bảng `ai_usage`; ghi tại `generate_json` (`agents/gemini.py`), người dùng và chức năng truyền qua contextvar. Trang xem theo ngày, giáo viên, chức năng.

## E. Giao bài và làm bài online

- [x] **E1. Migration giao bài** (S) · Cần: C1
  `005_assignments.sql`: `assignments` (kind `practice`/`exam`, lớp, hạn nộp, review_id + version_id, tệp đề, tệp đáp án), `submissions` (duy nhất theo bài + học sinh).
  Trạng thái: `assigned → in_progress → submitted → grading → graded → published`, thêm `failed`.
- [x] **E2. API giao bài của giáo viên** (M) · Cần: E1, C2
  `routers/assignments.py`: giao đề đã duyệt cho đúng học sinh của đề, danh sách, chi tiết, thu hồi khi chưa ai nộp.
- [x] **E3. API của học sinh** (M) · Cần: E1
  `routers/student.py`: bài của em, xem đề, lưu nháp, nộp. Chỉ trả các trường trong danh sách cho phép.
  *Xong khi:* test xác nhận không lộ `answer`, `solution`, hồ sơ, kế hoạch đề trước khi công bố; không đọc được bài của bạn; không sửa được sau khi nộp.
- [x] **E4. Nút Giao bài và trang danh sách** (M) · Cần: E2
  Nút trong `PracticeReview.tsx` khi đề đã duyệt; `/assignments` có tình trạng nộp.
- [x] **E5. Trang Bài của em** (S) · Cần: E3, B9
  `/student`: cần làm, đã nộp, đã có kết quả. Ưu tiên màn hình điện thoại.
- [x] **E6. Màn hình làm bài** (L) · Cần: E3
  Bốn dạng câu, tự lưu nháp, nút chèn phân số/lũy thừa/đơn vị, xác nhận khi còn câu trống.

## F. Chấm bài online

- [x] **F1. Chấm bằng code** (S) · Cần: E1
  Trắc nghiệm so nhãn; điền khuyết chuẩn hóa khoảng trắng, dấu phẩy/chấm thập phân rồi so. Không khớp thì chuyển cho AI.
- [x] **F2. Agent chấm bài online** (M) · Cần: F1
  `agents/submission_grader.py`: một lượt gọi cho cả bài, dùng lại `generate_json` và schema `QuestionResult`, đối chiếu đáp án có sẵn.
- [x] **F3. Hàng chờ chấm** (L) · Cần: F2
  `app/grading_worker.py` chạy trong `lifespan`, lấy bài từ database. Cần hàng chờ vì Gemini giới hạn 15 lượt/70 giây.
  *Xong khi:* khởi động lại giữa chừng không mất và không chấm trùng bài; lỗi thì chuyển `failed` và chấm lại được.
- [x] **F4. Giáo viên xác nhận và công bố** (M) · Cần: F3, E4
  `/assignments/[id]`: sửa kết quả từng câu, nhận xét, công bố. Điểm gợi ý thang 10: đúng 1, đúng một phần 0,5, sai 0. Câu `unknown` phải được quyết định trước khi công bố.
- [x] **F5. Học sinh xem kết quả** (S) · Cần: F4
  Điểm, nhận xét, lời giải; không hiện nhóm phân hóa hay ghi chú nội bộ.

## G. Bài giấy và đề kiểm tra

- [x] **G1. Nộp ảnh hoặc PDF** (M) · Cần: E3
  Ghép ảnh thành một PDF bằng Pillow, xoay đúng chiều, tối đa 20 trang, lưu qua `storage_service`. Có xem trước và sắp xếp trang. Tệp chỉ chủ bài và giáo viên của lớp mở được.
- [x] **G2. Giao đề kiểm tra cho cả lớp** (M) · Cần: E2
  Tải PDF đề, đáp án (tùy chọn), chọn học liệu.
- [x] **G3. Tách `run_baseline`** (M) · Cần: không
  Thành `grade_questions` và `recommend_and_plan`; hàm cũ gọi lại hai hàm này.
  *Xong khi:* `test_assessment_baseline.py` đạt mà không phải sửa.
- [x] **G4. Chấm bài giấy trong hàng chờ** (L) · Cần: F3, G1, G2, G3
  Dùng lại `read_answers`, `_retrieved_material_parts`. Đề chung chỉ tách câu một lần cho cả lớp.
- [x] **G5. Tạo đề tiếp theo** (M) · Cần: G3, C3, F4
  Từ bài đã công bố, chọn số câu rồi chạy `recommend_and_plan`, nối vào luồng sinh đề hiện có.

## H. Năng lực và thống kê

- [x] **H1. Lịch sử điểm năng lực** (S) · Cần: C1
  `006_ability.sql`: `ability_score_history`, `ability_proposals`. Sửa tay cũng ghi lịch sử.
- [x] **H2. Agent đề xuất** (M) · Cần: H1, F4
  `agents/ability_advisor.py`: chạy sau khi công bố, mỗi thay đổi tối đa ±1 và kèm câu làm căn cứ; thiếu căn cứ thì giữ nguyên.
- [x] **H3. Giáo viên duyệt đề xuất** (M) · Cần: H2, C5
  Chấp nhận, sửa hoặc bỏ qua. Ghi qua hàm SQL có sẵn `teacher_update_student_profile`.
- [x] **H4. Biểu đồ tiến độ** (M) · Cần: H1
  Trên trang hồ sơ của giáo viên và trang "Tiến bộ của em".
- [x] **H5. Tổng quan lớp** (M) · Cần: F4
  Tỉ lệ nộp, lỗi thường gặp theo `error_type`, học sinh cần chú ý.

## I. Hoàn thiện

- [x] **I1. Test phân quyền tổng thể** (M) · Cần: G4, H3
  Ma trận vai trò × API, chạy trên Postgres cục bộ.
- [ ] **I2. Đưa migration lên Supabase** (S) · Cần: cột mốc tương ứng
  Sao lưu trước; kiểm tra `teacher_id` cũ khớp `users`. **Chỉ chạy khi bạn đồng ý.** Sau đó tạo admin và gán giáo viên cho lớp cũ, nếu không giáo viên thấy danh sách trống.
- [x] **I3. Triển khai** (M) · Cần: I1
  HTTPS, cookie Secure, sao lưu định kỳ, giới hạn dung lượng tải lên trong `docker/nginx.conf`.
- [x] **I4. Tài liệu** (S) · Cần: I1
  Cập nhật README, `.env.example`, hướng dẫn ngắn cho từng vai trò.

---

## Kiểm chứng sau mỗi việc

- Backend: `cd backend && ../.venv/bin/python -m unittest discover tests`
- Frontend: `cd frontend && npx tsc --noEmit && npm run build`
- Hết mỗi mốc: đi thử toàn luồng trên trình duyệt với cả 3 vai trò, rồi `docker compose up --build` và kiểm tra health check.

## Để sau
Nhiều trường, nhiều giáo viên một lớp, tài khoản phụ huynh, quên mật khẩu qua email, thông báo đẩy, môn ngoài Toán.
