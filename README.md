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
- Kho đề tham khảo tự tạo collection riêng `reference_exams` khi tải PDF đầu tiên. Có thể đổi tên qua `QDRANT_REFERENCE_EXAMS_COLLECTION`. Bộ đề đã lập chỉ mục vào kho học liệu trước đây có nút **Lập chỉ mục lại** để chuyển sang kho riêng.
- Học liệu chỉ nhận PDF. Docling chạy OCR tiếng Việt và phân tích bố cục, tạo các node chữ, hình, bảng và công thức phát hiện được; ảnh crop và PDF gốc nằm trên Supabase Storage. Text và ảnh crop được gửi đến NVIDIA tạo embedding rồi lưu vector và metadata vào Qdrant. Khi cài/chạy lần đầu cần Internet để tải model Docling/OCR và tokenizer; xử lý sách dài có thể lâu.
- OCR, nhận diện hình/bảng và các liên kết lân cận có thể sai hoặc thiếu. Phải kiểm thử trên dữ liệu thực tế, nhất là công thức và hình học. Node hình lân cận là ứng viên dựa trên vị trí, không phải quan hệ ngữ nghĩa đã được xác nhận.
- Kho dataset cho Generator chưa nằm trong luồng giao diện hiện tại.

## Assessment demo

Chọn lớp, học sinh, đề chung hoặc đề riêng và file bài làm từng học sinh. Nếu chọn học liệu, model tách đề thành câu; hệ thống tìm tối đa 10 node ban đầu cho từng câu, gộp và mở rộng bằng metadata. Kết quả đánh giá cho xem bản tách đề để đối chiếu; tham chiếu chưa xác định được hiển thị cảnh báo. Tệp đề và bài làm được xử lý trong lượt hiện tại, không lưu lịch sử.

Đề và bài làm chỉ nhận PDF, tối đa 20 trang được chọn và 50 MB mỗi tệp. Chọn khoảng trang cho PDF dài hơn. Model có thể đọc sai nội dung hoặc bỏ sót tham chiếu, giáo viên cần kiểm tra.

## Assessment baseline V3-A

Endpoint demo `/api/assessment/run` hiện dùng baseline một lượt phân tích, không few-shot,
critic hoặc SymPy. Đề PDF được tách câu trước (một lượt gọi riêng, tái sử dụng cho đề chung),
sau đó mỗi học sinh có một lượt assessment với temperature 0 và structured output v0.6.
Bảy nhãn lỗi tiếng Việt theo `archive/assessment_output_v0.6.md`; performance/severity
vẫn là rubric pilot. Bước tách câu có tối đa hai lần thử như trước; baseline không tự
retry/review. Nếu output sai schema/ID hoặc bị cắt, học sinh đó được trả lỗi.

Chọn lớp, đề và bài làm tại trang Assessment; nhập điểm/nhận xét giáo viên nếu có.
Kết quả hiển thị từng câu, bằng chứng, giả thuyết nguyên nhân, đề xuất và JSON gốc.
API giữ `result` dạng chuỗi và bổ sung `assessment`, `variant`, `usage`, `latency_seconds`
cho kết quả thành công. `usage` và latency chỉ tính lượt assessment, chưa gồm tách đề/RAG.
`test_id` có thể gửi qua config, nếu thiếu được tạo cho lượt chạy; `student_id` lấy từ
hồ sơ. Câu dùng ID chuẩn hóa q1, q2,... từ bước tách đề, cần đối chiếu với PDF gốc.
Điểm năng lực trong profile không phải điểm của bài kiểm tra hiện tại.

Kiểm thử baseline offline (API giả lập, không đo chất lượng model):

```powershell
$env:PYTHONPATH = "backend"
python -m unittest discover -s backend/tests -p test_assessment_baseline.py -v
```

Chưa có benchmark thực nghiệm hoặc kết luận chất lượng. Validator chỉ kiểm tra cấu trúc,
phủ đủ ID và tham chiếu; không xác minh tính đúng toán học hay tính xác thực của evidence.
Kết quả tự lưu cục bộ theo mô tả bên dưới. Chưa có bộ điều tiết RPM toàn cục.

### Xem input/output khi debug

Bật checkbox **Debug** trên trang Assessment trước khi chạy. Mỗi kết quả có phần
debug hiển thị prompt/context và ảnh thực tế gửi vào lượt assessment, bản model đọc
lại câu hỏi, phương án trắc nghiệm, lựa chọn/đáp án/lời giải học sinh và output gốc.
Bản đọc là báo cáo của model, có thể sai; không phải nhật ký suy nghĩ nội bộ.
Debug dùng cùng một lượt assessment nhưng thêm token và có thể làm output chạm giới hạn.
Kết quả ghi variant `v3-a-debug`; không trộn với baseline thường khi benchmark.
JSON v0.6 vẫn nằm riêng trong `assessment`. Request debug không chứa header/API key,
không ghi debug vào log hoặc database; dữ liệu debug được lưu cục bộ khi bật chế độ này.
Nếu JSON không hợp lệ hoặc bị cắt, mở output gốc trong phần debug để kiểm tra.

### Folder kết quả

Sau mỗi học sinh, backend tự lưu vào `output/assessment/<run_id>/student-01/`
(student-02,... cho học sinh tiếp theo). UI hiện đường dẫn tuyệt đối hoặc thông báo
nếu không lưu được. Mỗi lần chạy có run_id riêng; không ghi đè kết quả trước.

- `assessment.json`: output v0.6 khi đánh giá thành công.
- `result.json`: kết quả đầy đủ, gồm token, thời gian nếu có và lỗi nếu lượt gọi thất bại.
- `metadata.json`: thời điểm UTC, model/settings, ID và cấu hình lượt chạy.
- Khi bật Debug: thêm `input.json`, `readback.json`, `raw_output.txt` khi có dữ liệu.
- Ảnh debug lưu thành `input-image-001.jpg`,...; đường dẫn trong input.json tham chiếu
  các ảnh này thay cho chuỗi base64. Payload trong UI vẫn giữ ảnh gốc.

Folder này được Git ignore vì chứa bài làm và thông tin học sinh. Các lượt đã hoàn tất
trước khi thêm tính năng không được lưu lại. Lỗi đọc/tách đề xảy ra trước assessment
chưa tạo artifact học sinh; kết quả assessment đã hoàn tất được lưu từng học sinh.
