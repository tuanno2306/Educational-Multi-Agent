import { MathMarkdown } from "./MathMarkdown";

export interface AssessmentDebugData {
  attempts?: ModelAttempt[];
  question_assessments?: (AgentCallDebug & { question_id: string })[];
  recommendation_agent?: AgentCallDebug;
  answer_reader?: {
    attempts?: ModelAttempt[];
    request?: AssessmentDebugData["request"];
    plan?: unknown;
    mode?: "questions_and_answers" | "answers_only";
    use_answer_key?: boolean;
    raw_output?: string;
    latency_seconds?: number;
  };
  mark_reader?: {
    labels: { question_id: string; label: string }[];
    instruction: string;
    raw_output?: string;
    latency_seconds?: number;
  };
  request?: {
    model: string;
    messages: { role: string; content: string | { type: string; text?: string; image_url?: { url: string } }[] }[];
    temperature?: number;
    thinking_level?: string;
    reasoning_effort?: string;
    max_tokens: number;
  };
  raw_output?: string;
  finish_reason?: string | null;
  readback?: {
    question_id: string;
    part_label: string;
    question_type?: string;
    question_text: string;
    options: string[];
    student_selection: string | null;
    selection_mark?: string | null;
    student_answer: string[];
    reference_answer?: string[];
    answer_completion?: string;
    reading_status: string;
  }[];
}

type ModelAttempt = { attempt: number; status: string; seconds: number; http_status?: number; detail?: string };

type AgentCallDebug = Pick<AssessmentDebugData, "request" | "raw_output" | "finish_reason" | "attempts"> & {
  latency_seconds?: number;
  error?: string;
};

