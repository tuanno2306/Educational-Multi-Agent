"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, LoaderCircle, Pencil, Plus, Trash2 } from "lucide-react";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/assignments";
import { questionFormats } from "@/lib/generator";
import { registerNavigationGuard } from "@/lib/navigation-guard";
import type { AssignmentDetail, ExamQuestion, OptionLabel, QuestionType } from "@/lib/types";
import { ConfirmDialog } from "./ConfirmDialog";
import { MathMarkdown } from "./MathMarkdown";

const optionLabels: OptionLabel[] = ["A", "B", "C", "D"];
const field = "mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-ink-500 focus:outline-none focus:ring-2 focus:ring-ink-100";
const secondary = "inline-flex min-h-11 items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3.5 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50";

type Draft = ExamQuestion & { key: string };

const toDrafts = (questions: ExamQuestion[]): Draft[] => questions.map((question) => ({ ...question, key: question.id ?? "" }));
const content = (drafts: Draft[]) => JSON.stringify(drafts.map(({ key: _key, ...question }) => question));

/** Câu hỏi máy đọc từ tệp đề. Đặt `key` theo lần xác nhận để dựng lại từ dữ liệu mới của máy chủ. */
export function ExamQuestions({ assignment, onChange }: { assignment: AssignmentDetail; onChange: (next: AssignmentDetail) => void }) {
  const [drafts, setDrafts] = useState(() => toDrafts(assignment.exam_questions));
  const [original] = useState(() => content(drafts));
  const [editing, setEditing] = useState<Set<string>>(new Set());
  const [open, setOpen] = useState(assignment.questions_state === "needs_review");
  const [added, setAdded] = useState(0);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState("");

  const dirty = content(drafts) !== original;
  const graded = assignment.submissions.filter(({ status }) => status === "graded").length;
  const published = assignment.submissions.filter(({ status }) => status === "published").length;
  const withoutAnswer = drafts.filter(({ reference_answer }) => !reference_answer?.trim()).length;
  const state = assignment.questions_state;

  useEffect(() => {
    if (!dirty) return;
    const removeGuard = registerNavigationGuard(async () => window.confirm("Phần sửa câu hỏi chưa lưu sẽ mất. Vẫn rời trang?"));
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", beforeUnload);
    return () => { removeGuard(); window.removeEventListener("beforeunload", beforeUnload); };
  }, [dirty]);

  async function run(request: () => Promise<AssignmentDetail>) {
    setBusy(true);
    setError("");
    try {
      onChange(await request());
      setConfirming(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Chưa lưu được. Hãy thử lại.");
    } finally {
      setBusy(false);
    }
  }

  const save = (regrade: boolean) => run(() => api.reviewExamQuestions(assignment.id, {
    questions: drafts.map(({ key: _key, ...question }) => question), regrade,
  }));

  function update(key: string, next: Partial<ExamQuestion>) {
    setDrafts((current) => current.map((draft) => (draft.key === key ? { ...draft, ...next } : draft)));
  }

  function add() {
    const key = `new-${added}`;
    setAdded(added + 1);
    setDrafts((current) => [...current, {
      key, id: null, label: `Câu ${current.length + 1}`, question_type: "short_answer", text: "", options: [], diagram_description: "", reference_answer: null,
    }]);
    setEditing((current) => new Set(current).add(key));
  }

  if (state === "reading") {
    return (
      <p role="status" className="flex items-center gap-2 rounded-lg border border-sky-200 bg-sky-50 px-4 py-3 text-sm text-sky-800">
        <LoaderCircle aria-hidden className="h-4 w-4 shrink-0 animate-spin" />Máy đang đọc đề. Đọc xong, thầy cô kiểm tra lại câu hỏi ở đây.
      </p>
    );
  }
  if (state === "error") {
    return (
      <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
        <span>{error || assignment.questions_error}</span>
        <button type="button" disabled={busy} onClick={() => run(() => api.retryExamReading(assignment.id))}
          className="min-h-11 rounded-lg bg-rose-600 px-4 font-semibold text-white hover:bg-rose-700 disabled:opacity-50">
          {busy ? "Đang gửi…" : "Đọc lại đề"}
        </button>
      </div>
    );
  }

  return (
    <section aria-labelledby="exam-questions-heading" className="space-y-4 rounded-xl border border-slate-200 bg-white p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 id="exam-questions-heading" className="font-semibold text-slate-900">Câu hỏi máy đọc từ đề</h2>
          {state === "reviewed" && assignment.questions_reviewed_at && (
            <p className="mt-0.5 flex items-center gap-1.5 text-sm text-emerald-700">
              <CheckCircle2 aria-hidden className="h-4 w-4" />Đã xác nhận {drafts.length} câu lúc {formatDateTime(assignment.questions_reviewed_at)}
            </p>
          )}
        </div>
        {state === "reviewed" && !dirty && (
          <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className={secondary}>{open ? "Thu gọn" : "Xem câu hỏi"}</button>
        )}
      </div>

      {state === "needs_review" && (
        <p className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <AlertTriangle aria-hidden className="mt-0.5 h-4 w-4 shrink-0" />
          <span>
            Cả lớp được chấm theo {drafts.length} câu dưới đây. Hãy đối chiếu với tệp đề, sửa chỗ đọc sai rồi xác nhận. Chưa xác nhận thì chưa công bố điểm được.
          </span>
        </p>
      )}

      {(open || dirty) && (
        <>
          {withoutAnswer > 0 && (
            <p className="text-sm text-slate-600">{withoutAnswer} câu chưa có đáp án. AI phải tự giải nên dễ chấm sai, thầy cô nên nhập đáp án trước khi xác nhận.</p>
          )}
          <ol className="space-y-3">
            {drafts.map((draft) => (
              <li key={draft.key} className="rounded-lg border border-slate-200 p-4 text-sm">
                {editing.has(draft.key)
                  ? <QuestionForm draft={draft} disabled={busy} canDelete={drafts.length > 1}
                      onChange={(next) => update(draft.key, next)}
                      onDelete={() => setDrafts((current) => current.filter(({ key }) => key !== draft.key))}
                      onClose={() => setEditing((current) => { const next = new Set(current); next.delete(draft.key); return next; })} />
                  : <QuestionView draft={draft} onEdit={published > 0 || busy ? undefined : () => setEditing((current) => new Set(current).add(draft.key))} />}
              </li>
            ))}
          </ol>
          {published > 0
            ? <p className="text-sm text-slate-600">Đã công bố {published} bài nên không sửa câu hỏi được. Muốn sửa, hãy gỡ công bố các bài đó.</p>
            : (
              <div className="flex flex-wrap items-center justify-between gap-3">
                <button type="button" disabled={busy || drafts.length >= 60} onClick={add} className={secondary}><Plus aria-hidden className="h-4 w-4" />Thêm câu</button>
                {(dirty || state === "needs_review") && (
                  <button type="button" disabled={busy} onClick={() => { setError(""); if (dirty && graded > 0) setConfirming(true); else void save(false); }}
                    className="min-h-11 rounded-lg bg-ink-600 px-4 text-sm font-semibold text-white hover:bg-ink-700 disabled:opacity-50">
                    {busy ? "Đang lưu…" : dirty ? "Lưu và xác nhận" : "Xác nhận câu hỏi đúng với đề"}
                  </button>
                )}
              </div>
            )}
          {error && !confirming && <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">{error}</p>}
        </>
      )}

      {confirming && (
        <ConfirmDialog title={`Chấm lại ${graded} bài?`} confirmLabel="Lưu và chấm lại" busyLabel="Đang lưu…" busy={busy} error={error}
          onConfirm={() => save(true)} onCancel={() => setConfirming(false)}>
          <p>{graded} bài đã được chấm theo câu hỏi cũ. Nếu nội dung câu hỏi hoặc đáp án thay đổi, các bài này được chấm lại từ đầu.</p>
          <p>Kết quả và điểm thầy cô đã sửa ở các bài đó sẽ mất. Nhận xét chung được giữ lại.</p>
        </ConfirmDialog>
      )}
    </section>
  );
}

function QuestionView({ draft, onEdit }: { draft: Draft; onEdit?: () => void }) {
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="min-w-0 break-words font-semibold text-slate-900">{draft.label}</h3>
        <span className="text-xs text-slate-500">{questionFormats.find(({ key }) => key === draft.question_type)?.title}</span>
        {onEdit && (
          <button type="button" onClick={onEdit} aria-label={`Sửa ${draft.label}`} className="ml-auto inline-flex min-h-11 items-center gap-1.5 rounded-lg px-3 font-medium text-ink-700 hover:bg-ink-50">
            <Pencil aria-hidden className="h-4 w-4" />Sửa
          </button>
        )}
      </div>
      <MathMarkdown content={draft.text} className="overflow-x-auto" />
      {draft.diagram_description && <p className="whitespace-pre-wrap break-words text-slate-600"><strong className="font-medium">Hình vẽ: </strong>{draft.diagram_description}</p>}
      {draft.options.length > 0 && (
        <ul aria-label="Các phương án" className="grid gap-2 sm:grid-cols-2">
          {draft.options.map(({ label, text }) => (
            <li key={label} className="flex items-baseline gap-2 rounded-md border border-slate-200 px-3 py-2"><strong>{label}.</strong><MathMarkdown content={text} className="min-w-0" /></li>
          ))}
        </ul>
      )}
      <div className="rounded-lg bg-slate-50 p-3">
        <h4 className="text-xs font-semibold text-slate-500">Đáp án</h4>
        {draft.reference_answer
          ? <MathMarkdown content={draft.reference_answer} className="mt-1 overflow-x-auto" />
          : <p className="mt-1 text-slate-500">Chưa có</p>}
      </div>
    </div>
  );
}

function QuestionForm({ draft, disabled, canDelete, onChange, onDelete, onClose }: {
  draft: Draft; disabled: boolean; canDelete: boolean;
  onChange: (next: Partial<ExamQuestion>) => void; onDelete: () => void; onClose: () => void;
}) {
  const isChoice = draft.question_type === "multiple_choice";

  function changeType(question_type: QuestionType) {
    const choice = question_type === "multiple_choice";
    onChange({
      question_type,
      options: choice ? draft.options : [],
      reference_answer: choice !== isChoice ? null : draft.reference_answer,
    });
  }

  function changeOption(label: OptionLabel, text: string) {
    const rest = draft.options.filter((option) => option.label !== label);
    // Xóa hết chữ nghĩa là câu không có phương án này.
    const options = text ? [...rest, { label, text }].sort((a, b) => a.label.localeCompare(b.label)) : rest;
    onChange({ options, reference_answer: !text && draft.reference_answer === label ? null : draft.reference_answer });
  }

  return (
    <fieldset disabled={disabled} className="space-y-3">
      <legend className="sr-only">Sửa {draft.label}</legend>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block"><span className="font-medium text-slate-700">Tên câu trên đề</span>
          <input value={draft.label} maxLength={200} onChange={(event) => onChange({ label: event.target.value })} className={field} />
        </label>
        <label className="block"><span className="font-medium text-slate-700">Dạng câu</span>
          <select value={draft.question_type} onChange={(event) => changeType(event.target.value as QuestionType)} className={field}>
            {questionFormats.map(({ key, title }) => <option key={key} value={key}>{title}</option>)}
          </select>
        </label>
      </div>
      <label className="block"><span className="font-medium text-slate-700">Nội dung câu hỏi</span>
        <textarea rows={4} maxLength={10000} value={draft.text} onChange={(event) => onChange({ text: event.target.value })} className={field} />
        <span className="text-xs text-slate-500">Công thức đặt giữa hai dấu $, ví dụ $\frac{"{1}{2}"}$.</span>
      </label>
      {isChoice && (
        <div className="grid gap-3 sm:grid-cols-2">
          {optionLabels.map((label) => {
            const option = draft.options.find((item) => item.label === label);
            return (
              <label key={label} className="block"><span className="font-medium text-slate-700">Phương án {label}</span>
                <input value={option?.text ?? ""} maxLength={2000} onChange={(event) => changeOption(label, event.target.value)} className={field} />
              </label>
            );
          })}
        </div>
      )}
      <label className="block"><span className="font-medium text-slate-700">Mô tả hình vẽ, bảng số liệu (nếu có)</span>
        <textarea rows={2} maxLength={5000} value={draft.diagram_description} onChange={(event) => onChange({ diagram_description: event.target.value })} className={field} />
      </label>
      <label className="block"><span className="font-medium text-slate-700">{isChoice ? "Đáp án" : "Đáp án, có thể kèm hướng dẫn chấm"}</span>
        {isChoice
          ? (
            <select value={draft.reference_answer ?? ""} onChange={(event) => onChange({ reference_answer: event.target.value || null })} className={field}>
              <option value="">Chưa có</option>
              {draft.options.map(({ label }) => <option key={label} value={label}>{label}</option>)}
            </select>
          )
          : <textarea rows={2} maxLength={10000} value={draft.reference_answer ?? ""} onChange={(event) => onChange({ reference_answer: event.target.value || null })} className={field} />}
      </label>
      <div className="flex flex-wrap justify-between gap-2">
        <button type="button" disabled={!canDelete} onClick={onDelete} className="inline-flex min-h-11 items-center gap-1.5 rounded-lg px-3 font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50">
          <Trash2 aria-hidden className="h-4 w-4" />Bỏ câu này
        </button>
        <button type="button" onClick={onClose} className={secondary}>Xem lại</button>
      </div>
    </fieldset>
  );
}
