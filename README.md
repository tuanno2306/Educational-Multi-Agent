# EduAgent Studio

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
địa chỉ qua Nginx. Cổng backend 8000 chỉ dùng nội bộ container. Proxy hỗ trợ lượt
đánh giá dài và tổng upload tối đa 3100 MB; backend vẫn kiểm tra giới hạn 50 MB/tệp.
Một service thoát thì container dừng các service còn lại; Compose khởi động lại.

Docker chạy Docling trực tiếp với OCR RapidOCR như trước, dùng PyTorch CPU.
Gemini ở nhánh RAG chỉ tạo embedding. Model layout/table được cache trong
`./.cache/huggingface`; tokenizer đóng sẵn trong image. Kết quả
Assessment ghi vào `./output` trên máy qua bind mount. `.env`, PDF, output và
`node_modules` cục bộ được loại khỏi build context; key chỉ được truyền lúc chạy.

Nếu cổng 3000 đang được dùng, đặt `$env:APP_PORT="3001"` trước lệnh Compose để mở
`http://localhost:3001`. Dừng ứng dụng bằng `docker compose down`; output và cache
vẫn được giữ. Sau khi sửa code, chạy lại `docker compose up --build -d`.

## Log thời gian và theo dõi lượt chạy

Thống kê thời gian theo batch cho Assessment, Generator, Evaluator, đề xuất sửa
và xử lý PDF được ghi vào log và file kết quả để tổng hợp làm slide.
Số liệu do code đo, không do LLM ước lượng.
Mỗi bước chỉ giữ batch đầu tiên đủ kích thước; nếu không đủ một batch thì giữ
batch đầu với số phần tử thực tế. Với request chạy song song, dùng **max** thời
gian xử lý từng request của batch đó, không cộng các request hay các batch sau.
Loại thời gian chờ quota/cooldown, sleep retry, hàng đợi semaphore và HTTP attempt
bị lỗi trước khi thử lại. Ví dụ 5 request mỗi request xử lý 10 giây, phải chia
thành nhiều đợt quota mất 150 giây thực tế, thì báo cáo ghi **10 giây/batch 5 request**.
Đây là số đo xử lý đã loại chờ, không phải độ trễ người dùng phải đợi cả lượt.

API trả `processing_timings` riêng, không đưa trường này vào schema gửi LLM.
Assessment lưu thêm `output/assessment/<run_id>/processing_timings.json`;
đề sinh/sửa và báo cáo Evaluator giữ số liệu theo từng phiên bản trong phiên duyệt.
Log `processing.timings` chứa một báo cáo cho mỗi thao tác.
Các `latency_seconds` và log tổng thời gian cũ vẫn là dữ liệu chẩn đoán wall-clock,
không dùng làm thống kê xử lý/batch và không được cộng vào báo cáo này.

Backend ghi log ra console, mặc định `LOG_LEVEL=INFO`. Docker xem bằng
`docker compose logs -f app`. Log có timestamp và `request_id`, `run_id`,
`profile_id`, `question_id` hoặc `question_type` khi đang xử lý phần tương ứng.
Generator gửi kèm mã lượt Assessment và học sinh để nối hai luồng trong log.
Header `X-Request-ID` trên response dùng để đối chiếu request với log backend.

Access log Nginx (gồm healthcheck và polling GET) ghi riêng vào
`output/logs/access.log`, không in các request thành công ra console.
Console giữ log xử lý backend và lỗi proxy HTTP 4xx/5xx. Theo dõi riêng:

```powershell
docker compose logs -f app
Get-Content .\output\logs\access.log -Tail 50 -Wait
```

- `http.end`: toàn thời gian request, gồm nhận upload và trả đầy đủ response.
- `assessment.total.end`: cả lượt nhiều học sinh, gồm chuẩn bị PDF, RAG, LLM và lưu artifact; có số học sinh thành công/thất bại.
- `assessment.student.total.end`: tổng từng học sinh; `assessment.reader.total`, `assessment.grade_and_plan.total`, `assessment.artifacts.save`: thời gian từng phần.
- `batch.item`: thời gian chờ semaphore (`queue_seconds`) và xử lý mỗi câu/dạng; `batch.end`: thời gian thực toàn batch, không cộng dồn thời gian các request chạy song song.
- `llm.request`: schema, model, thinking, giới hạn token, số ảnh/ký tự input; khi kết thúc có finish reason, token input/output/reasoning/cache, số ký tự output và thời gian. Lỗi có loại lỗi và HTTP status nếu có; lỗi schema có đường dẫn field.
- `rag.search`, `embedding.request`, `qdrant.response`: số query, tài liệu, top-k, số node mỗi query và thời gian batch/API. `rag.expand.document`/`rag.expand.scroll` cho biết trang đang mở rộng, node thêm, còn phân trang hay không và thời gian.
- `generator.total.end`: tổng RAG và sinh các dạng, số câu yêu cầu/kết quả, trạng thái đủ đề và cảnh báo.
- `ingestion.total`, `parser.total`, `parser.output`, `ingestion.embedding.dequeued`, `ingestion.storage`, `ingestion.qdrant.upsert`, `ingestion.database.publish`: thời gian chờ parser/embedding, số trang/node và các bước lưu kho. `parser.docling.batch` ghi thời gian từng nhóm trang OCR/layout; UI hiển thị khoảng trang đang xử lý và số trang đã xong. `embedding.rate_limit.wait` ghi thời gian chờ hạn mức.

