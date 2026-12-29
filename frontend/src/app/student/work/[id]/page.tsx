"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowLeft, Camera, Check, ExternalLink, Laptop, LoaderCircle } from "lucide-react";
import { useAuth } from "@/components/AuthProvider";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { PaperUpload } from "@/components/student/PaperUpload";
import { QuestionCard } from "@/components/student/QuestionCard";
import { MarkGroup, ScoreBox, type MarkedQuestion } from "@/components/student/ScoreBox";
import { api, ApiError, studentSubmissionExamUrl, studentSubmissionFileUrl } from "@/lib/api";
import { describeDue, formatDateTime } from "@/lib/assignments";
import { canNavigate } from "@/lib/navigation-guard";
import type { StudentAnswers, StudentQuestion, StudentQuestionResult, StudentSubmission } from "@/lib/types";
import { clearLocalDraft, readLocalDraft, useDraft, type DraftStatus, type LocalDraft } from "@/lib/useDraft";

const isEditable = ({ status }: StudentSubmission) => status === "assigned" || status === "in_progress";
const timeFormat = new Intl.DateTimeFormat("vi-VN", { hour: "2-digit", minute: "2-digit" });

function sameAnswers(a: StudentAnswers, b: StudentAnswers, ids: string[]) {
  return ids.every((id) => (a[id] ?? "") === (b[id] ?? ""));
}

export default function StudentWorkPage() {
  const { id } = useParams<{ id: string }>();
  const { user } = useAuth();
  const [submission, setSubmission] = useState<StudentSubmission | null>(null);
  const [localDraft, setLocalDraft] = useState<LocalDraft | null>(null);
  const [restored, setRestored] = useState<StudentAnswers | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [tick, setTick] = useState(0);
  const userId = user?.id ?? "";

  useEffect(() => {
    const controller = new AbortController();
    setSubmission(null);
    setError("");
    setRestored(null);
    api.getStudentSubmission(id, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        const ids = result.questions.map((question) => question.exercise_id);
        const local = readLocalDraft(userId, id, ids);
        const useful = local !== null && isEditable(result) && !sameAnswers(local.answers, result.answers, ids);
        if (local && !useful) clearLocalDraft(userId, id);
        setLocalDraft(useful ? local : null);
        setSubmission(result);
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Chưa tải được bài.");
      });
    return () => controller.abort();
  }, [id, userId, tick]);

  const reload = useCallback((message: string) => {
    setNotice(message);
    setTick((n) => n + 1);
  }, []);
  const onClosed = useCallback(() => reload("Bài này đã được nộp hoặc thầy cô đã thu hồi, nên không sửa được nữa."), [reload]);

  if (error) {
    return (
      <Shell>
        {notice && <Notice>{notice}</Notice>}
        <div role="alert" className="space-y-3 rounded-2xl border border-rose-200 bg-rose-50 p-5 text-rose-700">
          <p>{error}</p>
          <button type="button" onClick={() => setTick((n) => n + 1)} className="min-h-11 rounded-lg border border-rose-300 bg-white px-4 font-medium">Thử lại</button>
        </div>
      </Shell>
    );
  }
  if (!submission) {
    return (
      <Shell>
        <p role="status" className="flex items-center gap-2 py-8 text-slate-600">
          <LoaderCircle className="h-5 w-5 animate-spin text-ink-600" />Đang mở bài…
        </p>
      </Shell>
    );
  }
  if (!isEditable(submission)) return <Shell>{notice && <Notice>{notice}</Notice>}<SubmittedWork submission={submission} /></Shell>;
  if (submission.kind === "exam") {
    return (
      <Shell>
        {notice && <Notice>{notice}</Notice>}
        <WorkHeader submission={submission} />
        <ExamPromptCard submission={submission} />
        <PaperUpload
          key={`${submission.submission_id}:${tick}`}
          submissionId={submission.submission_id}
          onlineAnsweredCount={0}
          onClosed={onClosed}
          onSubmitted={() => reload("")}
        />
      </Shell>
    );
  }
  if (submission.questions.length === 0) {
    return (
      <Shell>
        <WorkHeader submission={submission} />
        <p className="rounded-2xl bg-slate-50 p-5">Bài này chưa có câu hỏi nào. Em báo thầy cô nhé.</p>
      </Shell>
    );
  }
  if (localDraft && !restored) {
    return (
      <Shell>
        <section aria-labelledby="restore-heading" className="space-y-4 rounded-2xl border border-amber-200 bg-amber-50 p-5">
          <h1 id="restore-heading" className="text-xl font-semibold text-slate-900">Có bài làm chưa kịp lưu</h1>
          <p>Máy này còn giữ bài em làm lúc {formatDateTime(new Date(localDraft.at).toISOString())}, khác với bản đã lưu trên hệ thống. Em muốn làm tiếp bản nào?</p>
          <div className="flex flex-wrap gap-3">
            <button type="button" onClick={() => setRestored(localDraft.answers)}
              className="min-h-12 rounded-xl bg-ink-600 px-5 font-semibold text-white hover:bg-ink-700">
              Bản trên máy này ({countAnswered(submission, localDraft.answers)} câu)
            </button>
            <button type="button" onClick={() => { clearLocalDraft(userId, id); setLocalDraft(null); }}
              className="min-h-12 rounded-xl border border-slate-300 bg-white px-5 font-semibold text-slate-800 hover:bg-slate-50">
              Bản trên hệ thống ({countAnswered(submission, submission.answers)} câu)
            </button>
          </div>
        </section>
      </Shell>
    );
  }
  return (
    <WorkEditor key={`${submission.submission_id}:${tick}`} submission={submission} userId={userId} restored={restored}
      onClosed={onClosed} onSubmitted={() => reload("")} />
  );
}

