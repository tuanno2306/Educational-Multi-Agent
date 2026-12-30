# EduAgent Studio

EduAgent Studio giúp giáo viên giao bài, chấm bài môn Toán và tạo bài luyện theo nhu cầu của từng học sinh. AI chấm và đề xuất; giáo viên kiểm tra, sửa và quyết định trước khi học sinh nhìn thấy kết quả.

| Vai trò | Làm được gì |
| --- | --- |
| Quản trị viên | Tạo và khóa tài khoản, tạo lớp, phân công giáo viên, xem lượt dùng AI và tình trạng dịch vụ |
| Giáo viên | Quản lý lớp mình, sinh và duyệt đề luyện, giao đề kiểm tra, xác nhận điểm rồi công bố, duyệt đề xuất năng lực, xem tổng quan lớp |
| Học sinh | Làm bài trên máy hoặc nộp ảnh, PDF bài làm giấy; xem điểm, nhận xét, lời giải và tiến bộ của mình |

Hướng dẫn cho từng vai trò: [docs/HUONG_DAN.md](docs/HUONG_DAN.md). Danh sách việc và phạm vi: [docs/TASKS.md](docs/TASKS.md).

## Cấu trúc thư mục

```text
.
├── frontend/
│   └── src/
│       ├── app/
│       │   ├── page.tsx                 # Lớp học và hồ sơ học sinh
│       │   ├── classrooms/, students/   # Tổng quan lớp, hồ sơ từng em
│       │   ├── assessment/              # Gia sư AI: chấm bài giấy tải lên
│       │   ├── assignments/             # Giao bài, xác nhận điểm, công bố
│       │   ├── student/                 # Khu vực của học sinh
│       │   ├── admin/                   # Khu vực quản trị
│       │   └── materials/, reference-exams/
│       ├── components/
│       └── lib/                         # API client, kiểu dữ liệu và tiện ích
├── backend/
│   ├── app/
│   │   ├── main.py                      # Điểm vào FastAPI, quyền theo nhóm API
│   │   ├── auth.py, access.py           # Phiên đăng nhập; quyền trên lớp, hồ sơ, bài nộp
│   │   ├── routers/                     # Các endpoint HTTP
│   │   ├── agents/                      # Đọc, chấm, sinh, kiểm định, đề xuất năng lực
│   │   ├── grading_worker.py            # Hàng chờ chấm bài học sinh nộp
│   │   ├── ability_jobs.py              # Đề xuất năng lực sau khi công bố
│   │   └── migrate.py, create_admin.py  # Lệnh cài đặt
│   ├── schema/, migrations/             # Schema gốc và các thay đổi
│   ├── evals/                           # Bài mẫu có kết quả chuẩn để đo độ chính xác khi chấm
│   └── tests/
├── docker/                              # Nginx, khởi động và health check
├── scripts/                             # Chạy cục bộ, sao lưu
├── docs/                                # Hướng dẫn sử dụng, danh sách việc
├── output/                              # Kết quả tạo khi chạy, ngoài Git
├── ability_tree.json                   # Dữ liệu cây năng lực
├── .env.example                        # Mẫu cấu hình môi trường
├── compose.yaml                        # Chạy thật
├── compose.dev.yaml                    # Postgres cục bộ để phát triển và test
└── Dockerfile
```

## Cài đặt lần đầu

1. Chép `.env.example` thành `.env` rồi điền kết nối Supabase, Gemini và Qdrant.
2. Tạo bảng trong database. Lệnh nhận ra database trống hoặc database đang có dữ liệu, và chỉ chạy những migration còn thiếu:

   ```bash
   cd backend
   DB_URL="$(sed -n 's/^SUPABASE_DB_URL=//p' ../.env)"
   ../.venv/bin/python -m app.migrate --database-url "$DB_URL" --allow-remote
   ```

3. Tạo quản trị viên đầu tiên (mật khẩu nhập ở lời nhắc, tối thiểu 8 ký tự):

   ```bash
   ../.venv/bin/python -m app.create_admin --username quantri --full-name "Tên quản trị viên"
   ```

4. Chạy ứng dụng, đăng nhập bằng tài khoản vừa tạo, rồi tạo giáo viên và lớp.

### Nâng cấp database đang dùng từ bản chưa có đăng nhập

1. Sao lưu trước: `./scripts/backup_db.sh`.
2. Kiểm tra lớp cũ có `teacher_id` không. Bảng `users` lúc này còn trống nên migration sẽ dừng, không đổi dữ liệu, nếu còn lớp có `teacher_id`:

   ```sql
   SELECT id, name, teacher_id FROM public.classrooms WHERE teacher_id IS NOT NULL;
   ```

   Nếu có, ghi lại rồi đặt `teacher_id` về `NULL`.