Các dòng `.start`/`.end` cho thấy bước đang chờ và bước hoàn tất, với `seconds` là
giây thực tế. Lỗi/hủy vẫn có dòng kết thúc. Đặt `LOG_LEVEL=DEBUG` nếu cần cả các GET
ngắn như polling. Log không in nội dung bài làm, prompt, ảnh base64 hay API key;
input/output đầy đủ vẫn nằm trong artifact Debug khi bật trên UI.

Các agent dùng Gemini `generateContent` online, tối đa 5 request chấm câu hoặc
sinh dạng bài đồng thời, cấu hình qua `ASSESSMENT_CONCURRENCY` và
`GENERATOR_CONCURRENCY`. Không dùng Batch API dạng job chờ. Agent đọc hai PDF
và agent tổng hợp đề xuất/lập kế hoạch dùng thinking LOW; chấm câu và sinh bài
dùng MEDIUM. Mỗi lượt tối đa 32768 token đầu ra, gồm cả thinking.
Log `llm.attempt` và Debug ghi thời gian, trạng thái và chi tiết lỗi của API.
HTTP 503 tạm thời được thử lại tối đa 2 lần, chờ 2 rồi 5 giây; nếu có
`Retry-After` thì dùng thời gian đó, tối đa 30 giây mỗi lượt. Hủy thao tác hủy
cả thời gian chờ. Với 429 xác định là quota request/phút, đọc `RetryInfo` và
`Retry-After`, đặt cooldown chung cho mọi agent rồi thử lại. Không có thời gian
reset thì chờ 70 giây, lần kế tiếp tăng gấp đôi. Mỗi call tối đa 3 lần gửi,
kể cả retry 503; quota ngày/giá trị 0/429 không rõ loại không tự gọi lại.
Lỗi schema, 400 và timeout không tự gọi lại. Không tự chuyển model khi lỗi.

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
Đặt `GEMINI_API_KEY` cho agent đọc bài, chấm bài, tổng hợp đề xuất và sinh bài luyện.
Model sinh mặc định là `gemini-3.5-flash-lite`, cấu hình bằng `ASSESSMENT_MODEL`.
`GEMINI_BASE_URL` mặc định là `https://generativelanguage.googleapis.com/v1beta`.
Embedding dùng `gemini-embedding-2` qua `batchEmbedContents` online, dùng chung
`GEMINI_API_KEY`, trả một vector 1024 chiều riêng cho mỗi đoạn. Query có prefix
`task: search result | query: `; tài liệu có prefix `title: none | text: `.
Vector được chuẩn hóa L2 trước khi gửi Qdrant. `EMBEDDING_BATCH_SIZE=40`;
`EMBEDDING_ITEMS_PER_MINUTE=100` phù hợp hạn mức key hiện tại, tính theo từng đoạn
trong batch. Client chờ theo cửa sổ hạn mức và tôn trọng RetryInfo khi gặp 429.
Cả indexing và truy vấn RAG dùng chung bộ đếm theo từng node, gồm cả các lần retry.
Nếu batch tiếp theo vượt 100 node, client sleep đến khi lượt cũ ra khỏi cửa sổ
61 giây (đệm 1 giây), rồi mới gọi API. Cấu hình chỉ cho phép tối đa 40 node/batch
và 100 node/phút, không cho tắt bộ đếm.

PDF được parse local bằng Docling, OCR RapidOCR `lang=["vi"]`, layout và bảng
xử lý từng nhóm 5 trang như trước. UI cập nhật khoảng trang hiện tại (ví dụ
`6–10/70`) và số trang đã xong. Không dùng OpenDataLoader/hybrid hay Gemini OCR.
Tắt tạo ảnh trang/crop; chỉ text/bảng được chunk và đưa vào embedding.

