"use client";

import { useEffect, useRef, useState } from "react";
import { AlertCircle, Check, ChevronDown, LoaderCircle } from "lucide-react";
import { api, authFetch } from "@/lib/api";
import { defaultPracticeConfig } from "@/lib/generator";
import { countPdfPages, readPages } from "@/lib/pdf-pages";
import { AssessmentRunCard } from "@/components/AssessmentRunCard";
import { PdfPicker, emptyRange, rangePayload, type PageRange } from "@/components/PdfPicker";
import { PracticeConfigFields, isValidPracticeConfig } from "@/components/PracticeConfigFields";
import type { AssessmentRunResult, Classroom, DocumentItem, PracticeConfig, StudentProfile } from "@/lib/types";
import { registerNavigationGuard } from "@/lib/navigation-guard";

const input = "w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5 focus:border-ink-500 focus:outline-none focus:ring-2 focus:ring-ink-100";
const panel = "rounded-xl border border-slate-200 bg-white";
const steps = ["Đề và đáp án", "Bài làm", "Đề luyện sau khi chấm"] as const;
type Selection = { teacherFeedback: string; answer: File | null; exam: File | null; answerKey: File | null; answerPages: PageRange; examPages: PageRange; answerKeyPages: PageRange; practiceConfig: PracticeConfig };
const emptySelection = (): Selection => ({ teacherFeedback: "", answer: null, exam: null, answerKey: null, answerPages: emptyRange(), examPages: emptyRange(), answerKeyPages: emptyRange(), practiceConfig: defaultPracticeConfig() });

