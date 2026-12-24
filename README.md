# EduAgent Studio

EduAgent Studio hỗ trợ giáo viên quản lý hồ sơ năng lực học sinh, đánh giá bài làm Toán từ PDF và sinh đề luyện theo những lỗi học sinh mắc. Giáo viên có thể bổ sung học liệu và đề tham khảo để hệ thống truy xuất khi đánh giá hoặc sinh bài.

## Trạng thái dự án

| Chức năng | Trạng thái |
| --- | --- |
| Lớp học và hồ sơ học sinh | Có giao diện tạo lớp, quản lý hồ sơ và cập nhật mức năng lực. |
| Học liệu và kho đề tham khảo | Có giao diện tải PDF, theo dõi lập chỉ mục và lập chỉ mục lại. |
| Đánh giá bài làm | Có luồng đọc đề và bài làm, chấm từng câu, giải thích lỗi và đề xuất bài luyện. |
| Sinh bài luyện | Có trên giao diện kết quả đánh giá. Số câu và dạng bài do giáo viên chọn. |
| Kiểm định và duyệt đề luyện | Backend có API kiểm định, đề xuất sửa, sinh lại các câu được chọn và duyệt phiên bản. Giao diện duyệt đang chờ tích hợp. |
| Dashboard theo dõi tiến độ | Chưa triển khai. |
| Chấm theo đáp án giáo viên cung cấp | Chưa triển khai. Bản hiện tại để model đánh giá dựa trên đề, bài làm và ngữ cảnh được cung cấp. |

## Chạy dự án

### 1. Chuẩn bị cấu hình

Tạo file cấu hình ở thư mục gốc. Các lệnh trong README dùng PowerShell.

```powershell
Copy-Item .env.example .env
```

Chỉ chạy lệnh sao chép nếu bạn chưa có `.env`. Điền các nhóm biến sau:

| Nhóm | Biến cần điền | Dùng để |
| --- | --- | --- |
| Gemini | `GEMINI_API_KEY` | Đọc, chấm, sinh bài và tạo embedding. |
| Supabase PostgreSQL | `SUPABASE_DB_URL` | Kết nối cơ sở dữ liệu qua Session Pooler. |
| Supabase Storage | `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `SUPABASE_STORAGE_BUCKET` | Lưu PDF gốc. Bucket mặc định là `educational-assets`. |
| Qdrant | `QDRANT_URL`, `QDRANT_API_KEY` | Lưu và truy xuất vector. API key cần quyền đọc và ghi. |

Dùng cơ sở dữ liệu đã được khởi tạo schema và dữ liệu năng lực của dự án. Backend cần các bảng lớp học, hồ sơ, học liệu, chỉ mục và view `public.v_student_assessment_context`. Repo hiện chưa có bộ migration đầy đủ để khởi tạo Supabase từ trống. Nếu dựng môi trường mới, lấy schema và dữ liệu seed từ nhóm. Giữ `.env` và các khóa dịch vụ ngoài Git.

Mặc định, các agent dùng `gemini-3.5-flash-lite` qua `ASSESSMENT_MODEL`. RAG dùng `gemini-embedding-2` với vector 1024 chiều. Học liệu và đề tham khảo dùng hai collection Qdrant riêng. Tên mặc định nằm trong [.env.example](.env.example).

### 2. Khởi động với Docker

Cần Docker Desktop ở chế độ Linux containers. Tại thư mục gốc:

```powershell
docker compose up --build -d
docker compose logs -f app
```

Mở [http://localhost:3000](http://localhost:3000). Frontend và API chạy cùng địa chỉ qua Nginx. Kiểm tra tiến trình tại [http://localhost:3000/api/live](http://localhost:3000/api/live) và cấu hình dịch vụ tại [http://localhost:3000/api/health](http://localhost:3000/api/health).

Nếu cổng 3000 đang bận, đặt `$env:APP_PORT = "3001"` trước khi chạy Compose. Sau khi sửa code, chạy lại `docker compose up --build -d`. Dừng bằng `docker compose down`. Thư mục `output/` và cache model được gắn ra máy host.

<details>
<summary>Chạy local để phát triển</summary>

Cài Python 3.11 và Node.js 22. Từ thư mục gốc, mở terminal backend:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --reload --port 8000
```

Mở terminal frontend ở thư mục gốc:

```powershell
cd frontend
npm ci
npm run dev
```