## Supabase và Qdrant

- Chạy migration `backend/migrations/002_assessment_and_retrieval.sql` trong Supabase SQL Editor nếu project chưa có hai bảng mới.
- Tạo cluster Qdrant Cloud, tạo database API key có quyền đọc/ghi cho cluster. Đặt `QDRANT_URL` và `QDRANT_API_KEY` trong `.env`; không chia sẻ API key. Khởi động lại backend.
- Học liệu dùng collection `learning_materials_gemini`; kho đề tham khảo dùng collection riêng `reference_exams_gemini`. Kho dataset riêng là `question_dataset_gemini`. Có thể đổi tên qua các biến `QDRANT_*_COLLECTION`.
- Học liệu chỉ nhận PDF. Docling tắt `generate_picture_images` và `generate_page_images`. Bỏ mọi phần tử ảnh; giữ text, danh sách lồng nhau, công thức dạng chữ và bảng. Chunk theo trang/thứ tự đọc, tối đa 512 token, overlap 64, giữ bbox và liên kết trước/sau. Chỉ text/table_text/manual_text được embed và lưu Qdrant. Supabase chỉ nhận PDF gốc, không tạo crop hay node ảnh.
- OCR và việc trích công thức/bảng có thể sai hoặc thiếu; kiểm thử bằng dữ liệu thực tế, nhất là toán học và trang scan.
- Kho dataset cho Generator chưa nằm trong luồng giao diện hiện tại.

### Chuyển kho cũ sang Gemini, bỏ ảnh

Đặt các tên collection Gemini mới trong `.env` trước khi chạy; backend cũ đang chạy
vẫn giữ cấu hình cũ đến khi khởi động lại. Không dùng chung collection/vector của
hai model, kể cả khi cùng số chiều. Script sau đọc node đã parse từ Qdrant, giữ
ID/metadata của text và tạo vector mới, bỏ node ảnh và liên kết tới ảnh. Text OCR
đã có của PDF scan được dùng lại; không cần OCR lại sách khi chuyển kho.

```powershell
$env:PYTHONPATH = "backend"
python -m app.reembed
python -m app.reembed --stage --manifest output/assessment/reembedding/gemini.json
python -m app.reembed --publish output/assessment/reembedding/gemini.json
```

Lệnh đầu chỉ đọc kế hoạch. Staging kiểm tra số node/vector ở collection mới;
chưa cập nhật PostgreSQL. Publish chỉ đổi `document_indexes` khi tất cả tài liệu
đã staging xong và chưa bị thay đổi trong thời gian đó, trong cùng một transaction.
Script lưu checkpoint sau mỗi batch embedding để tiếp tục khi gặp gián đoạn.
Sau đó khởi động lại backend/container để nhận cấu hình Gemini. Collection nguồn
được giữ để đối chiếu; đường dẫn archive được ghi vào metadata để nút xóa tài liệu
vẫn dọn cả vector hiện tại và vector cũ của tài liệu đó. Manifest không chứa API key.

Để dọn ảnh crop cũ sau khi đã chuyển text và triển khai code mới:

```powershell
python -m app.rag_image_cleanup --manifest output/assessment/parser-migration/image-cleanup.json
python -m app.rag_image_cleanup --apply output/assessment/parser-migration/image-cleanup.json
```

Lệnh đầu chỉ kiểm kê. Lệnh apply xóa node ảnh trong các collection RAG và xóa đúng
object ảnh trong bucket qua Storage API, sau đó kiểm tra ảnh còn lại bằng 0 và
PDF gốc còn đủ. Không xóa ảnh nằm bên trong PDF; không ảnh hưởng ảnh đọc đề/bài làm
trong request Assessment hoặc các artifact debug cục bộ.

## Assessment demo

Chọn lớp, học sinh, đề chung hoặc đề riêng và file bài làm từng học sinh. Agent đọc tách câu hỏi và ghép bài làm trong một lượt. Nếu chọn học liệu, hệ thống batch embedding và truy vấn Qdrant, lấy tối đa 5 node ban đầu cho từng câu rồi mở rộng các trang tìm được theo từng tài liệu. Mỗi câu nhận phần học liệu của mình. Kết quả đánh giá cho xem bản tách đề để đối chiếu; tham chiếu chưa xác định được hiển thị cảnh báo. Kết quả được lưu cục bộ theo từng lượt chạy.

Đề và bài làm chỉ nhận PDF, tối đa 20 trang được chọn và 50 MB mỗi tệp. Chọn khoảng trang cho PDF dài hơn. Model có thể đọc sai nội dung hoặc bỏ sót tham chiếu, giáo viên cần kiểm tra.

