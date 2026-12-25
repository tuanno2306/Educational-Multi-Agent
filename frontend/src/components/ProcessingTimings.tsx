import type { ProcessingTimingReport } from "@/lib/types";

const labels: Record<string, string> = {
  "assessment.database": "Đọc hồ sơ và danh sách học liệu",
  "assessment.pdf.prepare": "Chuẩn bị PDF",
  "assessment.reader": "Subagent tách đề và đọc bài làm",
  "assessment.questions": "Assessment chấm câu",
  "assessment.recommendation": "Tổng hợp đề xuất và kế hoạch",
  "assessment.artifacts.save": "Lưu kết quả Assessment",
  "embedding.query": "Embedding truy vấn RAG",
  "embedding.passage": "Embedding học liệu",
  "vector.search": "Truy vấn Qdrant",
  "vector.expand": "Mở rộng ngữ cảnh học liệu",
  "vector.metadata": "Đọc metadata Qdrant",
  "vector.upsert": "Lưu vector",
  "reference.documents": "Đọc danh sách kho đề tham khảo",
  "generator.load_assessment_materials": "Đọc học liệu từ Assessment",
  "generator.sections": "Generator sinh bài",
  "evaluator.sections": "Evaluator kiểm định đề",
  "evaluator.paper_structure": "Kiểm tra cấu trúc đề",
  "evaluator.revision_scope": "Subagent xác định phạm vi sửa",
  "index.parse": "Docling phân tích và OCR",
  "index.database.publish": "Lưu metadata học liệu",
  "storage.upload": "Lưu PDF vào Storage",
  "storage.metadata": "Kiểm tra Storage",
};
const units: Record<string, string> = { requests: "request", queries: "truy vấn", nodes: "node", files: "tệp", papers: "đề", pages: "trang", students: "học sinh" };

export function ProcessingTimings({ data, title = "Thời gian xử lý theo batch" }: {
  data?: ProcessingTimingReport | null; title?: string;
}) {
  if (!data?.steps.length) return null;
  return <details className="rounded-lg border border-slate-200 p-3 text-sm">
    <summary className="cursor-pointer font-medium text-slate-700">{title}</summary>
    <p className="mt-2 text-xs leading-5 text-slate-500">
      Lấy batch đầu tiên đủ kích thước; nếu ít hơn một batch thì lấy số phần tử hiện có.
      Với batch song song, lấy thời gian xử lý lâu nhất trong batch.
      Không gồm chờ quota, sleep, chờ lượt hay thời gian các lần gọi lỗi; không cộng các batch nối tiếp.
    </p>
    <div className="mt-3 overflow-x-auto"><table className="w-full text-left">
      <thead className="border-b text-xs text-slate-500"><tr>
        <th className="py-2 pr-3">Bước</th><th className="py-2 pr-3">Thời gian/batch</th><th className="py-2">Cỡ batch</th>
      </tr></thead>
      <tbody>{data.steps.map((row) => <tr key={row.step} className="border-b border-slate-100 last:border-0">
        <td className="py-2 pr-3">{labels[row.step] ?? row.step}</td>
        <td className="whitespace-nowrap py-2 pr-3 tabular-nums">{row.seconds == null ? "Chưa hoàn tất" : `${row.seconds.toLocaleString("vi-VN", { maximumFractionDigits: 3 })} s`}</td>
        <td className="whitespace-nowrap py-2 text-slate-500">{row.batch_items}/{row.batch_capacity} {units[row.unit] ?? row.unit}</td>
      </tr>)}</tbody>
    </table></div>
  </details>;
}
