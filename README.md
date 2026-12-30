# EduAgent Studio

## Thông tin đề tài

- **Tên đề tài:** Ứng dụng multi-agent để hỗ trợ giáo viên thiết kế hoạt động giảng dạy theo sát đề cương và giáo trình được tối ưu theo trình độ phân hóa của lớp học.
- **Lớp:** INT3406#4
- **Nhóm thực hiện:** Nhóm 12

## Giới thiệu dự án

EduAgent Studio hỗ trợ giáo viên quản lý lớp, theo dõi năng lực học sinh, giao và đánh giá bài tập Toán, đồng thời tạo đề luyện cá nhân hóa theo năng lực từng học sinh. Các agent Assessment, Generator và Evaluator phối hợp phân tích bài làm, sinh đề luyện và đánh giá chất lượng đề để giáo viên xem xét. Hệ thống sử dụng RAG để truy xuất nội dung liên quan từ giáo trình và kho đề tham khảo, giúp đề bám sát phạm vi kiến thức và cung cấp căn cứ cho quá trình sinh đề.

Hướng dẫn sử dụng: [docs/HUONG_DAN.md](docs/HUONG_DAN.md).

Slide dự án: [EduAgent Studio](https://docs.google.com/presentation/d/17OFQ3H2zqZe4mMtZUM555QRB02xVzRO4/edit?usp=sharing&ouid=105463797113567112111&rtpof=true&sd=true).

## Phân công công việc

| Họ và tên | MSV | Công việc phụ trách/tham gia triển khai | Tỉ lệ |
| --- | --- | --- | ---: |
| Nguyễn Danh Đạt | 24022285 | Xây dựng nhóm agents Assessment, agent Generator và quy trình RAG. | 25% |
| Vũ Hoàng Dũng | 24022303 | Xây dựng nhóm agents Assessment và quy trình RAG. | 25% |
| Phan Anh Đức | 24022297 | Xây dựng nhóm agents Assessment, agent Evaluator và vòng lặp tạo lại đề từ phản hồi giáo viên. | 25% |
| Trần Công Tuấn | 24022485 | Phát triển khung ứng dụng và giao diện quản lý lớp. Thiết kế biểu đồ hồ sơ năng lực của học sinh. Xây dựng agent đề xuất cập nhật hồ sơ năng lực học sinh. | 25% |

## Cấu trúc dự án

```text
.
├── backend/
│   ├── app/             # API, agents và xử lý nghiệp vụ
│   ├── evals/           # Dữ liệu đánh giá
│   ├── migrations/      # Các thay đổi database
│   ├── schema/          # Schema và dữ liệu khởi tạo
│   └── tests/           # Kiểm thử backend
├── frontend/
│   └── src/             # Giao diện Next.js
├── docker/              # Cấu hình khởi chạy và Nginx
├── docs/                # Tài liệu dự án
├── scripts/             # Script phát triển và sao lưu
├── structure/           # Hình minh họa cấu trúc dự án
├── output/              # Dữ liệu phát sinh khi chạy
├── ability_tree.json    # Cây năng lực
├── compose.dev.yaml     # PostgreSQL cho môi trường phát triển
├── compose.yaml         # Cấu hình Docker chạy ứng dụng
├── Dockerfile
└── .env.example         # Mẫu cấu hình môi trường
```

## Cấu hình `.env`

Docker đọc file `.env`; `.env.example` chỉ là file mẫu. Cấu hình các giá trị sau trong `.env`:

- `SUPABASE_DB_URL` để kết nối database đã chuẩn bị.
- OpenRouter là provider LLM mặc định trong file mẫu: đặt `LLM_PROVIDER=openrouter`, `OPENROUTER_API_KEY` và `OPENROUTER_BASE_URL`. `ASSESSMENT_MODEL` chọn model; mẫu hiện đặt `qwen/qwen3.7-flash`.
- Gemini là phương án thay thế thủ công cho tác vụ LLM: đổi `LLM_PROVIDER=gemini`, đặt `GEMINI_API_KEY` và chọn `ASSESSMENT_MODEL` phù hợp. Ứng dụng không tự chuyển sang Gemini khi OpenRouter lỗi.
- Cấu hình `SUPABASE_URL` và `SUPABASE_SECRET_KEY` để lưu tệp; `QDRANT_URL` và `QDRANT_API_KEY` cho tìm kiếm vector.

Lưu ý: file mẫu đặt `EMBEDDING_PROVIDER=gemini`, nên `GEMINI_API_KEY` vẫn cần cho embedding/RAG, kể cả khi OpenRouter đang xử lý sinh và chấm bài.

## Chạy trên Windows

Yêu cầu Docker Engine hoặc Docker Desktop. Database và tài khoản quản trị đã được chuẩn bị sẵn.

Nếu chưa có `.env`, tạo từ file mẫu:

```powershell
Copy-Item .env.example .env
```

Tại thư mục gốc của project, khởi động app:

```powershell
docker compose up --build -d
```

Mở `http://localhost:3000` và đăng nhập bằng tài khoản quản trị đã có.

Xem log hoặc dừng app:

```powershell
docker compose logs -f app
docker compose down
```

## Chạy trên Linux

Yêu cầu Docker Engine và Docker Compose. Tại thư mục gốc, tạo `.env` từ file mẫu nếu chưa có:

```bash
cp -n .env.example .env
```

Khởi động app:

```bash
docker compose up --build -d
```

Mở `http://localhost:3000`. Xem log hoặc dừng app:

```bash
docker compose logs -f app
docker compose down
```
