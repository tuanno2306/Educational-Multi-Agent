import { completionLabel, correctnessLabel, recommendLabel, severityLabel } from "@/lib/grading";
import type { AssessmentData } from "@/lib/types";
import { MathMarkdown } from "./MathMarkdown";

export function AssessmentResult({ data, nameOf = String }: { data: AssessmentData; nameOf?: (id: string) => string }) {
  return <div className="space-y-4">
    {data.questions.length === 0 && <p className="text-sm">Agent chấm chưa trả kết quả theo câu.</p>}
    {data.questions.map((q, index) => <div key={`${q.question_id}-${index}`} className="rounded-lg border p-3">
      <strong>{nameOf(q.question_id)}</strong><p className="text-xs text-slate-500">{correctnessLabel(q.performance.correctness)} · {completionLabel(q.performance.completion)}</p>
      {q.errors.length === 0 && <p className="mt-2 text-sm">Không ghi nhận lỗi có bằng chứng.</p>}
      {q.errors.map((e, i) => <div key={i} className="mt-3 border-l-2 border-amber-300 pl-3 text-sm">
        <strong>{e.error_type}</strong><span className="ml-2 text-xs text-slate-500">{severityLabel(e.severity)}</span>
        <MathMarkdown content={e.description} /><p className="font-medium">Bằng chứng:</p><MathMarkdown content={e.evidence} />
        {e.possible_cause && <p className="text-slate-500">Giả thuyết: {e.possible_cause}</p>}
      </div>)}
    </div>)}
    <h4 className="font-semibold">Đề xuất phân hóa bài tập</h4>
    {data.recommendations.length === 0 && <p className="text-sm">Chưa có căn cứ đề xuất điều chỉnh.</p>}
    {data.recommendations.map((r, i) => <div key={i} className="rounded-lg bg-blue-50 p-3 text-sm">
      <strong>{recommendLabel(r.recommend_type)} · {r.target_question_ids.map(nameOf).join(", ")}</strong>
      <MathMarkdown content={r.reason} /><MathMarkdown content={r.recommendation} />
    </div>)}
    <details><summary className="cursor-pointer text-sm">Xem JSON v0.6</summary><pre className="overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify(data, null, 2)}</pre></details>
  </div>;
}