## Assessment baseline

Endpoint `/api/assessment/run` dùng Gemini với structured output từ schema Pydantic:

1. Một lượt đọc cả PDF đề và PDF bài làm dưới dạng ảnh trang và lớp văn bản PDF, thinking `LOW`. Danh sách câu đã tách được dùng lại với đề chung.
2. Batch RAG cho các câu hỏi, rồi mở rộng bằng toàn bộ node text trên các trang tìm được. Các trang của cùng tài liệu được lấy trong một lượt scroll, phân trang khi cần.
3. Chấm từng câu độc lập, thinking `MEDIUM`, mặc định tối đa 5 câu đồng thời. Context gồm câu đang chấm, bản chép bài làm tương ứng, khối lớp, nhận xét giáo viên nếu có, học liệu đã tìm và các trang đề chứa câu đó hoặc câu được tham chiếu. Hồ sơ năng lực và skill tree được bỏ khỏi lượt chấm. Dữ liệu cũ thiếu số trang vẫn dùng đề đầy đủ.
4. Chính subagent tổng hợp thinking `LOW` nhận kết quả chấm, hồ sơ năng lực và cấu trúc đề giáo viên đã chọn để trả recommendation **và** `generation_plan` trong cùng một request. Kế hoạch gồm mục tiêu, câu sai cần luyện, độ khó mục tiêu/căn cứ và mức hỗ trợ cho từng câu mới. Không thêm một lượt LLM riêng để phân bổ.

Tùy chọn **Chấm theo đáp án giáo viên** nhận thêm PDF đáp án, không yêu cầu bố cục
cố định. Đề chung dùng một PDF đáp án chung; đề riêng có PDF đáp án cho từng đề.
Khi bật, vẫn một lượt đọc nhưng nhận ba PDF để tách q–a1–a2: `questions` là đề,
`readback[].student_answer` là bài làm học sinh, `readback[].reference_answer` là
đáp án/lời giải/hướng dẫn chấm tương ứng. Mỗi lượt chấm dùng prompt riêng để đối chiếu
với đáp án giáo viên. Không bật thì giữ nguyên chế độ tự chấm; schema `assessment`,
recommendation, kế hoạch và luồng Generator/Evaluator không đổi. Debug hiển thị cả a1
và a2; bản chép được lưu trong `readback.json` kể cả khi tắt Debug.
Config thêm `use_answer_key: true`; multipart thêm `shared_answer_key` kèm
`shared_answer_key_pages` trong config với đề chung, hoặc `answer_key_{profile_id}`
kèm `students[].answer_key_pages` với đề riêng. Khoảng trang và giới hạn PDF như đề/bài làm.

Trước Assessment, giáo viên chọn số câu trắc nghiệm, điền khuyết, trả lời ngắn và
tự luận cho **cả đề của từng học sinh**, tổng tối đa 100. Mặc định 5 trắc nghiệm và 3
tự luận cho cả đề. Đặt 0 để bỏ một dạng; tất cả bằng 0 để chỉ đánh giá. Số câu nằm
trong `students[].practice_config`, với các khóa `multiple_choice`, `fill_blank`,
`short_answer`, `written`. Cấu hình được chụp lại cùng kết quả; chỉnh cấu hình cho
lượt tiếp theo không thay đổi kế hoạch đã lập.

Generator đọc danh sách kho đề sẵn sàng một lần rồi batch embedding các query đã
ghép câu sai, mô tả hình, reason và recommendation, tối đa 50 query/request. Qdrant
nhận batch truy vấn, giữ top-k 10 node text riêng cho từng nhóm recommendation.
RAG không dùng giới hạn đồng thời LLM. Sau đó mỗi dạng được chọn có
một request Generator riêng, thinking `MEDIUM`, mặc định tối đa 5 request đồng thời.
Mỗi lượt nhận hồ sơ năng lực, kế hoạch toàn đề/phần của mình và query/node RAG liên
quan. Đầu vào không gửi riêng parsed questions hoặc PDF. Backend dựng schema Pydantic
với số phần tử chính xác cho từng dạng rồi ghép bài với mục kế hoạch theo vị trí.

`learning_profile` dùng điểm và mô tả mức hiện tại từ hồ sơ; tên cây, chuẩn chương
trình và chiến lược phân hóa bổ sung từ `ability_tree.json` khi mã cây khớp. Hồ sơ
này đi vào subagent tổng hợp/lập kế hoạch và Generator. Độ khó là mục tiêu sinh,
chưa được kiểm định. `ASSESSMENT_CONCURRENCY` và `GENERATOR_CONCURRENCY` điều chỉnh
số request đồng thời trong từng lượt chạy, từ 1 đến 16. Các lượt LLM đều có
`max_tokens=32768`. Lượt chấm/dạng sinh lỗi giữ các phần đã hoàn tất và trả cảnh báo.

