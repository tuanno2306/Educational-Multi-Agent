"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, Camera, Check, CheckCircle2, ExternalLink, Laptop, LoaderCircle } from "lucide-react";
import { useAuth } from "@/components/AuthProvider";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { PaperUpload } from "@/components/student/PaperUpload";
import { QuestionCard, questionAnchor } from "@/components/student/QuestionCard";
import { api, ApiError, studentSubmissionExamUrl, studentSubmissionFileUrl } from "@/lib/api";
import { describeDue, formatDateTime, formatScore } from "@/lib/assignments";
import { canNavigate } from "@/lib/navigation-guard";
import type { StudentAnswers, StudentQuestion, StudentSubmission } from "@/lib/types";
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
          <LoaderCircle className="h-5 w-5 animate-spin text-blue-600" />Đang mở bài…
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
              className="min-h-12 rounded-xl bg-blue-600 px-5 font-semibold text-white hover:bg-blue-700">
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
    <div className="mx-auto max-w-3xl space-y-5 px-4 py-5 text-base text-slate-800 sm:px-6">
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
        <p className="whitespace-pre-wrap break-words rounded-xl bg-slate-50 px-4 py-3"><strong className="font-semibold">Thầy cô dặn: </strong>{submission.instructions}</p>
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
          className="inline-flex min-h-12 w-full items-center justify-center gap-2 rounded-xl bg-blue-600 px-5 text-base font-semibold text-white hover:bg-blue-700 sm:w-auto"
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
  const { result } = submission;
  const isPaper = submission.mode === "paper";
  const fileUrl = submission.has_file ? studentSubmissionFileUrl(submission.submission_id) : null;
  const results = new Map(result?.questions.map((item) => [item.exercise_id, item]));
  const right = result?.questions.filter(({ correctness }) => correctness === "correct").length ?? 0;
  const submittedAt = submission.submitted_at && `Nộp lúc ${formatDateTime(submission.submitted_at)}${submission.is_late ? " (nộp muộn)" : ""}. `;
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
  return (
    <>
      {result ? (
        <section aria-labelledby="result-heading" className="space-y-3 rounded-2xl border border-blue-200 bg-blue-50 p-5">
          <h2 id="result-heading" className="text-lg font-semibold text-slate-900">Thầy cô đã trả bài</h2>
          {result.score !== null && (
            <p className="text-slate-700">Điểm của em: <strong className="text-3xl font-semibold text-blue-700">{formatScore(result.score)}</strong>/10</p>
          )}
          {result.questions.length > 0 && (
            <p>
              {right === result.questions.length ? `Em làm đúng cả ${right} câu, giỏi lắm!`
                : right > 0 ? `Em làm đúng ${right}/${result.questions.length} câu. Em xem lại các câu còn lại nhé.`
                : submission.kind === "exam"
                  ? "Bài này hơi khó. Em xem lại nhận xét từng câu rồi thử làm lại nhé."
                  : "Bài này hơi khó. Em xem lời giải từng câu rồi thử làm lại nhé."}
            </p>
          )}
          {result.teacher_comment && (
            <p className="whitespace-pre-wrap break-words rounded-xl bg-white px-4 py-3"><strong className="font-semibold">Thầy cô nhận xét: </strong>{result.teacher_comment}</p>
          )}
          {submittedAt && <p className="text-slate-600">{submittedAt}</p>}
          {fileUrl && (
            <a
              href={fileUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex min-h-11 items-center gap-2 rounded-xl border border-blue-300 bg-white px-4 font-semibold text-blue-800 hover:bg-blue-50"
            >
              <ExternalLink aria-hidden className="h-4 w-4 shrink-0" />
              Xem bài em đã nộp
            </a>
          )}
        </section>
      ) : (
        <div role="status" className="flex items-start gap-3 rounded-2xl border border-emerald-200 bg-emerald-50 p-5 text-emerald-900">
          <CheckCircle2 aria-hidden className="mt-0.5 h-6 w-6 shrink-0" />
          <div className="min-w-0 space-y-2">
            <p className="text-lg font-semibold">Em đã nộp bài rồi!</p>
            <p>{submittedAt}Khi thầy cô chấm xong, kết quả sẽ hiện ở mục “Bài của em”.</p>
            {fileUrl && (
              <a
                href={fileUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex min-h-11 items-center gap-2 rounded-xl border border-emerald-300 bg-white px-4 font-semibold text-emerald-900 hover:bg-emerald-100/60"
              >
                <ExternalLink aria-hidden className="h-4 w-4 shrink-0" />
                Xem bài em đã nộp
              </a>
            )}
          </div>
        </div>
      )}
      <WorkHeader submission={submission} />
      <ExamPromptCard submission={submission} />
      {(!isPaper || Boolean(result)) && displayQuestions.map((question) => (
        <QuestionCard
          key={question.exercise_id}
          question={question}
          value={isPaper ? "" : (submission.answers[question.exercise_id] ?? "")}
          readOnly
          hideAnswer={isPaper}
          result={results.get(question.exercise_id)}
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
        <button type="button" onClick={onSave} className="min-h-11 font-semibold text-blue-700 underline">Lưu ngay</button>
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
  const blank = questions.filter(({ exercise_id }) => !isAnswered(exercise_id));
  const answeredCount = questions.length - blank.length;

  function selectMode(next: "online" | "paper") {
    if (next === workMode || submitting) return;
    if (next === "paper") saveNow();
    setWorkMode(next);
  }

  function jumpTo(number: number) {
    const card = document.getElementById(questionAnchor(number));
    card?.scrollIntoView({ block: "start" });
    card?.focus({ preventScroll: true });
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

      <div role="group" aria-label="Chọn cách làm bài" className="grid grid-cols-1 gap-2 rounded-2xl border border-slate-200 bg-slate-50 p-1.5 sm:grid-cols-2">
        <button
          type="button"
          aria-pressed={workMode === "online"}
          disabled={submitting}
          onClick={() => selectMode("online")}
          className={`inline-flex min-h-11 items-center justify-center gap-2 rounded-xl px-4 text-base font-semibold transition-colors ${
            workMode === "online"
              ? "bg-white text-blue-700 shadow-sm ring-1 ring-blue-200"
              : "text-slate-700 hover:bg-white/60"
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
          className={`inline-flex min-h-11 items-center justify-center gap-2 rounded-xl px-4 text-base font-semibold transition-colors ${
            workMode === "paper"
              ? "bg-white text-blue-700 shadow-sm ring-1 ring-blue-200"
              : "text-slate-700 hover:bg-white/60"
          }`}
        >
          <Camera aria-hidden className="h-5 w-5 shrink-0" />
          <span>Làm ra giấy rồi chụp ảnh</span>
        </button>
      </div>

      <div className={workMode === "online" ? "space-y-5" : "hidden"}>
        <div className="sticky top-[55px] z-20 -mx-4 space-y-2 border-b border-slate-200 bg-white px-4 py-2 sm:-mx-6 sm:px-6 lg:top-0">
          <div className="flex min-h-11 flex-wrap items-center justify-between gap-x-4">
            <p className="font-semibold text-slate-900">Đã làm {answeredCount}/{questions.length} câu</p>
            <SaveStatus status={status} onSave={saveNow} />
          </div>
          <nav aria-label="Các câu hỏi" className="flex gap-2 overflow-x-auto p-0.5">
            {questions.map(({ exercise_id, number }) => {
              const done = isAnswered(exercise_id);
              return (
                <button key={exercise_id} type="button" onClick={() => jumpTo(number)} aria-label={`Câu ${number}, ${done ? "đã làm" : "chưa làm"}`}
                  className={`relative h-11 w-11 shrink-0 rounded-xl border text-base font-semibold focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 ${
                    done ? "border-emerald-300 bg-emerald-50 text-emerald-800" : "border-slate-300 bg-white text-slate-700"
                  }`}>
                  {number}
                  {done && <Check aria-hidden strokeWidth={3} className="absolute right-0.5 top-0.5 h-3 w-3" />}
                </button>
              );
            })}
          </nav>
        </div>

        {questions.map((question) => (
          <QuestionCard key={question.exercise_id} question={question} value={answers[question.exercise_id] ?? ""}
            disabled={submitting} onChange={setAnswer} />
        ))}

        <button type="button" onClick={() => { setSubmitError(""); setConfirming(true); }}
          className="min-h-14 w-full rounded-2xl bg-blue-600 px-6 text-lg font-semibold text-white hover:bg-blue-700">
          Nộp bài
        </button>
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