3. Chạy bước 2 và 3 của phần cài đặt lần đầu.
4. Đăng nhập bằng tài khoản quản trị, tạo giáo viên, rồi vào **Lớp học & phân công** gán giáo viên cho từng lớp cũ. Chưa gán thì giáo viên thấy danh sách lớp trống.

Phiên duyệt đề cũ trong `output/practice-reviews/` không được tự chuyển vào database.

## Chạy bằng Docker

Cần Docker và file `.env` ở thư mục gốc. Tại thư mục gốc:

```powershell
docker compose up --build -d
docker compose logs -f app
```

Mở `http://localhost:3000`. `Dockerfile` chạy `npm ci` và **`npm run build`** ở bước
build, dùng [Next.js standalone](https://nextjs.org/docs/app/api-reference/config/next-config-js/output)
khi chạy. Một container chứa Next.js, Uvicorn và Nginx; frontend gọi `/api` cùng
địa chỉ qua Nginx. Cổng backend 8000 chỉ dùng nội bộ container. Một service thoát thì container dừng các service còn lại; Compose khởi động lại.

Docker chạy Docling trực tiếp với OCR RapidOCR, dùng PyTorch CPU.
Gemini ở nhánh RAG chỉ tạo embedding. Model layout/table được cache trong
`./.cache/huggingface`; tokenizer đóng sẵn trong image. Kết quả
Assessment ghi vào `./output` trên máy qua bind mount. `.env`, PDF, output và
`node_modules` cục bộ được loại khỏi build context; key chỉ được truyền lúc chạy.

Nếu cổng 3000 đang được dùng, đặt `$env:APP_PORT="3001"` trước lệnh Compose để mở
`http://localhost:3001`. Dừng ứng dụng bằng `docker compose down`; output và cache
vẫn được giữ.

### Mở cho người dùng thật

Container chỉ mở cổng ở `127.0.0.1`. Đặt một proxy HTTPS (Caddy, Nginx, Cloudflare Tunnel…) phía trước và:

- Đặt `COOKIE_SECURE=true` trong `.env` để cookie đăng nhập chỉ đi qua HTTPS.
- Để proxy ghi địa chỉ người dùng vào cuối `X-Forwarded-For` (Caddy và Cloudflare làm sẵn; Nginx dùng `$proxy_add_x_forwarded_for`). Giới hạn đăng nhập sai dựa vào địa chỉ này.
- Cho phép tải lên ít nhất 110 MB; nếu chấm nhiều em một lượt ở **Gia sư AI** thì cần nhiều hơn. Giới hạn của ứng dụng nằm trong [docker/nginx.conf](docker/nginx.conf).
- Chỉ chạy một container. Hàng chờ đề xuất năng lực và giới hạn đăng nhập nằm trong bộ nhớ của tiến trình.

### Sao lưu

```bash
./scripts/backup_all.sh               # database và tệp PDF, ghi vào backups/
./scripts/install_backup_timer.sh     # hẹn giờ chạy hằng ngày lúc 2 giờ sáng; --remove để tắt
```

- `backup_db.sh` giữ 14 bản database gần nhất. Script dùng `SUPABASE_DB_URL` trong `.env`; đặt biến môi trường `BACKUP_DATABASE_URL` hoặc `BACKUP_KEEP` để đổi.
- `backup_storage.py` chép tệp từ Supabase Storage vào `backups/storage/`, lần sau chỉ tải tệp mới hoặc đã đổi. Tệp đã xóa khỏi Storage được giữ thêm 30 ngày (`BACKUP_STORAGE_KEEP_DAYS`).
- Lịch chạy dùng systemd của người dùng, máy tắt lúc 2 giờ thì chạy bù ở lần đăng nhập sau. Trên máy chủ không ai đăng nhập, chạy thêm `sudo loginctl enable-linger $USER`. Xem kết quả: `journalctl --user -u eduagent-backup`.

Khôi phục vào một database trống. Supabase gắn thêm thuộc tính cột `pg_attver` mà Postgres thường không hiểu, nên lệnh `sed` bỏ thuộc tính này; dữ liệu không bị ảnh hưởng:

```bash
docker run --rm -i postgres:17 pg_restore --clean --if-exists --no-owner -f - < backups/eduagent-....dump \
  | sed -E '/^ALTER TABLE ONLY .* SET \(pg_attver=[0-9]+\);$/d' \
  | docker run --rm -i --network host postgres:17 psql "$URL_DATABASE_TRONG" -v ON_ERROR_STOP=1
```

Bản sao lưu có thông tin học sinh, hãy cất nơi an toàn và chép thêm một bản ra máy khác. Khôi phục tệp PDF bằng cách tải lại nội dung `backups/storage/` lên bucket, giữ nguyên đường dẫn.

## Phát triển cục bộ

Chạy hoàn toàn trên máy: Postgres trong Docker, tệp lưu ở `output/dev-storage`, không động tới Supabase hay Qdrant.

```bash
python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
(cd frontend && npm ci)
./scripts/dev_backend.sh     # http://localhost:8001, tự chạy migration
./scripts/dev_frontend.sh    # http://localhost:3001
```

Tạo quản trị viên cho database cục bộ:

```bash
cd backend
SUPABASE_DB_URL=postgresql://eduagent:eduagent@127.0.0.1:5434/eduagent \
  ../.venv/bin/python -m app.create_admin --username quantri --full-name "Quản trị"
```

Kiểm tra trước khi gửi thay đổi (cần `docker compose -f compose.dev.yaml up -d`):

```bash
cd backend && ../.venv/bin/python -m unittest discover tests
cd frontend && npx tsc --noEmit && npm run build
```

Đo độ chính xác khi chấm, nên chạy mỗi khi đổi prompt hoặc model:

```bash
cd backend
../.venv/bin/python -m app.grading_accuracy samples     # bộ bài mẫu trong evals/grading_cases.json, có gọi Gemini
ASSESSMENT_MODEL=tên-model ../.venv/bin/python -m app.grading_accuracy samples   # thử model khác
../.venv/bin/python -m app.grading_accuracy published   # so máy với kết quả giáo viên đã công bố, chỉ đọc database
```

Thêm API mới thì phải khai báo quyền của nó trong `backend/tests/test_permission_matrix.py`, nếu không test sẽ báo lỗi.

## AI và xử lý tài liệu

### Chạy Qwen qua OpenRouter

Đặt `OPENROUTER_API_KEY`, `LLM_PROVIDER=openrouter` và
`ASSESSMENT_MODEL=qwen/qwen3.7-flash` trong `.env`.
Các agent đọc PDF, chấm, tổng hợp, sinh đề và kiểm định đều dùng cấu hình này.
OpenRouter dùng JSON mode và backend kiểm tra đầu ra bằng schema Pydantic.
Toàn bộ agent và subagent dùng reasoning MINIMAL. Nếu chọn NVIDIA, mức này được ánh xạ sang LOW.
Hai biến `ASSESSMENT_CONCURRENCY` và `GENERATOR_CONCURRENCY` trong ví dụ đặt là 10.
OpenRouter đi thẳng đến API, còn bộ đếm 15 lượt/70 giây chỉ áp dụng khi gọi Gemini.
Giới hạn của nhà cung cấp, ngân sách các request đang chạy và giới hạn tài khoản OpenRouter vẫn có thể trả 402/429.

Đặt `EMBEDDING_PROVIDER=gemini` để giữ nguyên các chỉ mục Gemini Embedding 2 đã có.
Luồng này giữ batch 40 và bộ đếm 100 mục/phút cho embedding.

Nếu chuyển cả RAG qua OpenRouter, đặt `EMBEDDING_PROVIDER=openrouter`,
`EMBEDDING_MODEL=qwen/qwen3-embedding-8b`,
`EMBEDDING_REVISION=qwen3-embedding-8b/query-instruct-v1` và
`EMBEDDING_DIMENSIONS=4096`. Dùng các collection
`learning_materials_qwen`, `reference_exams_qwen`, `question_dataset_qwen`
qua các biến `QDRANT_*_COLLECTION`.
Tài liệu đã index bằng model khác cần lập chỉ mục lại trước khi dùng với Qwen.
Hai model OpenRouter này tính phí theo token.

### Chạy toàn bộ AI qua NVIDIA

Để chuyển cả các agent và embedding qua NVIDIA, điền `NVIDIA_API_KEY` vào `.env` và đặt các biến sau. Giữ nguyên khóa Gemini nếu cần quay lại.

```dotenv
LLM_PROVIDER=nvidia
EMBEDDING_PROVIDER=nvidia
NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1
ASSESSMENT_MODEL=nvidia/nemotron-3.5-super-vl-120b-a12b
EMBEDDING_MODEL=nvidia/nemotron-3.5-embed-1b
EMBEDDING_REVISION=nvidia/nemotron-3.5-embed-1b/passage-query-v1
EMBEDDING_DIMENSIONS=2048
QDRANT_MATERIALS_COLLECTION=learning_materials_nvidia
QDRANT_REFERENCE_EXAMS_COLLECTION=reference_exams_nvidia
QDRANT_QUESTIONS_COLLECTION=question_dataset_nvidia
```

Khởi động lại backend để nhận cấu hình. Tài liệu đã index bằng Gemini cần lập chỉ mục lại trước khi dùng với NVIDIA. Nếu nhóm dùng chung cơ sở dữ liệu, thống nhất trước khi lập chỉ mục lại vì thao tác cập nhật trạng thái chỉ mục của tài liệu.

### Cấu hình Gemini mặc định

Đặt `GEMINI_API_KEY` cho agent đọc bài, chấm bài, tổng hợp đề xuất và sinh bài luyện.
Model sinh mặc định là `gemini-3.5-flash-lite`, cấu hình bằng `ASSESSMENT_MODEL`.
`GEMINI_BASE_URL` mặc định là `https://generativelanguage.googleapis.com/v1beta`.
Embedding dùng `gemini-embedding-2`, dùng chung
`GEMINI_API_KEY`, trả một vector 1024 chiều riêng cho mỗi đoạn. Query có prefix
`task: search result | query:`; tài liệu có prefix `title: none | text:`.
Vector được chuẩn hóa L2 trước khi gửi Qdrant.
PDF được parse local bằng Docling, OCR RapidOCR `lang=["vi"]`, layout và bảng
xử lý từng nhóm 5 trang. UI cập nhật khoảng trang hiện tại (ví dụ
`6–10/70`) và số trang đã xong. Chỉ text/bảng được chunk và đưa vào embedding, không chunk ảnh.

## Chuẩn bị dữ liệu

- **Supabase:** Lệnh `app.migrate` tạo bảng và dữ liệu cây năng lực. Tạo bucket riêng tư để lưu PDF.
- **Qdrant:** Điền URL và API key có quyền đọc, ghi vào `.env`. Học liệu và kho đề tham khảo được lập chỉ mục riêng. Xem tên collection và các biến kết nối trong [.env.example](.env.example).

## Gia sư AI: chấm bài giấy và sinh đề luyện

1. Mở **Lớp học** để chọn hoặc tạo lớp và hồ sơ học sinh.
2. Nếu muốn dùng tài liệu tham khảo, tải sách hoặc tài liệu PDF lên **Học liệu**. Tải đề mẫu lên **Kho đề tham khảo** để dùng khi sinh bài luyện. Chờ tài liệu lập chỉ mục xong.
3. Mở **Gia sư AI**, chọn học sinh và tải đề chung hoặc đề riêng cùng bài làm tương ứng. Mỗi tệp PDF tối đa 50 MB. Hệ thống đọc cả tệp; tệp dài hơn 20 trang thì chọn trang cần đọc.
4. Chọn học liệu nếu cần và đặt số câu luyện cho từng học sinh. Có bốn dạng bài gồm trắc nghiệm, điền khuyết, trả lời ngắn và tự luận. Mặc định mỗi đề luyện có 5 câu trắc nghiệm và 3 câu tự luận. Đặt tất cả về 0 nếu chỉ muốn đánh giá.
5. Chạy đánh giá. Đối chiếu đề và bài làm mà hệ thống đã đọc với PDF gốc, rồi xem nhận xét, lỗi và đề xuất theo từng câu. Kết quả do AI tạo cần được giáo viên kiểm tra, nhất là với chữ viết tay và công thức.
6. Chọn **Sinh đề luyện** ở kết quả của học sinh để tạo bài tập theo kế hoạch đã lập.

## Dữ liệu được lưu ở đâu

- **Database:** tài khoản, lớp, bài giao, bài nộp, kết quả chấm, phiên duyệt đề, lịch sử năng lực, lượt dùng AI. Xem lại kết quả cũ ở trang hồ sơ của từng học sinh.
- **Storage:** PDF học liệu, đề kiểm tra, đáp án và bài làm giấy.
- **`output/assessment/<run_id>/`:** bản ghi chi tiết của từng lượt chấm ở **Gia sư AI**, dùng để gỡ lỗi và làm học liệu khi sinh đề. Bật **Debug** trước khi chạy nếu cần xem dữ liệu gửi vào model.

Các nơi này đều chứa bài làm và thông tin học sinh.
