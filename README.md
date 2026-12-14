# EduAgent Studio

## Chạy dự án

Tại thư mục gốc, cài thư viện backend rồi chạy API:

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
cd backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

Mở terminal thứ hai:

```powershell
cd frontend
npm install
npm run dev
```

Truy cập `http://localhost:3000`. Backend đọc `.env` tại thư mục gốc; bắt đầu từ `.env.example` nếu cần.

## Supabase và Qdrant

- Chạy migration `backend/migrations/002_assessment_and_retrieval.sql` trong Supabase SQL Editor nếu project chưa có hai bảng mới.
- Tạo cluster Qdrant Cloud, tạo database API key có quyền đọc/ghi cho cluster. Đặt `QDRANT_URL` và `QDRANT_API_KEY` trong `.env`; không chia sẻ API key. Khởi động lại backend.
- Khi lưu học liệu, hệ thống tự tạo collection `learning_materials` nếu cần và tự lập chỉ mục. Học liệu sẽ hiển thị trạng thái xử lý trên giao diện. Model embedding có thể cấu hình qua `.env`.
- Học liệu chỉ nhận PDF. Hệ thống render từng trang và gửi ảnh trang đến NVIDIA để tạo embedding, kể cả PDF scan; Qdrant lưu vector và metadata tham chiếu, còn file PDF gốc nằm trên Supabase Storage. Khi đánh giá, những trang phù hợp được render lại và gửi cho model. Chưa có OCR hoặc kiểm định độ chính xác nội dung.
- Kho dataset cho Generator chưa nằm trong luồng giao diện hiện tại.

## Assessment demo

Chọn lớp, học sinh, đề chung hoặc đề riêng và file bài làm từng học sinh. Chọn học liệu đã index nếu muốn dùng RAG; hệ thống tìm theo đề kiểm tra và có thể nhận thêm chủ đề tùy chọn từ giáo viên. Tệp đề và bài làm được gửi trực tiếp đến backend, xử lý trong lượt hiện tại; kết quả demo không được lưu thành lịch sử. Model có thể mắc lỗi, giáo viên cần kiểm tra nhận xét.

PDF dùng trong đề/bài làm tối đa 20 trang mỗi tệp mỗi lượt. Chọn khoảng trang cho PDF dài hơn. Hệ thống hỗ trợ PDF, DOCX, ảnh PNG/JPG/WEBP, TXT và Markdown; giới hạn 50 MB mỗi tệp.