function countAnswered(submission: StudentSubmission, answers: StudentAnswers) {
  return submission.questions.filter(({ exercise_id }) => answers[exercise_id]?.trim()).length;
}

function Shell({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  return (
    <div className="mx-auto max-w-3xl space-y-4 px-4 pt-3 text-base text-slate-800 sm:px-6">
      <Link
        href="/student"
        onClick={async (event) => {
          event.preventDefault();
          if (await canNavigate()) router.push("/student");
        }}
        className="inline-flex min-h-11 items-center gap-1.5 font-medium text-slate-600 hover:text-slate-900"
      >
        <ArrowLeft className="h-5 w-5" />Bài của em
      </Link>
      {children}
    </div>
  );
}

function Notice({ children }: { children: React.ReactNode }) {
  return <p role="status" className="rounded-2xl border border-amber-200 bg-amber-50 px-4 py-3">{children}</p>;
}

function WorkHeader({ submission }: { submission: StudentSubmission }) {
  const due = submission.due_at ? describeDue(submission.due_at, Date.now()) : null;
  return (
    <header className="space-y-2">
      <h1 className="break-words text-2xl font-semibold tracking-tight text-slate-900">{submission.title}</h1>
      {due && submission.due_at && isEditable(submission) && (
        <p className={due.overdue ? "text-rose-700" : "text-slate-600"}>
          {due.text} · hạn {formatDateTime(submission.due_at)}
          {due.overdue && ". Em vẫn nộp được, bài sẽ ghi là nộp muộn."}
        </p>
      )}
      {submission.instructions && (
        <p className="whitespace-pre-wrap break-words rounded-xl border border-slate-200 bg-white px-4 py-3"><strong className="font-semibold">Thầy cô dặn: </strong>{submission.instructions}</p>
      )}
    </header>
  );
}

function ExamPromptCard({ submission }: { submission: StudentSubmission }) {
  if (submission.kind !== "exam" || !submission.has_exam_file) return null;
  const examUrl = studentSubmissionExamUrl(submission.submission_id);
  return (
    <section aria-labelledby="exam-paper-heading" className="space-y-3 rounded-2xl border border-slate-200 bg-white p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="exam-paper-heading" className="text-lg font-semibold text-slate-900">Đề bài</h2>
        <a
          href={examUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex min-h-12 w-full items-center justify-center gap-2 rounded-xl bg-ink-600 px-5 text-base font-semibold text-white hover:bg-ink-700 sm:w-auto"
        >
          <ExternalLink aria-hidden className="h-5 w-5 shrink-0" />
          Mở đề
        </a>
      </div>
      <iframe
        src={examUrl}
        title={`Đề bài: ${submission.title}`}
        className="hidden h-[70vh] min-h-[420px] w-full rounded-xl border border-slate-200 bg-slate-50 md:block"
      />
    </section>
  );
}

function SubmittedWork({ submission }: { submission: StudentSubmission }) {
  const { result, preliminary } = submission;
  const isPaper = submission.mode === "paper";
  const fileUrl = submission.has_file ? studentSubmissionFileUrl(submission.submission_id) : null;
  const results = new Map<string, StudentQuestionResult>(
    result?.questions.map((item) => [item.exercise_id, item])
      ?? preliminary?.questions.map((item) => [item.exercise_id, { ...item, feedback: "" }]),
  );
  const submittedAt = submission.submitted_at && `Nộp lúc ${formatDateTime(submission.submitted_at)}${submission.is_late ? " (nộp muộn)" : ""}`;
  const displayQuestions: StudentQuestion[] = submission.kind === "exam"
    ? (result?.questions ?? []).map((item, index) => ({
        exercise_id: item.exercise_id,
        number: item.number ?? index + 1,
        label: item.label,
        question: item.question ?? "",
        options: item.options ?? undefined,
        hints: [],
      }))
    : submission.questions;
  const showQuestions = !isPaper || Boolean(result);
  const mark = (question: StudentQuestion): MarkedQuestion => ({
    number: question.number, mark: results.get(question.exercise_id)?.correctness ?? "pending",
  });
  const isChoice = (question: StudentQuestion) => Boolean(question.options && Object.keys(question.options).length);
  const choices = showQuestions ? displayQuestions.filter(isChoice).map(mark) : [];
  const others = showQuestions ? displayQuestions.filter((question) => !isChoice(question)).map(mark) : [];
  const review = preliminary && preliminary.correct < preliminary.total
    ? "Đáp án và lời giải sẽ mở khi thầy cô trả bài." : undefined;
  return (
    <>
      <div role={result ? undefined : "status"}>
        <p className="text-2xl font-semibold text-slate-900">{result ? "Thầy cô đã trả bài" : "Em đã nộp bài"}</p>
        {submittedAt && <p className="text-slate-500">{submittedAt}</p>}
      </div>
      <ScoreBox returned={Boolean(result)} score={result?.score ?? null} comment={result?.teacher_comment ?? null} />
      <MarkGroup title="Trắc nghiệm" questions={choices} note={review} />
      <MarkGroup title={choices.length > 0 ? "Các câu còn lại" : "Kết quả từng câu"} questions={others} />
      {fileUrl && (
        <a href={fileUrl} target="_blank" rel="noopener noreferrer"
          className="inline-flex min-h-12 w-full items-center justify-center gap-2 rounded-xl border border-slate-200 bg-white px-4 font-semibold text-slate-900 hover:bg-slate-50">
          <ExternalLink aria-hidden className="h-4 w-4 shrink-0" />Xem bài em đã nộp
        </a>
      )}
      <WorkHeader submission={submission} />
      <ExamPromptCard submission={submission} />
      {showQuestions && displayQuestions.map((question) => (
        <QuestionCard
          key={question.exercise_id}
          question={question}
          value={isPaper ? "" : (submission.answers[question.exercise_id] ?? "")}
          readOnly
          hideAnswer={isPaper}
          result={results.get(question.exercise_id)}
          pending={Boolean(preliminary)}
        />
      ))}
    </>
  );
}

function SaveStatus({ status, onSave }: { status: DraftStatus; onSave: () => void }) {
  const text =
    status.kind === "saved" ? `Đã lưu lúc ${timeFormat.format(status.at)}`
    : status.kind === "saving" ? "Đang lưu…"
    : status.kind === "pending" ? "Chưa lưu"
    : status.kind === "retrying" ? "Chưa lưu được, sẽ thử lại"
    : status.kind === "blocked" ? `Chưa lưu được. ${status.message}`
    : "Bài tự lưu khi em làm";
  const failed = status.kind === "retrying" || status.kind === "blocked";
  return (
    <span className="flex flex-wrap items-center justify-end gap-x-3">
      <span role="status" className={failed ? "font-medium text-rose-700" : "text-slate-600"}>{text}</span>
      {(failed || status.kind === "pending") && (
        <button type="button" onClick={onSave} className="min-h-11 font-semibold text-ink-700 underline">Lưu ngay</button>
      )}
    </span>
  );
}

function WorkEditor({ submission, userId, restored, onClosed, onSubmitted }: {
  submission: StudentSubmission; userId: string; restored: StudentAnswers | null; onClosed: () => void; onSubmitted: () => void;
}) {
  const { questions } = submission;
  const { answers, status, setAnswer, submit, saveNow } = useDraft({
    submissionId: submission.submission_id, userId, savedAnswers: submission.answers, restored, onClosed,
  });
  const [workMode, setWorkMode] = useState<"online" | "paper">("online");
  const [confirming, setConfirming] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState("");
  const isAnswered = (exerciseId: string) => Boolean(answers[exerciseId]?.trim());
  const [index, setIndex] = useState(0);
  const question = questions[index];
  const panel = useRef<HTMLDivElement>(null);
  const moved = useRef(false);
  useEffect(() => {
    if (!moved.current) return;
    window.scrollTo(0, 0);
    panel.current?.querySelector<HTMLElement>("section")?.focus({ preventScroll: true });
  }, [index]);
  const blank = questions.filter(({ exercise_id }) => !isAnswered(exercise_id));
  const answeredCount = questions.length - blank.length;

  function selectMode(next: "online" | "paper") {
    if (next === workMode || submitting) return;
    if (next === "paper") saveNow();
    setWorkMode(next);
  }

  function goTo(next: number) {
    moved.current = true;
    setIndex(next);
  }

  function askSubmit() {
    setSubmitError("");
    setConfirming(true);
  }

  async function handleSubmit() {
    setSubmitting(true);
    setSubmitError("");
    try {
      await submit();
      window.scrollTo(0, 0);
      onSubmitted();
    } catch (e) {
      if (e instanceof ApiError && (e.status === 409 || e.status === 404)) {
        onClosed();
        return;
      }
      setSubmitError(e instanceof ApiError ? e.message : "Chưa nộp được vì mất kết nối. Bài làm vẫn còn nguyên, em thử lại nhé.");
      setSubmitting(false);
    }
  }

  return (
    <Shell>
      <WorkHeader submission={submission} />

      <div role="group" aria-label="Chọn cách làm bài" className="grid grid-cols-2 gap-1 rounded-xl border border-slate-200 bg-white p-1">
        <button
          type="button"
          aria-pressed={workMode === "online"}
          disabled={submitting}
          onClick={() => selectMode("online")}
          className={`inline-flex min-h-11 items-center justify-center gap-2 rounded-lg px-2 font-semibold transition-colors ${
            workMode === "online"
              ? "bg-ink-100 text-ink-600"
              : "text-slate-600 hover:bg-slate-50"
          }`}
        >
          <Laptop aria-hidden className="h-5 w-5 shrink-0" />
          <span>Làm trên máy</span>
        </button>
        <button
          type="button"
          aria-pressed={workMode === "paper"}
          disabled={submitting}
          onClick={() => selectMode("paper")}
          className={`inline-flex min-h-11 items-center justify-center gap-2 rounded-lg px-2 font-semibold transition-colors ${
            workMode === "paper"
              ? "bg-ink-100 text-ink-600"
              : "text-slate-600 hover:bg-slate-50"
          }`}
        >
          <Camera aria-hidden className="h-5 w-5 shrink-0" />
          <span>Chụp bài giấy</span>
        </button>
      </div>

      <div className={workMode === "online" ? "space-y-4" : "hidden"}>
        <div className="space-y-2">
          <nav aria-label="Các câu hỏi" className="grid grid-cols-[repeat(auto-fill,minmax(2.5rem,1fr))] gap-1">
            {questions.map(({ exercise_id, number }, position) => {
              const done = isAnswered(exercise_id);
              const current = position === index;
              return (
                <button key={exercise_id} type="button" onClick={() => goTo(position)} aria-current={current ? "step" : undefined}
                  aria-label={`Câu ${number}, ${done ? "đã làm" : "chưa làm"}`}
                  className={`relative h-11 rounded-lg border font-semibold focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ink-500 focus-visible:ring-offset-2 ${
                    current ? "border-ink-600 bg-ink-600 text-white" : done ? "border-ink-300 bg-ink-100 text-ink-600" : "border-slate-200 bg-white text-slate-500"
                  }`}>
                  {number}
                  {done && <Check aria-hidden strokeWidth={3} className="absolute right-0.5 top-0.5 h-3 w-3" />}
                </button>
              );
            })}
          </nav>
          <div className="flex min-h-11 flex-wrap items-center justify-between gap-x-4 text-sm text-slate-600">
            <p>Đã làm {answeredCount} trong {questions.length} câu</p>
            <SaveStatus status={status} onSave={saveNow} />
          </div>
        </div>

        <div ref={panel}>
          <QuestionCard key={question.exercise_id} question={question} value={answers[question.exercise_id] ?? ""}
            focused disabled={submitting} onChange={setAnswer} />
        </div>

        <div className="sticky bottom-0 z-20 -mx-4 grid grid-cols-[1fr_2fr] gap-2.5 border-t border-slate-200 bg-white px-4 py-3 sm:-mx-6 sm:px-6">
          <button type="button" disabled={index === 0} onClick={() => goTo(index - 1)}
            className="min-h-[3.25rem] rounded-xl border border-slate-200 bg-white font-semibold text-slate-900 hover:bg-slate-50 disabled:text-slate-400">
            Câu trước
          </button>
          {index < questions.length - 1 ? (
            <button type="button" onClick={() => goTo(index + 1)} className="min-h-[3.25rem] rounded-xl bg-ink-600 font-semibold text-white hover:bg-ink-700">
              Câu tiếp theo
            </button>
          ) : (
            <button type="button" onClick={askSubmit} className="min-h-[3.25rem] rounded-xl bg-ink-600 font-semibold text-white hover:bg-ink-700">
              Nộp bài
            </button>
          )}
        </div>
        {index < questions.length - 1 && (
          <button type="button" onClick={askSubmit} className="min-h-11 w-full font-semibold text-ink-600 underline underline-offset-4">Nộp bài</button>
        )}
      </div>

      <div className={workMode === "paper" ? "" : "hidden"}>
        <PaperUpload
          submissionId={submission.submission_id}
          onlineAnsweredCount={answeredCount}
          onClosed={onClosed}
          onSubmitted={onSubmitted}
        />
      </div>

      {confirming && (
        <ConfirmDialog title="Nộp bài?" confirmLabel="Nộp bài" busyLabel="Đang nộp…" cancelLabel="Làm tiếp"
          busy={submitting} error={submitError} onConfirm={handleSubmit} onCancel={() => setConfirming(false)}>
          {blank.length > 0
            ? <p>Em còn {blank.length} câu chưa làm: <strong>{blank.map(({ number }) => `câu ${number}`).join(", ")}</strong>.</p>
            : <p>Em đã làm hết {questions.length} câu.</p>}
          <p>Nộp rồi thì không sửa được nữa.</p>
        </ConfirmDialog>
      )}
    </Shell>
  );
}