export default function AssessmentPage() {
  const [step, setStep] = useState(0);
  const heading = useRef<HTMLHeadingElement>(null);
  const resultsRef = useRef<HTMLElement>(null);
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
  const [results, setResults] = useState<AssessmentRunResult[]>([]);
  const [warnings, setWarnings] = useState<string[]>([]);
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
  useEffect(() => { setSelected({}); setResults([]); setStudents([]); setStep((current) => Math.min(current, 1)); if (classId) api.listClassroomStudents(classId).then((v) => setStudents(v.items)).catch((e) => setError(e.message)); }, [classId]);
  function update(id: string, next: Partial<Selection>) { setSelected((prev) => ({ ...prev, [id]: { ...prev[id], ...next } })); }
  function toggle(id: string) { setSelected((prev) => { const next = { ...prev }; if (next[id]) delete next[id]; else next[id] = emptySelection(); return next; }); }
  /** Lỗi của một bước, hoặc chuỗi rỗng khi đã đủ để đi tiếp. */
  function problemAt(index: number): string {
    const ids = Object.keys(selected);
    if (index === 0) {
      if (!classId) return "Chọn lớp cần chấm.";
      if (mode === "shared" && !shared) return "Thêm tệp đề kiểm tra.";
      if (mode === "shared" && useAnswerKey && !sharedAnswerKey) return "Thêm tệp đáp án, hoặc bỏ chọn chấm theo đáp án.";
      return "";
    }
    if (index === 1) {
      if (!ids.length) return "Chọn ít nhất một học sinh.";
      const nameOf = (id: string) => students.find((student) => student.student_profile_id === id)?.full_name ?? "học sinh đã chọn";
      for (const id of ids) {
        if (mode === "individual" && !selected[id].exam) return `Thêm tệp đề riêng của ${nameOf(id)}.`;
        if (mode === "individual" && useAnswerKey && !selected[id].answerKey) return `Thêm tệp đáp án cho đề của ${nameOf(id)}.`;
        if (!selected[id].answer) return `Thêm tệp bài làm của ${nameOf(id)}.`;
      }
      return "";
    }
    const invalid = ids.some((id) => !isValidPracticeConfig(selected[id].practiceConfig));
    return invalid ? "Số câu mỗi dạng phải là số nguyên không âm; mỗi đề tối đa 100 câu." : "";
  }
  /** Như problemAt, thêm phần cần mở tệp để đếm trang. */
  async function checkStep(index: number): Promise<string> {
    const problem = problemAt(index);
    if (problem) return problem;
    const files: [string, File | null, PageRange][] = [];
    if (index === 0 && mode === "shared") {
      files.push(["Đề kiểm tra", shared, sharedPages]);
      if (useAnswerKey) files.push(["Đáp án", sharedAnswerKey, sharedAnswerKeyPages]);
    }
    if (index === 1) for (const student of students) {
      const item = selected[student.student_profile_id];
      if (!item) continue;
      if (mode === "individual") files.push([`Đề riêng của ${student.full_name}`, item.exam, item.examPages]);
      if (mode === "individual" && useAnswerKey) files.push([`Đáp án cho đề của ${student.full_name}`, item.answerKey, item.answerKeyPages]);
      files.push([`Bài làm của ${student.full_name}`, item.answer, item.answerPages]);
    }
    for (const [label, file, range] of files) {
      const pages = file && (await countPdfPages(file));
      const blocker = pages ? readPages(pages, range).blocker : "";
      if (blocker) return `${label}: ${blocker.charAt(0).toLowerCase()}${blocker.slice(1)}. Bấm “Chọn trang” để chỉnh.`;
    }
    return "";
  }
  async function goTo(next: number) {
    for (let index = 0; index < next; index += 1) {
      const problem = await checkStep(index);
      if (problem) { setError(problem); setStep(index); return; }
    }
    setError("");
    setStep(next);
    window.scrollTo(0, 0);
    heading.current?.focus({ preventScroll: true });
  }
  async function run() {
    for (let index = 0; index < steps.length; index += 1) {
      const problem = await checkStep(index);
      if (problem) { setError(problem); setStep(index); return; }
    }
    const ids = Object.keys(selected);
    setError(""); setResults([]); setWarnings([]); setBusy(true);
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
      const response = await authFetch("/api/assessment/run", { method: "POST", body: form, signal: controller.signal });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "Không thể chạy đánh giá");
      setResults(body.results); setWarnings(body.warnings || []);
      window.setTimeout(() => resultsRef.current?.scrollIntoView({ block: "start" }), 0);
    } catch (e) { if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Không thể kết nối backend"); } finally { if (assessmentRequest.current === controller) assessmentRequest.current = null; setBusy(false); }
  }
  const className = classes.find((item) => item.id === classId)?.name;
  const chosen = students.filter((student) => selected[student.student_profile_id]);
  const allChosen = students.length > 0 && chosen.length === students.length;
  return <div className="mx-auto max-w-5xl space-y-7 px-4 py-7 sm:px-8 lg:py-9">
    <header className="space-y-5">
      <h1 ref={heading} tabIndex={-1} className="text-3xl font-semibold text-slate-900 outline-none">Gia sư AI{className ? `, lớp ${className}` : ""}</h1>
      <p className="text-slate-500">Tải bài làm trên giấy lên, AI chấm và soạn đề luyện riêng từ những câu em làm sai. Giáo viên duyệt trước khi giao.</p>
      <ol aria-label="Các bước" className="flex flex-wrap gap-x-8 gap-y-2">
        {steps.map((label, index) => (
          <li key={label}>
            <button type="button" disabled={busy} aria-current={index === step ? "step" : undefined} onClick={() => goTo(index)}
              className={`flex min-h-11 items-center gap-2.5 ${index === step ? "font-semibold text-slate-900" : index < step ? "text-slate-900" : "text-slate-500"}`}>
              <span className={`grid h-8 w-8 place-items-center rounded-full font-semibold ${
                index === step ? "bg-ink-600 text-white" : index < step ? "bg-ink-100 text-ink-600" : "border border-slate-200 bg-white text-slate-500"
              }`}>{index < step ? <Check aria-hidden strokeWidth={3} className="h-4 w-4" /> : index + 1}</span>
              {label}
            </button>
          </li>
        ))}
      </ol>
    </header>

    {error && <div role="alert" className="flex gap-2 rounded-xl border border-rose-200 bg-rose-50 p-4 text-rose-700"><AlertCircle aria-hidden className="mt-0.5 h-5 w-5 shrink-0" />{error}</div>}

    {step === 0 && <section className={`${panel} divide-y divide-slate-200`}>
      <div className="p-5">
        <label htmlFor="class-select" className="mb-1.5 block font-semibold text-slate-900">Lớp</label>
        <select id="class-select" className={`${input} max-w-sm`} value={classId} onChange={(e) => setClassId(e.target.value)}>
          <option value="">Chọn lớp học</option>
          {classes.map((c) => <option key={c.id} value={c.id}>{c.name} (Lớp {c.grade_level})</option>)}
        </select>
      </div>
      <fieldset className="p-5">
        <legend className="float-left mb-2 w-full font-semibold text-slate-900">Đề kiểm tra</legend>
        <div className="clear-both flex flex-wrap gap-x-8">
          {([["shared", "Cả lớp chung một đề"], ["individual", "Mỗi em một đề riêng"]] as const).map(([value, label]) => (
            <label key={value} className="flex min-h-11 cursor-pointer items-center gap-2.5">
              <input type="radio" name="mode" checked={mode === value} onChange={() => setMode(value)} className="h-5 w-5 accent-ink-600" />{label}
            </label>
          ))}
        </div>
        {mode === "individual" && <p className="text-sm text-slate-500">Thêm đề riêng của từng em ở bước 2.</p>}
      </fieldset>
      {mode === "shared" && <div className="p-5"><PdfPicker label="Đề kiểm tra" file={shared} range={sharedPages} onFile={setShared} onRange={setSharedPages} /></div>}
      <div className="space-y-4 p-5">
        <div>
          <label className="flex min-h-11 cursor-pointer items-center gap-2.5 font-semibold text-slate-900">
            <input type="checkbox" checked={useAnswerKey} onChange={(e) => setUseAnswerKey(e.target.checked)} className="h-5 w-5 accent-ink-600" />Chấm theo đáp án của thầy cô
          </label>
          <p className="text-sm text-slate-500">{useAnswerKey ? "Dùng được bảng đáp án, lời giải hoặc hướng dẫn chấm." : "Không có đáp án thì AI tự giải để đối chiếu, thầy cô nên xem lại kỹ hơn."}</p>
        </div>
        {useAnswerKey && mode === "shared" && <PdfPicker label="Đáp án" file={sharedAnswerKey} range={sharedAnswerKeyPages} onFile={setSharedAnswerKey} onRange={setSharedAnswerKeyPages} />}
      </div>
    </section>}

    {step === 1 && <section aria-labelledby="papers-heading" className={panel}>
      <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
        <div>
          <h2 id="papers-heading" className="text-lg font-semibold text-slate-900">{chosen.length ? `Bài làm của ${chosen.length} học sinh` : "Chọn học sinh cần chấm"}</h2>
          <p className="text-sm text-slate-500">Hệ thống đọc cả tệp, trừ khi thầy cô chọn trang. Tệp PDF, tối đa 50 MB và 20 trang.</p>
        </div>
        {students.length > 0 && students.length <= 30 && <button type="button" onClick={() => setSelected((previous) => allChosen ? {} : Object.fromEntries(students.map(({ student_profile_id: id }) => [id, previous[id] ?? emptySelection()])))}
          className="min-h-11 rounded-lg border border-slate-200 bg-white px-4 text-sm font-semibold text-slate-900 hover:bg-slate-50">{allChosen ? "Bỏ chọn tất cả" : "Chọn cả lớp"}</button>}
      </div>
      {!students.length && <p className="border-t border-slate-200 px-5 py-6 text-slate-600">Lớp này chưa có học sinh.</p>}
      <ul>{students.map((student) => {
        const id = student.student_profile_id; const item = selected[id];
        return <li key={id} className="border-t border-slate-200 px-5 py-3">
          <label className="flex min-h-11 cursor-pointer items-center gap-3 font-semibold text-slate-900">
            <input type="checkbox" checked={!!item} onChange={() => toggle(id)} className="h-5 w-5 accent-ink-600" />{student.full_name}
          </label>
          {item && <div className="space-y-4 pb-3 pl-8 pt-2">
            {mode === "individual" && <PdfPicker label="Đề riêng" file={item.exam} range={item.examPages} onFile={(v) => update(id, { exam: v })} onRange={(v) => update(id, { examPages: v })} />}
            {mode === "individual" && useAnswerKey && <PdfPicker label="Đáp án của đề riêng" file={item.answerKey} range={item.answerKeyPages} onFile={(v) => update(id, { answerKey: v })} onRange={(v) => update(id, { answerKeyPages: v })} />}
            <PdfPicker label="Bài làm" file={item.answer} range={item.answerPages} onFile={(v) => update(id, { answer: v })} onRange={(v) => update(id, { answerPages: v })} />
            <details open={item.teacherFeedback ? true : undefined}>
              <summary className="flex min-h-11 cursor-pointer items-center text-sm font-semibold text-ink-600">Thêm điểm hoặc nhận xét của thầy cô</summary>
              <textarea aria-label={`Điểm và nhận xét cho ${student.full_name}`} rows={2} className={input} value={item.teacherFeedback} onChange={(e) => update(id, { teacherFeedback: e.target.value })} />
            </details>
          </div>}
        </li>;
      })}</ul>
    </section>}

    {step === 2 && <>
      <section aria-labelledby="practice-heading" className={`${panel} space-y-4 p-5`}>
        <div>
          <h2 id="practice-heading" className="text-lg font-semibold text-slate-900">Số câu luyện cho từng em</h2>
          <p className="text-sm text-slate-500">AI lập kế hoạch đề luyện từ các câu em làm sai. Đặt tất cả bằng 0 nếu chỉ cần chấm bài.</p>
        </div>
        {chosen.map((student) => {
          const id = student.student_profile_id;
          return <PracticeConfigFields key={id} legend={student.full_name} labelSuffix={`cho ${student.full_name}`} value={selected[id].practiceConfig}
            disabled={busy} onChange={(practiceConfig) => update(id, { practiceConfig })} />;
        })}
      </section>
      <details className={`${panel} group`}>
        <summary className="flex min-h-[3.25rem] cursor-pointer list-none items-center justify-between gap-3 px-5 font-semibold text-slate-900 [&::-webkit-details-marker]:hidden">
          <span>Tùy chọn thêm: học liệu, gợi ý tìm kiếm, nhật ký xử lý{Object.keys(docPages).length > 0 && ` (đang dùng ${Object.keys(docPages).length} học liệu)`}</span>
          <ChevronDown aria-hidden className="h-5 w-5 shrink-0 transition-transform group-open:rotate-180" />
        </summary>
        <div className="space-y-5 border-t border-slate-200 p-5">
          <fieldset disabled={busy}>
            <legend className="mb-1 font-semibold text-slate-900">Học liệu để AI đối chiếu</legend>
            {documents.length === 0 && <p className="text-sm text-slate-500">Chưa có học liệu nào trong Kho tài liệu.</p>}
            {documents.map((d) => {
              const ready = d.index_status === "ready";
              const status = d.index_status === "pending" ? "đang chờ xử lý" : d.index_status === "indexing" ? "đang xử lý" : d.index_status === "failed" ? "xử lý thất bại" : "chưa xử lý";
              return <label key={d.id} className={`flex min-h-11 items-center gap-2.5 ${ready ? "cursor-pointer" : "cursor-not-allowed text-slate-500"}`}>
                <input type="checkbox" className="h-5 w-5 accent-ink-600" disabled={!ready} checked={ready && !!docPages[d.id]} onChange={(e) => setDocPages((prev) => { const next = { ...prev }; if (e.target.checked) next[d.id] = emptyRange(); else delete next[d.id]; return next; })} />
                <span>{d.title} <span className="text-sm text-slate-500">Lớp {d.grade_level}{!ready && `, ${status}`}</span></span>
              </label>;
            })}
          </fieldset>
          <div>
            <label htmlFor="retrieval-hint" className="mb-1.5 block font-semibold text-slate-900">Gợi ý tìm trong học liệu</label>
            <input id="retrieval-hint" className={input} disabled={busy} value={retrievalQuery} onChange={(e) => setRetrievalQuery(e.target.value)} placeholder="Ví dụ: phép cộng phân số" />
          </div>
          <label className="flex min-h-11 cursor-pointer items-center gap-2.5"><input type="checkbox" className="h-5 w-5 accent-ink-600" checked={debug} disabled={busy} onChange={(e) => setDebug(e.target.checked)} />Hiện nhật ký xử lý của AI</label>
        </div>
      </details>
    </>}

    <footer className="flex flex-wrap items-center justify-between gap-4 border-t border-slate-200 pt-5">
      <p role="status" className="text-slate-500">
        {busy ? `Đang chấm ${chosen.length} bài. Đừng đóng trang này cho tới khi có kết quả.`
          : step === 2 ? `Sẽ chấm ${chosen.length} bài, mỗi bài mất khoảng 2 phút.` : ""}
      </p>
      <div className="flex gap-2.5">
        {step > 0 && <button type="button" disabled={busy} onClick={() => goTo(step - 1)} className="min-h-11 rounded-lg border border-slate-200 bg-white px-5 font-semibold text-slate-900 hover:bg-slate-50 disabled:opacity-50">Quay lại</button>}
        {step < 2
          ? <button type="button" onClick={() => goTo(step + 1)} className="min-h-11 rounded-lg bg-ink-600 px-6 font-semibold text-white hover:bg-ink-700">Tiếp tục</button>
          : <button type="button" disabled={busy} onClick={run} className="inline-flex min-h-11 items-center gap-2 rounded-lg bg-ink-600 px-6 font-semibold text-white hover:bg-ink-700 disabled:opacity-60">
              {busy && <LoaderCircle aria-hidden className="h-5 w-5 animate-spin" />}{busy ? "Đang chấm…" : `Chấm ${chosen.length} bài`}
            </button>}
      </div>
    </footer>

    {warnings.length > 0 && <div role="status" className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-amber-900"><strong>Cần lưu ý</strong>{warnings.map((warning, index) => <p key={index} className="mt-1">{warning}</p>)}</div>}
    {results.length > 0 && <section ref={resultsRef} className="scroll-mt-6 space-y-3">
      <h2 className="text-2xl font-semibold text-slate-900">Kết quả chấm</h2>
      <p className="text-slate-500">AI chấm để tham khảo, thầy cô kiểm tra lại trước khi dùng.</p>
      {results.map((r) => (
        <AssessmentRunCard
          key={r.profile_id}
          result={r}
          fallbackGradeLevel={students.find((student) => student.student_profile_id === r.profile_id)?.grade_level}
        />
      ))}
    </section>}
  </div>;
}
