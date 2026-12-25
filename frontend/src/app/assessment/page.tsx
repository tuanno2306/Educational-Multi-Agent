"use client";

import { useEffect, useRef, useState } from "react";
import { AlertCircle, BookOpen, ClipboardCheck, FileUp, LoaderCircle, Users } from "lucide-react";
import { API_BASE, api } from "@/lib/api";
import { buildGeneratorGroups, defaultPracticeConfig, questionFormats } from "@/lib/generator";
import { AssessmentResult } from "@/components/AssessmentResult";
import { AssessmentDebug, type AssessmentDebugData } from "@/components/AssessmentDebug";
import { ExerciseGenerator } from "@/components/ExerciseGenerator";
import { ProcessingTimings } from "@/components/ProcessingTimings";
import type { ProcessingTimingReport } from "@/lib/types";
import { MathMarkdown } from "@/components/MathMarkdown";
import type { AssessmentData, Classroom, DocumentItem, GenerationPlan, ParsedExamQuestion, PracticeConfig, StudentProfile } from "@/lib/types";
import { registerNavigationGuard } from "@/lib/navigation-guard";

const input = "w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100";
const panel = "rounded-2xl border border-slate-200 bg-white p-5 shadow-sm";
const accept = ".pdf,application/pdf";
type PageRange = { start: string; end: string };
type Selection = { teacherFeedback: string; answer: File | null; exam: File | null; answerKey: File | null; answerPages: PageRange; examPages: PageRange; answerKeyPages: PageRange; practiceConfig: PracticeConfig };
type Result = { run_id?: string; grading_mode?: "self" | "answer_key"; saved_path?: string; save_error?: string; debug?: AssessmentDebugData | null; assessment?: AssessmentData; profile_id: string; student_name: string; result: string | null; error: string | null; parsed_questions?: ParsedExamQuestion[] | null; generation_plan?: GenerationPlan | null; learning_profile: Record<string, unknown>; practice_config: PracticeConfig };
const emptyRange = (): PageRange => ({ start: "", end: "" });
const emptySelection = (): Selection => ({ teacherFeedback: "", answer: null, exam: null, answerKey: null, answerPages: emptyRange(), examPages: emptyRange(), answerKeyPages: emptyRange(), practiceConfig: defaultPracticeConfig() });
const rangePayload = (range: PageRange) => ({ start: range.start ? Number(range.start) : null, end: range.end ? Number(range.end) : null });

function FilePicker({ label, file, range, onFile, onRange }: { label: string; file: File | null; range: PageRange; onFile: (file: File | null) => void; onRange: (range: PageRange) => void }) {
  return <div className="space-y-2"><label className="block text-xs font-semibold text-slate-600">{label}</label>
    <input className={input} type="file" accept={accept} onChange={(e) => onFile(e.target.files?.[0] || null)} />
    {file?.name.toLowerCase().endsWith(".pdf") && <div className="flex items-center gap-2 text-xs text-slate-500"><span>Trang PDF (tối đa 20):</span><input aria-label={`${label} từ trang`} className="w-20 rounded border px-2 py-1" type="number" min="1" placeholder="Từ" value={range.start} onChange={(e) => onRange({ ...range, start: e.target.value })} /><input aria-label={`${label} đến trang`} className="w-20 rounded border px-2 py-1" type="number" min="1" placeholder="Đến" value={range.end} onChange={(e) => onRange({ ...range, end: e.target.value })} /></div>}
  </div>;
}