Mở [http://localhost:3000](http://localhost:3000). Frontend local gọi API tại `http://localhost:8000` theo mặc định. Lần đầu lập chỉ mục PDF cần tải model Docling và tokenizer.

</details>

## Thử một lượt từ đầu đến cuối

1. Vào **Lớp học & Hồ sơ HS**, chọn hoặc tạo lớp và hồ sơ học sinh.
2. Nếu muốn thử truy xuất học liệu, tải PDF vào **Học liệu** hoặc **Kho đề tham khảo** và chờ trạng thái sẵn sàng. Kho đề tham khảo được dùng khi sinh bài luyện. Có thể dùng các PDF mẫu trong [archive/demo_data](archive/demo_data).
3. Vào **Đánh giá bài làm**, chọn lớp và học sinh. Tải đề chung hoặc đề riêng, rồi tải bài làm tương ứng. Mỗi PDF tối đa 50 MB và tối đa 20 trang được chọn cho một lượt đánh giá.
4. Chọn học liệu nếu cần. Cấu hình số câu luyện cho từng học sinh theo bốn dạng: trắc nghiệm, điền khuyết, trả lời ngắn và tự luận. Mặc định là 5 câu trắc nghiệm và 3 câu tự luận. Đặt tất cả về 0 nếu chỉ muốn đánh giá.
5. Chạy đánh giá, đối chiếu câu hỏi và bài làm mà model đã đọc, rồi xem kết quả từng câu và đề xuất. Từ kết quả, chọn sinh đề luyện nếu đã cấu hình số câu.

Kết quả đọc PDF, nhận dạng công thức và đánh giá bằng model cần được giáo viên kiểm tra trước khi sử dụng.

## Các luồng xử lý

- **Lập chỉ mục PDF.** Docling chạy cục bộ với RapidOCR tiếng Việt và phân tích bố cục, bảng theo nhóm 5 trang. Backend chia chữ và bảng thành đoạn để tạo embedding qua Gemini, lưu vector vào Qdrant và lưu PDF gốc vào Supabase Storage. Chỉ mục hiện dùng văn bản và bảng.
- **Assessment.** Agent đọc đề và bài làm, ghép nội dung theo từng câu. Nếu có học liệu, backend truy xuất các đoạn liên quan qua RAG. Mỗi câu được chấm độc lập, sau đó agent tổng hợp đề xuất và kế hoạch sinh bài dựa trên kết quả và hồ sơ năng lực.
- **Generator.** Dùng kế hoạch từ Assessment và truy xuất kho đề tham khảo, rồi sinh bài theo từng dạng đã chọn.
- **Evaluator.** API kiểm định đề luyện, đề xuất phạm vi sửa và lưu các phiên bản để giáo viên duyệt. Kết quả kiểm định đề luyện là một phần riêng với chấm bài làm học sinh theo đáp án giáo viên.

## Kết quả, log và benchmark

Kết quả Assessment được lưu theo lượt và học sinh tại `output/assessment/<run_id>/student-01/`. Mở `result.json` để xem kết quả đầy đủ, `assessment.json` để xem dữ liệu chấm và `generation_plan.json` để xem kế hoạch sinh đề khi có. Bật **Debug** trước khi chạy nếu cần đối chiếu ảnh, prompt, bản đọc và phản hồi model. API duyệt đề lưu các phiên bản tại `output/practice-reviews/`. Các file này có thể chứa bài làm và thông tin học sinh.

Theo dõi log bằng `docker compose logs -f app` hoặc terminal backend:

| Muốn đo | Tìm trong log |
| --- | --- |
| Thời gian nhận request | `http.end` |
| Thời gian lập chỉ mục | `ingestion.total`, `parser.total`, `embedding.request`, `ingestion.qdrant.upsert` |
| Thời gian chờ hạn mức | `embedding.rate_limit.wait`, `llm.rate_limit.wait` |
| Thời gian chấm và sinh bài | `assessment.total.end`, `generator.total.end` |

Để so tốc độ tải học liệu, đo từ lúc bấm tải đến lúc tài liệu sẵn sàng. Dùng log để tách riêng thời gian đọc PDF, embedding và ghi kho. Nếu chỉ benchmark OCR hoặc parser, dùng cùng PDF và đo tới đầu ra của parser trước embedding. Ghi riêng lượt đầu nạp model và các lượt đã có cache trong tiến trình.

Chạy toàn bộ kiểm thử backend từ thư mục gốc:

```powershell
$env:PYTHONPATH = "backend"
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
```

Bộ test kiểm tra luồng xử lý và cấu trúc dữ liệu với các dịch vụ giả lập. Chất lượng OCR và chấm bài cần đo riêng trên PDF thực tế.

## Cấu trúc repo

| Đường dẫn | Nội dung |
| --- | --- |
| [frontend/](frontend/) | Giao diện Next.js. |
| [backend/app/](backend/app/) | API FastAPI, các agent, xử lý PDF và RAG. |
| [backend/tests/](backend/tests/) | Kiểm thử backend. |
| [archive/](archive/) | Tài liệu thiết kế, dữ liệu và PDF mẫu. |

<details>
<summary>Chuyển chỉ mục cũ sang Gemini</summary>

Dùng collection đích riêng và cấu hình các biến `QDRANT_*_COLLECTION` trong `.env`. Công cụ chuyển đổi dùng lại node chữ đã lưu để tạo embedding mới. Chạy lần lượt từ thư mục gốc:

```powershell
$env:PYTHONPATH = "backend"
.\.venv\Scripts\python.exe -m app.reembed
.\.venv\Scripts\python.exe -m app.reembed --stage --manifest output/assessment/reembedding/gemini.json
.\.venv\Scripts\python.exe -m app.reembed --publish output/assessment/reembedding/gemini.json
```

Lệnh đầu xem kế hoạch. Staging tạo chỉ mục đích và lưu checkpoint. Publish cập nhật trạng thái chỉ mục trong PostgreSQL sau khi kiểm tra dữ liệu đã staging. Khởi động lại ứng dụng để nhận cấu hình mới.

</details>