Assessment giữ schema đánh giá v0.6; kết quả API thêm `practice_config`,
`learning_profile`, `generation_plan` bên cạnh `assessment`. Generator nhận thêm ba
trường này cùng `grade_level` và `groups`; output chuyển sang `sections` theo dạng,
gồm `question_type`, `exercises`, số liệu token/thời gian và `complete` cho cả đề.

Chọn lớp, đề và bài làm tại trang Assessment; nhập điểm/nhận xét giáo viên nếu có.
Kết quả hiển thị từng câu, bằng chứng, giả thuyết nguyên nhân, đề xuất và JSON gốc.
API giữ `result` dạng chuỗi và bổ sung `assessment`, `variant`, `usage`, `latency_seconds`
cho kết quả thành công. `usage` ghi riêng lượt đọc, từng câu chấm và subagent đề xuất;
`latency_seconds` là thời gian thực của các lượt LLM, chưa gồm `retrieval_seconds`.
`test_id` có thể gửi qua config, nếu thiếu được tạo cho lượt chạy; `student_id` lấy từ
hồ sơ. Câu dùng ID chuẩn hóa q1, q2,... từ bước tách đề, cần đối chiếu với PDF gốc.
Điểm năng lực trong profile không phải điểm của bài kiểm tra hiện tại.

Kiểm thử baseline offline (API giả lập, không đo chất lượng model):

```powershell
$env:PYTHONPATH = "backend"
python -m unittest discover -s backend/tests -p test_assessment_baseline.py -v
```

Kiểm thử offline kiểm tra cấu trúc dữ liệu và luồng gọi API. Kết quả từng học sinh tự lưu cục bộ.

### Xem input/output khi debug

Bật checkbox **Debug** trên trang Assessment trước khi chạy. Mỗi kết quả có phần
debug hiển thị prompt/context và ảnh thực tế gửi vào lượt assessment, bản model đọc
lại câu hỏi, phương án trắc nghiệm, lựa chọn/đáp án/lời giải học sinh và output gốc.
Bản đọc là báo cáo của model, có thể sai; không phải nhật ký suy nghĩ nội bộ.
Debug lưu input, output và thời gian của lượt đọc, từng câu chấm và subagent đề xuất.
Metadata ghi model, mức thinking và giới hạn chạy đồng thời.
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
- `generation_plan.json`, `learning_profile.json`: kế hoạch và hồ sơ năng lực đã dùng, lưu cả khi tắt Debug nếu có dữ liệu.
- Khi bật Debug: thêm `reader_input.json`, `question_assessments.json`, `recommendation_agent.json`, `readback.json`, `raw_output.txt` khi có dữ liệu. `input.json` vẫn hỗ trợ artifact từ các phiên bản cũ.
- Ảnh debug lưu thành `input-image-001.jpg`,...; đường dẫn trong các request JSON tham chiếu
  các ảnh này thay cho chuỗi base64. Payload trong UI vẫn giữ ảnh gốc.

Folder này được Git ignore vì chứa bài làm và thông tin học sinh. Các lượt đã hoàn tất
trước khi thêm tính năng không được lưu lại. Lượt lỗi đọc/tách đề vẫn lưu thông báo lỗi
và dữ liệu đã nhận được; kết quả assessment được lưu từng học sinh.

Giới hạn Flash Lite dùng chung mọi agent và retry: tối đa 15 lượt trong cửa sổ
trượt 70 giây (`GEMINI_REQUESTS_PER_WINDOW=15`). Tính từ thời điểm gửi từng request;
chỉ chờ phần thời gian còn thiếu. Log `llm.rate_limit.wait` ghi thời gian chờ,
Debug từng attempt có `rate_limit_wait_seconds`. Vẫn chạy tối đa 5 request song song
trong hạn mức này. Các key cùng model/endpoint trong backend dùng chung bộ đếm
và cooldown. Log `llm.rate_limit.reserved` ghi số slot đã dùng;
`llm.rate_limit.cooldown` ghi thời gian chờ do Google trả về. Nếu phải chờ cả
budget local và cooldown, chỉ chờ tới mốc muộn hơn, không cộng hai lần.
Bộ đếm nằm trong tiến trình backend, mất khi restart và không tính lượt gọi từ
ứng dụng khác. Google tính quota theo project; không thể suy ra quota project
chỉ từ bộ đếm local.
