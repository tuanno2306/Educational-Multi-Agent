import { MathMarkdown } from "./MathMarkdown";

export interface AssessmentData {
  test_id: string;
  student_id: string;
  questions: { question_id: string; performance: { correctness: string; completion: string }; errors: { error_type: string; description: string; evidence: string; possible_cause: string | null; severity: string }[] }[];
  recommendations: { target_question_ids: string[]; recommend_type: string; reason: string; recommendation: string }[];
}

export function AssessmentResult({ data }: { data: AssessmentData }) {
  return <div className="space-y-4">
    {data.questions.map((q) => <div key={q.question_id} className="rounded-lg border p-3">
      <strong>{q.question_id}</strong><p className="text-xs text-slate-500">{q.performance.correctness} · {q.performance.completion}</p>
      {q.errors.length === 0 && <p className="mt-2 text-sm">Không ghi nhận lỗi có bằng chứng.</p>}
      {q.errors.map((e, i) => <div key={i} className="mt-3 border-l-2 border-amber-300 pl-3 text-sm">
        <strong>{e.error_type}</strong><span className="ml-2 text-xs text-slate-500">{e.severity}</span>
        <MathMarkdown content={e.description} /><p className="font-medium">Bằng chứng:</p><MathMarkdown content={e.evidence} />
        {e.possible_cause && <p className="text-slate-500">Giả thuyết: {e.possible_cause}</p>}
      </div>)}
    </div>)}
    <h4 className="font-semibold">Đề xuất phân hóa bài tập</h4>
    {data.recommendations.length === 0 && <p className="text-sm">Chưa có căn cứ đề xuất điều chỉnh.</p>}
    {data.recommendations.map((r, i) => <div key={i} className="rounded-lg bg-blue-50 p-3 text-sm">
      <strong>{r.recommend_type} · {r.target_question_ids.join(", ")}</strong>
      <MathMarkdown content={r.reason} /><MathMarkdown content={r.recommendation} />
    </div>)}
    <details><summary className="cursor-pointer text-sm">Xem JSON v0.6</summary><pre className="overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify(data, null, 2)}</pre></details>
  </div>;
}
