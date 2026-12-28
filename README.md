# EduAgent Studio

EduAgent Studio là ứng dụng hỗ trợ giáo viên đánh giá bài làm môn Toán và tạo bài luyện theo nhu cầu của từng học sinh. Giáo viên quản lý lớp và hồ sơ năng lực, tải đề kiểm tra cùng bài làm PDF, rồi xem kết quả theo từng câu: học sinh đã làm gì, sai ở đâu và nên luyện thêm phần nào.

Từ kết quả đánh giá, hệ thống lập kế hoạch và sinh bài luyện theo dạng câu, số lượng và mức hỗ trợ phù hợp. Giáo viên có thể tải sách giáo khoa, học liệu và đề mẫu để hệ thống tìm nội dung tham khảo khi đánh giá hoặc sinh bài.

**Trạng thái hiện tại:** Đã triển khai đánh giá bài làm, chấm theo PDF đáp án giáo viên, sinh đề luyện, kiểm định và duyệt đề luyện. Dashboard theo dõi tiến độ chưa được triển khai.

## Cấu trúc thư mục

```text
.
├── frontend/
│   └── src/
│       ├── app/
│       │   ├── page.tsx                 # Lớp học và hồ sơ học sinh
│       │   ├── assessment/page.tsx      # Đánh giá bài làm
│       │   ├── materials/page.tsx       # Thư viện học liệu
│       │   └── reference-exams/page.tsx # Kho đề tham khảo
│       ├── components/                  # Kết quả, Debug và sinh bài luyện
│       └── lib/                         # API client, kiểu dữ liệu và tiện ích
├── backend/
│   ├── app/
│   │   ├── main.py                      # Điểm vào FastAPI
│   │   ├── routers/                     # Các endpoint HTTP
│   │   ├── agents/                      # Đọc, chấm, sinh và kiểm định bài
│   │   ├── material_jobs.py             # Điều phối lập chỉ mục khi tải PDF
│   │   ├── document_layout.py           # Docling, OCR và chia đoạn
│   │   ├── embeddings.py                # Tạo embedding và quản lý hạn mức
│   │   ├── assessment_results.py        # Lưu kết quả đánh giá
│   │   └── practice_reviews.py          # Lưu phiên và phiên bản đề luyện
│   ├── tests/                           # Kiểm thử backend
│   └── requirements.txt
├── archive/
│   └── demo_data/                       # PDF SGK, đề và bài làm mẫu
├── docker/                              # Nginx, khởi động và health check
├── output/                              # Kết quả tạo khi chạy, ngoài Git
├── ability_tree.json                   # Dữ liệu cây năng lực
├── .env.example                        # Mẫu cấu hình môi trường
├── compose.yaml
└── Dockerfile
```

## Chạy cả frontend và backend bằng một container

Cần Docker Desktop chạy Linux containers và file `.env` tại thư mục gốc đã điền
các key/kết nối hiện có. Tại thư mục gốc:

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

## Chạy dự án

Tại thư mục gốc, cài thư viện backend rồi chạy API:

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

Truy cập `http://localhost:3000`. Backend đọc `.env` tại thư mục gốc.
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

- **Supabase:** Dùng cơ sở dữ liệu đã có schema và dữ liệu năng lực của dự án. Nếu cài mới, lấy schema và dữ liệu mẫu của project. Cấu hình bucket để lưu PDF gốc.
- **Qdrant:** Điền URL và API key có quyền đọc, ghi vào `.env`. Học liệu và kho đề tham khảo được lập chỉ mục riêng. Xem tên collection và các biến kết nối trong [.env.example](.env.example).

## Đánh giá bài làm và sinh đề luyện

1. Mở **Lớp học & Hồ sơ HS** để chọn hoặc tạo lớp và hồ sơ học sinh.
2. Nếu muốn dùng tài liệu tham khảo, tải sách hoặc tài liệu PDF lên **Học liệu**. Tải đề mẫu lên **Kho đề tham khảo** để dùng khi sinh bài luyện. Chờ tài liệu lập chỉ mục xong. Có thể thử với các tệp trong [archive/demo_data](archive/demo_data).
3. Mở **Đánh giá bài làm**, chọn học sinh và tải đề chung hoặc đề riêng cùng bài làm tương ứng. Mỗi tệp PDF tối đa 50 MB. Với tệp dài, chọn tối đa 20 trang cần đọc.
4. **Chọn cách chấm.** Để dùng đáp án của giáo viên, bật **Chấm theo đáp án giáo viên** và tải PDF bảng đáp án, lời giải hoặc hướng dẫn chấm. Tải một PDF đáp án cho đề chung, hoặc PDF tương ứng cho từng học sinh nếu dùng đề riêng. Để hệ thống tự đánh giá dựa trên đề và bài làm, bỏ chọn mục này.
5. Chọn học liệu nếu cần và đặt số câu luyện cho từng học sinh. Có bốn dạng bài gồm trắc nghiệm, điền khuyết, trả lời ngắn và tự luận. Mặc định mỗi đề luyện có 5 câu trắc nghiệm và 3 câu tự luận. Đặt tất cả về 0 nếu chỉ muốn đánh giá.
6. **Chạy đánh giá.** Xem nhận xét, lỗi và đề xuất theo từng câu, rồi đối chiếu bản đọc với PDF gốc, nhất là chữ viết tay và công thức. Khi có đáp án giáo viên, AI dùng đáp án hoặc hướng dẫn chấm tương ứng với từng câu, từng ý. Nếu phần đáp án thiếu hoặc chưa rõ đến mức không đủ căn cứ, kết quả câu đó được đánh dấu chưa xác định.
7. Chọn **Sinh đề luyện** ở kết quả của học sinh để tạo bài tập theo kế hoạch đã lập.
8. Trong phiên duyệt đề luyện, chọn **Đánh giá đề**. Nếu cần chỉnh sửa, nhập yêu cầu, xem các câu được đề xuất sửa rồi xác nhận sinh lại. Khi đã kiểm tra, chọn **Duyệt bản đề này**.

## Xem lại kết quả

Kết quả đánh giá được lưu cục bộ tại `output/assessment/<run_id>/student-01/`. Các học sinh tiếp theo có thư mục `student-02/`, `student-03/` và tương tự.

| Tệp | Nội dung |
| --- | --- |
| `result.json` | Kết quả đầy đủ hoặc thông báo lỗi của lượt đánh giá. |
| `assessment.json` | Kết quả chấm theo từng câu khi đánh giá thành công. |
| `generation_plan.json` | Kế hoạch sinh bài luyện khi có dữ liệu. |

Nếu cần kiểm tra hệ thống đã đọc gì, bật **Debug** trước khi chạy đánh giá. Giao diện cho xem dữ liệu gửi vào model và kết quả model trả về. Thư mục kết quả có chứa bài làm và thông tin học sinh.