export function AssessmentDebug({ data }: { data: AssessmentDebugData }) {
  return <details className="mt-4 rounded-lg border border-amber-200 p-3 text-sm">
    <summary className="cursor-pointer font-semibold">Debug: input, bản đọc bài làm và output</summary>
    <p className="my-2 text-amber-800">Bản đọc do model tự báo, có thể sai. Đối chiếu với ảnh input bên dưới. Đây không phải nhật ký suy nghĩ của model.</p>
    {data.answer_reader && <details className="my-3 rounded border p-2" open><summary className="font-medium">{data.answer_reader.mode === "questions_and_answers" ? "Tách câu hỏi và ghép bài làm trước RAG và chấm" : "Đọc bài làm theo đề đã tách — trước khi chấm"}</summary>
      <p>Thời gian: {data.answer_reader.latency_seconds ?? "—"} giây. Readback bên dưới lấy trực tiếp từ agent này; agent chấm không sinh lại readback.</p>
      <AttemptHistory attempts={data.answer_reader.attempts} />
      {data.answer_reader.mode === "questions_and_answers" && <p>Hệ thống tách câu hỏi từ PDF đề và ghép câu trả lời từ PDF bài làm trong cùng lượt đọc.</p>}
      {data.answer_reader.use_answer_key && <p>Cùng lượt đọc có thêm PDF đáp án giáo viên: a1 là bài làm học sinh, a2 là phần đáp án tương ứng trong reference_answer.</p>}
      <details><summary>Output đọc gốc và danh sách câu/ý</summary><pre className="whitespace-pre-wrap">{data.answer_reader.raw_output}{"\n"}{JSON.stringify(data.answer_reader.plan, null, 2)}</pre></details>
      <details><summary>Input thực tế của agent đọc</summary>{data.answer_reader.request?.messages.map((m, i) => <div key={i}>
        <strong>{m.role}</strong>{typeof m.content === "string" ? <pre className="whitespace-pre-wrap">{m.content}</pre> : m.content.map((p, j) => p.type === "text" ? <pre key={j} className="whitespace-pre-wrap">{p.text}</pre> : p.image_url?.url.startsWith("data:image/") ? <details key={j}><summary>Ảnh đầu vào #{j + 1}</summary><img loading="lazy" className="h-auto max-w-full" src={p.image_url.url} alt={`Ảnh đầu vào ${j + 1}`} /></details> : null)}
      </div>)}</details>
    </details>}
    {data.mark_reader && <details className="my-3 rounded border p-2"><summary className="cursor-pointer font-medium">Lượt đọc dấu riêng trước assessment</summary>
      <p>Thời gian: {data.mark_reader.latency_seconds ?? "—"} giây. Chỉ nhận ảnh bài làm và nhãn câu.</p>
      <pre className="whitespace-pre-wrap">{data.mark_reader.raw_output || "Chưa có phản hồi"}</pre>
      <details><summary>Prompt và nhãn câu của lượt đọc dấu</summary><pre className="whitespace-pre-wrap">{data.mark_reader.instruction}{"\n"}{JSON.stringify(data.mark_reader.labels, null, 2)}</pre></details>
    </details>}
    {data.question_assessments && <details className="my-3 rounded border p-2" open>
      <summary className="font-medium">Các lượt chấm từng câu</summary>
      {data.question_assessments.map((call) => <details key={call.question_id} className="my-2 border-t pt-2">
        <summary>{call.question_id} · {call.latency_seconds ?? "—"} giây · {call.finish_reason ?? "chưa hoàn tất"}</summary>
        {call.error && <p className="text-rose-700">{call.error}</p>}
        <AssessmentDebug data={{ request: call.request, raw_output: call.raw_output, finish_reason: call.finish_reason, attempts: call.attempts }} />
      </details>)}
    </details>}
    {data.recommendation_agent && <details className="my-3 rounded border p-2">
      <summary className="font-medium">Subagent tổng hợp recommendation · {data.recommendation_agent.latency_seconds ?? "—"} giây</summary>
      {data.recommendation_agent.error && <p className="text-rose-700">{data.recommendation_agent.error}</p>}
      <AssessmentDebug data={data.recommendation_agent} />
    </details>}
    {data.readback?.map((r, i) => <div key={i} className="my-3 rounded border p-3">
      <strong>{r.question_id} · {r.part_label}</strong><span className="ml-2 text-slate-500">{r.reading_status}</span>
      <p className="text-xs text-slate-500">Loại câu: {({ multiple_choice: "Trắc nghiệm", fill_in: "Điền đáp án", written_solution: "Tự luận / đặt tính", unknown: "Chưa rõ" } as Record<string, string>)[r.question_type || "unknown"]} · Hoàn thành: {r.answer_completion || "Chưa ghi nhận"}</p>
      <MathMarkdown content={r.question_text} />
      {r.options.map((o, j) => <MathMarkdown key={j} content={o} />)}
      <p className="mt-2 font-medium">Lựa chọn học sinh: {r.student_selection ?? "Không có / không rõ / không áp dụng"}</p>
      {r.selection_mark && <p>Dấu chọn model nhìn thấy: {r.selection_mark}</p>}
      <p className="mt-2 font-medium">Đáp án / lời giải học sinh:</p>
      <pre className="whitespace-pre-wrap">{r.student_answer.join("\n") || "Không ghi nhận nội dung"}</pre>
      {r.reference_answer && <><p className="mt-2 font-medium">Đáp án / hướng dẫn chấm giáo viên (a2):</p><MathMarkdown content={r.reference_answer.join("\n\n") || "Không đọc được đáp án tương ứng trong PDF"} /></>}
    </div>)}
    <AttemptHistory attempts={data.attempts} />
    <details className="my-3"><summary className="cursor-pointer">Input thực tế gửi LLM</summary>
      <p>Model: {data.request?.model} · Max tokens: {data.request?.max_tokens}
        {data.request?.thinking_level && ` · Thinking: ${data.request.thinking_level}`}
        {data.request?.reasoning_effort && ` · Reasoning: ${data.request.reasoning_effort}`}
        {data.request?.temperature !== undefined && ` · Temperature: ${data.request.temperature}`}</p>
      {data.request?.messages.map((m, i) => <div key={i} className="my-3 border-t pt-2">
        <strong>{m.role}</strong>
        {typeof m.content === "string" ? <pre className="whitespace-pre-wrap">{m.content}</pre> : m.content.map((p, j) => p.type === "text" ? <pre key={j} className="my-2 whitespace-pre-wrap">{p.text}</pre> : p.type === "image_url" && p.image_url?.url.startsWith("data:image/") ? <details key={j}><summary className="cursor-pointer">Ảnh input #{j + 1}</summary><img loading="lazy" className="my-2 h-auto max-w-full" src={p.image_url.url} alt={`Ảnh gửi model ${j + 1}`} /></details> : null)}
      </div>)}
    </details>
    <details><summary className="cursor-pointer">Output gốc từ model · {data.finish_reason}</summary><pre className="mt-2 overflow-auto whitespace-pre-wrap">{data.raw_output || "Chưa nhận được output"}</pre></details>
  </details>;
}

function AttemptHistory({ attempts }: { attempts?: ModelAttempt[] }) {
  if (!attempts?.length) return null;
  return <details className="my-2 rounded border p-2">
    <summary className="cursor-pointer">Lịch sử gọi API · {attempts.length} lần</summary>
    {attempts.map((attempt) => <p key={attempt.attempt} className="mt-1 text-xs">
      Lần {attempt.attempt} · {attempt.status} · {attempt.seconds} giây
      {attempt.http_status && ` · HTTP ${attempt.http_status}`}{attempt.detail && ` · ${attempt.detail}`}
    </p>)}
  </details>;
}
