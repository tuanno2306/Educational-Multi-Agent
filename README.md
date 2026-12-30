# EduAgent Studio

## Phân công công việc

| Họ và tên | MSV | Công việc phụ trách/tham gia triển khai | Tỉ lệ |
| --- | --- | --- | ---: |
| Nguyễn Danh Đạt | 24022285 | Xây dựng nhóm agents Assesment, agent Generator và quy trình RAG. | 25% |
| Vũ Hoàng Dũng | 24022303 | Xây dựng nhóm agents Assesment và quy trình RAG. | 25% |
| Phan Anh Đức | 24022297 | Xây dựng nhóm agents Assesment, agent Evaluator và vòng lặp tạo lại đề từ phản hồi giáo viên. | 25% |
| Trần Công Tuấn | 24022485 | Phát triển khung ứng dụng và giao diện quản lý lớp. Thiết kế biểu đồ hồ sơ năng lực của học sinh. Xây dựng agent đề xuất cập nhật hồ sơ năng lực học sinh. | 25% |

## Chạy trên Window

Yêu cầu Docker Engine hoặc Docker Desktop. Database và tài khoản quản trị đã được chuẩn bị sẵn.

Nếu chưa có `.env`, tạo từ file mẫu:

```powershell
Copy-Item .env.example .env
```

Trong `.env`, đặt cần đặt các biến sau:

- `GEMINI_API_KEY` cho các chức năng AI.
- `SUPABASE_DB_URL` để kết nối tới database, `SUPABASE_URL` và `SUPABASE_SECRET_KEY` để lưu tệp.
- `QDRANT_URL` và `QDRANT_API_KEY` cho tìm kiếm vector.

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

Tại thư mục gốc của project, tạo `.env` từ file mẫu nếu chưa có:

```bash
cp -n .env.example .env
```

Trong `.env`, đặt cần đặt các biến sau:

- `GEMINI_API_KEY` cho các chức năng AI.
- `SUPABASE_DB_URL` để kết nối tới database, `SUPABASE_URL` và `SUPABASE_SECRET_KEY` để lưu tệp.
- `QDRANT_URL` và `QDRANT_API_KEY` cho tìm kiếm vector.

Sau đó khởi động app:

```bash
docker compose up --build -d
```

Mở `http://localhost:3000`. Xem log hoặc dừng app:

```bash
docker compose logs -f app
docker compose down
```