export default function AssessmentPage() {
  const [classes, setClasses] = useState<Classroom[]>([]);
  const [classId, setClassId] = useState("");
  const [students, setStudents] = useState<StudentProfile[]>([]);
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [selected, setSelected] = useState<Record<string, Selection>>({});
  const [mode, setMode] = useState<"shared" | "individual">("shared");
  const [shared, setShared] = useState<File | null>(null);
  const [sharedPages, setSharedPages] = useState<PageRange>(emptyRange());
  const [useAnswerKey, setUseAnswerKey] = useState(false);
  const [sharedAnswerKey, setSharedAnswerKey] = useState<File | null>(null);
  const [sharedAnswerKeyPages, setSharedAnswerKeyPages] = useState<PageRange>(emptyRange());
  const [docPages, setDocPages] = useState<Record<string, PageRange>>({});
  const [retrievalQuery, setRetrievalQuery] = useState("");
  const [results, setResults] = useState<Result[]>([]);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [timings, setTimings] = useState<ProcessingTimingReport>();
  const [error, setError] = useState("");
  const [debug, setDebug] = useState(false);
  const [busy, setBusy] = useState(false);
  const assessmentRequest = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!busy) return;
    const removeGuard = registerNavigationGuard(async () => {
      if (!window.confirm("Đánh giá đang chạy. Chuyển trang sẽ hủy lượt đánh giá và mất kết quả chưa hoàn tất. Tiếp tục?")) return false;
      assessmentRequest.current?.abort();
      return true;
    });
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    const pageHide = () => assessmentRequest.current?.abort();
    window.addEventListener("beforeunload", beforeUnload);
    window.addEventListener("pagehide", pageHide);
    return () => { removeGuard(); window.removeEventListener("beforeunload", beforeUnload); window.removeEventListener("pagehide", pageHide); };
  }, [busy]);

  useEffect(() => { Promise.all([api.listClassrooms(), api.listDocuments()]).then(([c, d]) => { setClasses(c.items); setDocuments(d.items); if (c.items.length) setClassId(c.items[0].id); }).catch((e) => setError(e.message)); }, []);
  useEffect(() => {
    const timer = window.setInterval(() => { api.listDocuments().then((result) => setDocuments(result.items)).catch(() => {}); }, 5000);
    return () => window.clearInterval(timer);
  }, []);
  useEffect(() => {
    const readyIds = new Set(documents.filter((doc) => doc.index_status === "ready").map((doc) => doc.id));
    if (Object.keys(docPages).some((id) => !readyIds.has(id))) {
      setDocPages((previous) => Object.fromEntries(Object.entries(previous).filter(([id]) => readyIds.has(id))));
      setError("Một học liệu đã chọn không còn sẵn sàng và đã được bỏ chọn.");
    }
  }, [documents, docPages]);
  useEffect(() => { setSelected({}); setResults([]); setTimings(undefined); setStudents([]); if (classId) api.listClassroomStudents(classId).then((v) => setStudents(v.items)).catch((e) => setError(e.message)); }, [classId]);
  function update(id: string, next: Partial<Selection>) { setSelected((prev) => ({ ...prev, [id]: { ...prev[id], ...next } })); }
  function toggle(id: string) { setSelected((prev) => { const next = { ...prev }; if (next[id]) delete next[id]; else next[id] = emptySelection(); return next; }); }
  async function run() {
    const ids = Object.keys(selected);
    if (!ids.length || (mode === "shared" && !shared) || ids.some((id) => !selected[id].answer || (mode === "individual" && !selected[id].exam))) { setError("Chọn học sinh, đề kiểm tra và bài làm cho từng học sinh."); return; }
    if (useAnswerKey && (mode === "shared" ? !sharedAnswerKey : ids.some((id) => !selected[id].answerKey))) { setError("Thêm PDF đáp án giáo viên cho đề đã chọn, hoặc bỏ chọn chấm theo đáp án."); return; }
    if (ids.some((id) => Object.values(selected[id].practiceConfig).some((n) => !Number.isInteger(n) || n < 0) || Object.values(selected[id].practiceConfig).reduce((sum, n) => sum + n, 0) > 100)) { setError("Số câu mỗi dạng phải là số nguyên không âm; tổng số câu mỗi đề tối đa 100."); return; }
    setError(""); setResults([]); setWarnings([]); setTimings(undefined); setBusy(true);
    const controller = new AbortController();
    assessmentRequest.current = controller;
    try {
      const form = new FormData();
      const config = {
        debug, classroom_id: classId, mode, retrieval_query: retrievalQuery, shared_exam_pages: rangePayload(sharedPages),
        ...(useAnswerKey ? { use_answer_key: true, ...(mode === "shared" ? { shared_answer_key_pages: rangePayload(sharedAnswerKeyPages) } : {}) } : {}),
        students: ids.map((id) => ({
          profile_id: id, teacher_feedback: selected[id].teacherFeedback, practice_config: selected[id].practiceConfig,
          exam_pages: rangePayload(selected[id].examPages), answer_pages: rangePayload(selected[id].answerPages),
          ...(useAnswerKey && mode === "individual" ? { answer_key_pages: rangePayload(selected[id].answerKeyPages) } : {}),
        })),
        documents: Object.entries(docPages).map(([id, pages]) => ({ id, ...rangePayload(pages) })),
      };
      form.append("config", JSON.stringify(config));
      if (mode === "shared" && shared) form.append("shared_exam", shared);
      if (useAnswerKey && mode === "shared" && sharedAnswerKey) form.append("shared_answer_key", sharedAnswerKey);
      ids.forEach((id) => {
        form.append(`answer_${id}`, selected[id].answer!);
        if (mode === "individual") {
          form.append(`exam_${id}`, selected[id].exam!);
          if (useAnswerKey && selected[id].answerKey) form.append(`answer_key_${id}`, selected[id].answerKey!);
        }
      });
      const response = await fetch(`${API_BASE}/api/assessment/run`, { method: "POST", body: form, signal: controller.signal });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "Không thể chạy đánh giá");
      setResults(body.results); setWarnings(body.warnings || []); setTimings(body.processing_timings);
    } catch (e) { if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Không thể kết nối backend"); } finally { if (assessmentRequest.current === controller) assessmentRequest.current = null; setBusy(false); }
  }
  return <div className="mx-auto max-w-6xl space-y-6 px-5 py-8 lg:px-9">
    <header><p className="text-xs font-semibold uppercase tracking-widest text-blue-600">Assessment · Demo</p><h1 className="mt-2 text-3xl font-bold tracking-tight text-slate-900">Đánh giá bài làm học sinh</h1><p className="mt-2 text-sm leading-6 text-slate-500">Kết hợp bài làm thật, hồ sơ năng lực và học liệu để tạo nhận xét tham khảo cho giáo viên.</p></header>
    {error && <div role="alert" className="flex gap-2 rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700"><AlertCircle className="h-4 w-4 shrink-0" />{error}</div>}
    <section className={panel}><div className="mb-4 flex items-center gap-2"><Users className="h-5 w-5 text-blue-600" /><h2 className="font-semibold">1. Chọn lớp và học sinh</h2></div><select className={input} value={classId} onChange={(e) => setClassId(e.target.value)}><option value="">Chọn lớp học</option>{classes.map((c) => <option key={c.id} value={c.id}>{c.name} · Lớp {c.grade_level}</option>)}</select><div className="mt-4 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">{students.map((s) => <label key={s.student_profile_id} className={`flex cursor-pointer items-center gap-3 rounded-xl border p-3 text-sm ${selected[s.student_profile_id] ? "border-blue-300 bg-blue-50" : "border-slate-200"}`}><input type="checkbox" checked={!!selected[s.student_profile_id]} onChange={() => toggle(s.student_profile_id)} /><span><strong>{s.full_name}</strong><span className="block text-xs text-slate-500">{s.student_code || "Hồ sơ năng lực hiện tại"}</span></span></label>)}</div>{!students.length && <p className="mt-3 text-sm text-slate-400">Chọn lớp có học sinh để bắt đầu.</p>}</section>
    <section className={panel}>
      <div className="mb-4 flex items-center gap-2"><FileUp className="h-5 w-5 text-blue-600" /><h2 className="font-semibold">2. Đề kiểm tra và bài làm</h2></div>
      <div className="mb-5 flex flex-wrap gap-4 text-sm"><label><input type="radio" checked={mode === "shared"} onChange={() => setMode("shared")} /> Một đề chung</label><label><input type="radio" checked={mode === "individual"} onChange={() => setMode("individual")} /> Đề riêng từng học sinh</label></div>
      <div className="mb-5 rounded-xl border border-blue-100 bg-blue-50/50 p-4">
        <label className="flex items-center gap-2 text-sm font-medium text-slate-800"><input type="checkbox" checked={useAnswerKey} disabled={busy} onChange={(e) => setUseAnswerKey(e.target.checked)} />Chấm theo đáp án giáo viên</label>
        <p className="mt-1 text-xs leading-5 text-slate-500">{useAnswerKey ? "Tải PDF đáp án; hệ thống tự đọc và ghép theo từng câu. Có thể dùng bảng đáp án, lời giải hoặc hướng dẫn chấm." : "Không chọn: hệ thống tự chấm như hiện tại."}</p>
      </div>
      {mode === "shared" && <div className="space-y-4">
        <FilePicker label="Tệp đề kiểm tra chung" file={shared} range={sharedPages} onFile={setShared} onRange={setSharedPages} />
        {useAnswerKey && <FilePicker label="Tệp đáp án giáo viên cho đề chung" file={sharedAnswerKey} range={sharedAnswerKeyPages} onFile={setSharedAnswerKey} onRange={setSharedAnswerKeyPages} />}
      </div>}
      <div className="mt-5 space-y-3">{students.filter((s) => selected[s.student_profile_id]).map((s) => {
        const id = s.student_profile_id; const item = selected[id];
        return <div key={id} className="space-y-3 rounded-xl border border-slate-200 bg-slate-50/60 p-4">
          <div className="flex items-center justify-between"><strong className="text-sm">{s.full_name}</strong><span className="text-xs text-slate-500">Năng lực: {s.current_total_score ?? "—"}/50</span></div>
          {mode === "individual" && <>
            <FilePicker label="Tệp đề riêng" file={item.exam} range={item.examPages} onFile={(v) => update(id, { exam: v })} onRange={(v) => update(id, { examPages: v })} />
            {useAnswerKey && <FilePicker label="Tệp đáp án giáo viên cho đề riêng" file={item.answerKey} range={item.answerKeyPages} onFile={(v) => update(id, { answerKey: v })} onRange={(v) => update(id, { answerKeyPages: v })} />}
          </>}
          <FilePicker label="Tệp bài làm" file={item.answer} range={item.answerPages} onFile={(v) => update(id, { answer: v })} onRange={(v) => update(id, { answerPages: v })} />
          <label className="block text-xs font-semibold text-slate-600">Điểm và nhận xét giáo viên (nếu có)<textarea className={input} value={item.teacherFeedback} onChange={(e) => update(id, { teacherFeedback: e.target.value })} /></label>
        </div>;
      })}</div>
      <p className="mt-3 text-xs text-slate-500">Chỉ nhận PDF · tối đa 50 MB/tệp. Các tệp chỉ dùng trong lượt đánh giá này.</p>
    </section>
    <section className={panel}>
      <div className="mb-2 flex items-center gap-2"><BookOpen className="h-5 w-5 text-blue-600" /><h2 className="font-semibold">3. Chọn học liệu liên quan</h2><span className="text-xs text-slate-400">Không bắt buộc</span></div>
      <p className="mb-4 text-xs text-slate-500">Hệ thống đọc đề, bài làm và đáp án giáo viên (nếu chọn) trong cùng một lượt rồi ghép theo câu, ý. Với đề chung, danh sách câu đã tách và học liệu tìm được dùng lại cho cả nhóm. Với đề riêng, hệ thống tìm học liệu theo đề của từng học sinh.</p>
      <label htmlFor="retrieval-hint" className="mb-1.5 block text-xs font-semibold text-slate-600">Thông tin tìm kiếm bổ sung <span className="font-normal text-slate-400">· tùy chọn</span></label>
      <input id="retrieval-hint" className={input} value={retrievalQuery} onChange={(e) => setRetrievalQuery(e.target.value)} placeholder="Ví dụ: phép cộng phân số" />
      <div className="mt-3 space-y-2">{documents.map((d) => {
        const ready = d.index_status === "ready";
        const status = d.index_status === "pending" ? "Đang chờ xử lý" : d.index_status === "indexing" ? "Đang xử lý" : d.index_status === "failed" ? "Xử lý thất bại" : "Chưa xử lý";
        return <div key={d.id} className={`rounded-lg border border-slate-200 p-3 ${ready ? "" : "bg-slate-50"}`}>
          <label className={`flex items-center gap-2 text-sm ${ready ? "cursor-pointer" : "cursor-not-allowed text-slate-400"}`}>
            <input type="checkbox" disabled={!ready} checked={ready && !!docPages[d.id]} onChange={(e) => setDocPages((prev) => { const next = { ...prev }; if (e.target.checked) next[d.id] = emptyRange(); else delete next[d.id]; return next; })} />
            <span>{d.title} <span className="text-xs text-slate-400">· Lớp {d.grade_level}{!ready && ` · ${status}`}</span></span>
          </label>
        </div>;
      })}</div>
    </section>
    {students.some((student) => selected[student.student_profile_id]) && <section className={panel}>
      <h2 className="font-semibold">4. Cấu trúc đề luyện cho từng học sinh</h2>
      <p className="mt-2 text-xs text-slate-500">Chọn số câu cho toàn bộ đề trước khi đánh giá. Đặt 0 để bỏ một dạng; tất cả bằng 0 để chỉ đánh giá bài làm. Kế hoạch được lập cùng các đề xuất sau khi chấm.</p>
      <div className="mt-4 space-y-4">{students.filter((student) => selected[student.student_profile_id]).map((student) => {
        const id = student.student_profile_id;
        const config = selected[id].practiceConfig;
        return <fieldset key={id} disabled={busy} className="rounded-xl border border-slate-200 p-4">
          <legend className="px-1 text-sm font-semibold">{student.full_name}</legend>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">{questionFormats.map(({ key, title }) => <label key={key} className="space-y-1 text-xs font-medium text-slate-600">{title}<input className={input} aria-label={`${title} cho ${student.full_name}`} type="number" min="0" max="100" step="1" value={config[key]} onChange={(event) => update(id, { practiceConfig: { ...config, [key]: Number(event.target.value) } })} /></label>)}</div>
          <p className="mt-3 text-xs text-slate-500">Tổng: {Object.values(config).reduce((sum, count) => sum + count, 0)} câu · tối đa 100 câu/đề.</p>
        </fieldset>;
      })}</div>
    </section>}
    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={debug} disabled={busy} onChange={(e) => setDebug(e.target.checked)} />Debug: xem lượt đọc bài, các lượt chấm từng câu và lượt tổng hợp đề xuất</label>
    <div className="flex flex-wrap items-center gap-4"><button disabled={busy} onClick={run} className="inline-flex items-center gap-2 rounded-xl bg-blue-600 px-5 py-3 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50">{busy ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <ClipboardCheck className="h-4 w-4" />}{busy ? "Đang đánh giá…" : "Chạy đánh giá demo"}</button><span className="text-xs text-slate-500">Kết quả tự lưu vào output/assessment; cần giáo viên kiểm tra.</span></div>
    <ProcessingTimings data={timings} title="Thời gian Assessment theo batch" />
    {warnings.length > 0 && <div role="status" className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-800"><strong>Cảnh báo xử lý:</strong>{warnings.map((warning, index) => <p key={index} className="mt-1">{warning}</p>)}</div>}
    {results.length > 0 && <section className="space-y-3">
      <h2 className="text-xl font-semibold">Kết quả tham khảo</h2>
      {results.map((r) => {
        const gradeLevel = typeof r.learning_profile?.grade_level === "number" ? r.learning_profile.grade_level : students.find((student) => student.student_profile_id === r.profile_id)?.grade_level;
        return <article key={r.profile_id} className={panel}>
          <h3 className="mb-3 font-semibold">{r.student_name}</h3>
          {r.grading_mode === "answer_key" && <p className="mb-3 text-xs font-medium text-blue-700">Chấm theo đáp án giáo viên</p>}
          {r.error ? <p className="text-sm text-rose-600">{r.error}</p> : r.assessment ? <AssessmentResult data={r.assessment} /> : <MathMarkdown content={r.result || "Model không trả về nội dung."} />}
          {!r.error && r.assessment && r.parsed_questions?.length && gradeLevel && r.generation_plan && (
            <ExerciseGenerator key={r.run_id} input={{ assessment_run_id: r.run_id, student_profile_id: r.profile_id, grade_level: gradeLevel, groups: buildGeneratorGroups(r.assessment, r.parsed_questions), learning_profile: r.learning_profile, practice_config: r.practice_config, generation_plan: r.generation_plan }} />
          )}
          {r.saved_path && <p className="mt-3 break-all text-xs text-slate-600">Folder: {r.saved_path}</p>}
          {r.save_error && <p className="mt-3 text-sm text-amber-700">{r.save_error}</p>}
          {r.debug && <AssessmentDebug data={r.debug} />}
          {r.parsed_questions && <details className="mt-5 rounded-lg border border-slate-200 p-3 text-sm">
            <summary className="cursor-pointer font-medium text-slate-700">Xem đề đã tách để tìm học liệu</summary>
            <p className="mt-2 text-xs text-amber-700">Model có thể đọc sai hoặc bỏ sót câu, hình và tham chiếu; hãy đối chiếu đề gốc.</p>
            <div className="mt-3 space-y-3">{r.parsed_questions.map((q) => <div key={q.id} className="border-t border-slate-100 pt-2">
              <strong>{q.id}</strong><p className="whitespace-pre-wrap">{q.text}</p>
              {q.diagram_description && <p className="mt-1 text-slate-600">Hình: {q.diagram_description}</p>}
              {q.references.length > 0 && <p className="mt-1 text-slate-500">Tham chiếu: {q.references.join(", ")}</p>}
            </div>)}</div>
          </details>}
        </article>;
      })}
    </section>}
  </div>;
}
