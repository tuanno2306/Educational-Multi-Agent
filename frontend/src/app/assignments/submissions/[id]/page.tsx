"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, ArrowLeft, ChevronLeft, ChevronRight, ExternalLink, LoaderCircle, Sparkles } from "lucide-react";
import { AssessmentRunCard } from "@/components/AssessmentRunCard";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { GradedQuestion, type QuestionEdit } from "@/components/GradedQuestion";
import { PracticeConfigFields, isValidPracticeConfig, practiceConfigTotal } from "@/components/PracticeConfigFields";
import { api, assignmentSubmissionFileUrl } from "@/lib/api";
import { formatDateTime, formatScore, hasWork, isBeingGraded, submissionStatusMeta } from "@/lib/assignments";
import { defaultPracticeConfig } from "@/lib/generator";
import { parseScore, suggestScore } from "@/lib/grading";
import { canNavigate, registerNavigationGuard } from "@/lib/navigation-guard";
import type { AssessmentRunResult, AssignmentSubmission, PracticeConfig, SubmissionDetail, SubmissionReviewInput } from "@/lib/types";
import { usePolling } from "@/lib/usePolling";

type Action = "save" | "publish" | "unpublish" | "regrade";

const messageOf = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback);

export default function SubmissionPage() {
  const { id } = useParams<{ id: string }>();
  const [submission, setSubmission] = useState<SubmissionDetail | null>(null);
  const [siblings, setSiblings] = useState<AssignmentSubmission[]>([]);
  const [error, setError] = useState("");
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setSubmission(null);
    setError("");
    api.getSubmission(id, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setSubmission(result);
        // Danh sách bài trước/sau chỉ để tiện chuyển bài; không tải được thì vẫn chấm bình thường.
        api.getAssignment(result.assignment_id, controller.signal)
          .then(({ submissions }) => { if (!controller.signal.aborted) setSiblings(submissions.filter(({ status }) => hasWork(status))); })
          .catch(() => undefined);
      })
      .catch((e: unknown) => { if (!controller.signal.aborted) setError(messageOf(e, "Không tải được bài làm.")); });
    return () => controller.abort();
  }, [id, tick]);

  usePolling(submission !== null && isBeingGraded(submission.status), async (signal) => {
    const result = await api.getSubmission(id, signal);
    if (!signal.aborted) setSubmission(result);
  });

  if (error) {
    return (
      <div className="mx-auto max-w-6xl space-y-4 px-5 py-6 lg:px-8">
        <Link href="/assignments" className="inline-flex items-center gap-1.5 text-sm font-medium text-slate-600 hover:text-slate-900">
          <ArrowLeft className="h-4 w-4" />Danh sách bài giao
        </Link>
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          <span>{error}</span>
          <button type="button" onClick={() => setTick((n) => n + 1)} className="rounded-md border border-rose-300 bg-white px-2.5 py-1 text-xs font-medium">Thử lại</button>
        </div>
      </div>
    );
  }
  if (!submission) {
    return (
      <p role="status" className="mx-auto flex max-w-6xl items-center gap-2 px-5 py-10 text-sm text-slate-500 lg:px-8">
        <LoaderCircle className="h-4 w-4 animate-spin text-ink-600" />Đang tải bài làm…
      </p>
    );
  }
  // Trạng thái đổi thì dựng lại phần chỉnh sửa từ dữ liệu mới của máy chủ.
  return <Review key={`${submission.id}:${submission.status}`} submission={submission} siblings={siblings} onChange={setSubmission} />;
}

function Review({ submission, siblings, onChange }: {
  submission: SubmissionDetail; siblings: AssignmentSubmission[]; onChange: (next: SubmissionDetail) => void;
}) {
  const router = useRouter();
  const editable = submission.status === "graded";
  const [edits, setEdits] = useState<Record<string, QuestionEdit>>({});
  // null: đi theo điểm gợi ý.
  const [manualScore, setManualScore] = useState<string | null>(() => savedManualScore(submission));
  const [comment, setComment] = useState(submission.teacher_comment ?? "");
  const [busy, setBusy] = useState<Action | null>(null);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const [proposing, setProposing] = useState(false);
  const [proposeNotice, setProposeNotice] = useState("");
  const [proposeError, setProposeError] = useState("");
  const proposingRef = useRef(false);
  const [confirming, setConfirming] = useState<Exclude<Action, "save"> | null>(null);

  // Câu chưa rõ lên đầu. Giữ nguyên thứ tự trong lúc sửa để câu đang xem không nhảy chỗ.
  const [order] = useState(() => {
    const ids = submission.questions.map(({ exercise_id, result }) => ({ exercise_id, unknown: result?.correctness === "unknown" }));
    return [...ids.filter((q) => q.unknown), ...ids.filter((q) => !q.unknown)].map((q) => q.exercise_id);
  });
  const questions = useMemo(() => {
    const byId = new Map(submission.questions.map((question) => [question.exercise_id, question]));
    return order.flatMap((exerciseId) => byId.get(exerciseId) ?? []);
  }, [order, submission.questions]);

  const marks = submission.questions.flatMap(({ exercise_id, result }) => (result ? [edits[exercise_id]?.correctness ?? result.correctness] : []));
  const undecided = marks.filter((mark) => mark === "unknown").length;
  const suggested = suggestScore(marks);
  const score = manualScore === null ? suggested : parseScore(manualScore);
  const scoreInvalid = manualScore !== null && score === null;
  const dirty = editable && (Object.keys(edits).length > 0 || comment.trim() !== (submission.teacher_comment ?? "")
    || (manualScore ?? "") !== (savedManualScore(submission) ?? ""));

  const edit = useCallback((exerciseId: string, next: QuestionEdit | null) => {
    setSaved(false);
    setEdits((current) => {
      const { [exerciseId]: _previous, ...rest } = current;
      return next ? { ...rest, [exerciseId]: next } : rest;
    });
  }, []);

  useEffect(() => {
    if (!dirty) return;
    const removeGuard = registerNavigationGuard(async () => window.confirm("Phần chỉnh sửa chưa lưu sẽ mất. Vẫn rời trang?"));
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", beforeUnload);
    return () => { removeGuard(); window.removeEventListener("beforeunload", beforeUnload); };
  }, [dirty]);

  async function go(event: React.MouseEvent, href: string) {
    event.preventDefault();
    if (await canNavigate()) router.push(href);
  }

  function reviewInput(): SubmissionReviewInput {
    return {
      questions: Object.entries(edits).flatMap(([exercise_id, { correctness, feedback }]) =>
        correctness === "unknown" ? [] : [{ exercise_id, correctness, feedback }]),
      score: manualScore === null ? null : score,
      teacher_comment: comment,
    };
  }

  async function run(action: Action) {
    setBusy(action);
    setError("");
    setSaved(false);
    try {
      let next = submission;
      if (action === "save" || (action === "publish" && dirty)) {
        next = await api.reviewSubmission(submission.id, reviewInput());
        setEdits({});
        setComment(next.teacher_comment ?? "");
        setManualScore(savedManualScore(next));
        onChange(next);
      }
      if (action === "save") setSaved(true);
      else onChange(await api.changeSubmission(submission.id, action));
      setConfirming(null);
    } catch (e) {
      setError(messageOf(e, "Chưa thực hiện được. Hãy thử lại."));
    } finally {
      setBusy(null);
    }
  }

  const status = submissionStatusMeta[submission.status];
  const questionsReady = submission.kind !== "exam" || submission.questions_state === "reviewed";
  const position = siblings.findIndex((item) => item.id === submission.id);
  const previous = position > 0 ? siblings[position - 1] : null;
  const next = position >= 0 ? siblings[position + 1] ?? null : null;
  const fileUrl = submission.has_file ? assignmentSubmissionFileUrl(submission.id) : null;
  const showQuestions = submission.mode !== "paper" || marks.length > 0;
  // Câu chưa rõ mà chỉ sửa nhận xét thì chưa lưu được, vì máy chủ cần một kết luận.
  const feedbackOnUnknown = Object.values(edits).some(({ correctness }) => correctness === "unknown");

  async function proposeAbilities() {
    if (proposingRef.current) return;
    proposingRef.current = true;
    setProposing(true);
    setProposeNotice("");
    setProposeError("");
    try {
      await api.proposeSubmissionAbilities(submission.id);
      setProposeNotice("Đã xếp hàng. Đề xuất sẽ hiện ở hồ sơ học sinh.");
    } catch (e) {
      setProposeError(messageOf(e, "Chưa xếp hàng đề xuất năng lực được."));
    } finally {
      proposingRef.current = false;
      setProposing(false);
    }
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6 px-5 py-6 lg:px-8">
      <div className="flex flex-wrap items-center justify-between gap-3 text-sm font-medium">
        <Link href={`/assignments/${submission.assignment_id}`} onClick={(event) => go(event, `/assignments/${submission.assignment_id}`)}
          className="inline-flex items-center gap-1.5 text-slate-600 hover:text-slate-900">
          <ArrowLeft className="h-4 w-4" />{submission.title}
        </Link>
        {siblings.length > 1 && (
          <nav aria-label="Chuyển bài làm" className="flex items-center gap-2">
            {previous && (
              <Link href={`/assignments/submissions/${previous.id}`} onClick={(event) => go(event, `/assignments/submissions/${previous.id}`)}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-1.5 text-slate-700 hover:bg-slate-50">
                <ChevronLeft className="h-4 w-4" />{previous.full_name}
              </Link>
            )}
            {next && (
              <Link href={`/assignments/submissions/${next.id}`} onClick={(event) => go(event, `/assignments/submissions/${next.id}`)}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-1.5 text-slate-700 hover:bg-slate-50">
                {next.full_name}<ChevronRight className="h-4 w-4" />
              </Link>
            )}
          </nav>
        )}
      </div>

      <header className="space-y-1 border-b border-slate-200 pb-5">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="break-words text-2xl font-semibold text-slate-900">Bài làm của {submission.full_name}</h1>
          <span className={`rounded-full border px-2 py-0.5 text-xs font-medium ${status.badgeClass}`}>{status.label}</span>
        </div>
        <p className="text-sm text-slate-500">
          {submission.classroom_name}
          {submission.mode === "paper" && " · Nộp bài giấy"}
          {submission.submitted_at && ` · Nộp lúc ${formatDateTime(submission.submitted_at)}`}
          {submission.is_late && <span className="ml-2 font-medium text-rose-700">Nộp muộn</span>}
          {submission.published_at && ` · Công bố lúc ${formatDateTime(submission.published_at)}`}
        </p>
      </header>

      {submission.kind === "exam" && !submission.has_answer_key && (
        <p className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <AlertTriangle aria-hidden className="mt-0.5 h-4 w-4 shrink-0" />
          <span>Bài này không có tệp đáp án. Hãy kiểm tra kỹ kết quả AI chấm.</span>
        </p>
      )}
      {editable && !questionsReady && (
        <p className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <AlertTriangle aria-hidden className="mt-0.5 h-4 w-4 shrink-0" />
          <span>
            Thầy cô chưa xác nhận câu hỏi máy đọc từ đề nên chưa công bố được.{" "}
            <Link href={`/assignments/${submission.assignment_id}`} onClick={(event) => go(event, `/assignments/${submission.assignment_id}`)} className="font-semibold underline underline-offset-2">Kiểm tra câu hỏi</Link>
          </span>
        </p>
      )}
      {isBeingGraded(submission.status) && (
        <p role="status" className="flex items-center gap-2 rounded-lg border border-sky-200 bg-sky-50 px-4 py-3 text-sm text-sky-800">
          <LoaderCircle className="h-4 w-4 shrink-0 animate-spin" />
          {submission.status === "grading" ? "Đang chấm bài." : "Bài đang chờ chấm."} Trang này tự cập nhật khi chấm xong.
        </p>
      )}
      {submission.status === "failed" && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          <span>{submission.error ?? "Chấm bài bị lỗi."}{error && ` ${error}`}</span>
          <button type="button" disabled={busy !== null} onClick={() => run("regrade")}
            className="rounded-lg bg-rose-600 px-4 py-2 font-semibold text-white hover:bg-rose-700 disabled:opacity-50">
            {busy === "regrade" ? "Đang gửi…" : "Chấm lại"}
          </button>
        </div>
      )}
      {editable && undecided > 0 && (
        <p className="flex items-start gap-2 rounded-lg border border-violet-200 bg-violet-50 px-4 py-3 text-sm text-violet-800">
          <AlertTriangle aria-hidden className="mt-0.5 h-4 w-4 shrink-0" />
          Còn {undecided} câu AI chưa kết luận được. Thầy cô chọn đúng hay sai cho các câu này rồi mới công bố được.
        </p>
      )}

      {fileUrl && (
        <section aria-labelledby="paper-file-heading" className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 id="paper-file-heading" className="font-semibold text-slate-900">Tệp bài làm</h2>
            <a
              href={fileUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex min-h-11 items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3.5 text-sm font-medium text-ink-700 hover:bg-slate-50"
            >
              <ExternalLink aria-hidden className="h-4 w-4 shrink-0" />
              Mở trong tab mới
            </a>
          </div>
          <iframe
            src={fileUrl}
            title={`Bài làm của ${submission.full_name}`}
            className="h-[70vh] min-h-[420px] w-full rounded-lg border border-slate-200 bg-slate-50"
          />
        </section>
      )}

      {showQuestions && (
      <div className={marks.length > 0 ? "grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]" : ""}>
        <div className="space-y-4">
          {submission.mode === "paper" && questions.length > 0 && (
            <p className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
              Chữ máy đọc có thể sai. Hãy đối chiếu với tệp bài làm trước khi công bố.
            </p>
          )}
          {questions.map((question) => (
            <GradedQuestion key={question.exercise_id} question={question} edit={edits[question.exercise_id]}
              editable={editable && busy === null} isPaper={submission.mode === "paper"} onEdit={edit} />
          ))}
          {questions.length === 0 && !fileUrl && <p className="text-sm text-slate-500">Bài này không có câu hỏi trực tuyến.</p>}
        </div>

        {marks.length > 0 && (
          <aside aria-label="Tổng kết" className="space-y-4 rounded-xl border border-slate-200 bg-white p-4 lg:sticky lg:top-6">
            {editable ? (
              <>
                <div className="space-y-1.5">
                  <label htmlFor="score" className="block text-sm font-semibold text-slate-900">Điểm</label>
                  <div className="flex items-center gap-2">
                    <input id="score" inputMode="decimal" autoComplete="off" disabled={busy !== null}
                      value={manualScore ?? (suggested === null ? "" : formatScore(suggested))}
                      onChange={(event) => { setSaved(false); setManualScore(event.target.value); }}
                      aria-invalid={scoreInvalid} aria-describedby="score-hint"
                      className={`w-24 rounded-lg border px-3 py-2 text-lg font-semibold tabular-nums focus:outline-none focus:ring-2 focus:ring-ink-100 ${scoreInvalid ? "border-rose-400" : "border-slate-300 focus:border-ink-500"}`} />
                    <span className="text-slate-500">/10</span>
                  </div>
                  <p id="score-hint" className={`text-xs ${scoreInvalid ? "text-rose-700" : "text-slate-500"}`}>
                    {scoreInvalid ? "Nhập số từ 0 đến 10, tối đa 2 chữ số thập phân."
                      : suggested === null ? "Có điểm gợi ý sau khi mọi câu đã rõ đúng sai."
                      : `Điểm gợi ý: ${formatScore(suggested)}`}
                  </p>
                  {manualScore !== null && (
                    <button type="button" onClick={() => { setSaved(false); setManualScore(null); }} className="text-xs font-medium text-ink-700 hover:underline">Dùng điểm gợi ý</button>
                  )}
                </div>
                <div className="space-y-1.5">
                  <label htmlFor="comment" className="block text-sm font-semibold text-slate-900">Nhận xét chung</label>
                  <textarea id="comment" rows={4} maxLength={2000} value={comment} disabled={busy !== null}
                    onChange={(event) => { setSaved(false); setComment(event.target.value); }}
                    placeholder="Học sinh sẽ thấy sau khi công bố"
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-ink-500 focus:outline-none focus:ring-2 focus:ring-ink-100" />
                </div>
                {feedbackOnUnknown && <p className="text-xs text-violet-800">Câu chưa rõ cần được chọn đúng hay sai thì nhận xét mới lưu được.</p>}
                {error && !confirming && <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">{error}</p>}
                {saved && !dirty && <p role="status" className="text-sm text-emerald-700">Đã lưu.</p>}
                <div className="grid gap-2">
                  <button type="button" disabled={busy !== null || !dirty || scoreInvalid || feedbackOnUnknown} onClick={() => run("save")}
                    className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-semibold text-slate-800 hover:bg-slate-50 disabled:opacity-50">
                    {busy === "save" ? "Đang lưu…" : "Lưu"}
                  </button>
                  <button type="button" disabled={busy !== null || undecided > 0 || score === null || !questionsReady} onClick={() => { setError(""); setConfirming("publish"); }}
                    className="rounded-lg bg-ink-600 px-4 py-2 text-sm font-semibold text-white hover:bg-ink-700 disabled:opacity-50">
                    {dirty ? "Lưu và công bố" : "Công bố"}
                  </button>
                  <button type="button" disabled={busy !== null} onClick={() => { setError(""); setConfirming("regrade"); }}
                    className="px-4 py-2 text-sm font-medium text-slate-600 hover:text-slate-900 disabled:opacity-50">
                    Chấm lại từ đầu
                  </button>
                </div>
              </>
            ) : (
              <>
                <p className="text-sm text-slate-500">Điểm<strong className="ml-2 text-2xl font-semibold tabular-nums text-slate-900">{submission.score === null ? "—" : formatScore(submission.score)}</strong>/10</p>
                {submission.teacher_comment && <p className="whitespace-pre-wrap break-words text-sm text-slate-700">{submission.teacher_comment}</p>}
                {submission.status === "published" && (
                  <div className="space-y-2">
                    <button type="button" onClick={() => { setError(""); setConfirming("unpublish"); }}
                      className="min-h-11 w-full rounded-lg border border-slate-300 px-4 py-2 text-sm font-semibold text-slate-800 hover:bg-slate-50">
                      Gỡ công bố để sửa
                    </button>
                    <button
                      type="button"
                      disabled={proposing}
                      onClick={proposeAbilities}
                      className="inline-flex min-h-11 w-full items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                    >
                      {proposing && <LoaderCircle aria-hidden className="h-4 w-4 animate-spin" />}
                      {proposing ? "Đang xếp hàng…" : "Đề xuất lại năng lực"}
                    </button>
                    {proposeNotice && (
                      <p role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">
                        {proposeNotice}
                      </p>
                    )}
                    {proposeError && (
                      <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                        {proposeError}
                      </p>
                    )}
                  </div>
                )}
              </>
            )}
          </aside>
        )}
      </div>
      )}

      {submission.status === "published" && (
        <NextPlanSection submission={submission} onNavigate={go} />
      )}

      {confirming === "publish" && score !== null && (
        <ConfirmDialog title="Công bố kết quả?" confirmLabel="Công bố" busyLabel="Đang công bố…" busy={busy !== null} error={error}
          onConfirm={() => run("publish")} onCancel={() => setConfirming(null)}>
          <p>
            {submission.kind === "exam"
              ? `${submission.full_name} sẽ thấy điểm ${formatScore(score)}, nhận xét và kết quả từng câu.`
              : `${submission.full_name} sẽ thấy điểm ${formatScore(score)}, nhận xét, đáp án và lời giải.`}
          </p>
        </ConfirmDialog>
      )}
      {confirming === "unpublish" && (
        <ConfirmDialog title="Gỡ công bố?" confirmLabel="Gỡ công bố" busyLabel="Đang gỡ…" busy={busy !== null} error={error}
          onConfirm={() => run("unpublish")} onCancel={() => setConfirming(null)}>
          <p>Học sinh sẽ không còn thấy điểm cho tới khi thầy cô công bố lại.</p>
        </ConfirmDialog>
      )}
      {confirming === "regrade" && (
        <ConfirmDialog title="Chấm lại từ đầu?" confirmLabel="Chấm lại" busyLabel="Đang gửi…" danger busy={busy !== null} error={error}
          onConfirm={() => run("regrade")} onCancel={() => setConfirming(null)}>
          <p>Kết quả từng câu và điểm hiện tại sẽ bị xóa, gồm cả phần thầy cô đã sửa. Nhận xét chung đã lưu được giữ lại.</p>
        </ConfirmDialog>
      )}
    </div>
  );
}

/** Điểm khác điểm gợi ý nghĩa là giáo viên đã nhập tay. */
function savedManualScore({ score, suggested_score }: SubmissionDetail): string | null {
  return score === null || score === suggested_score ? null : formatScore(score);
}

function NextPlanSection({ submission, onNavigate }: {
  submission: SubmissionDetail;
  onNavigate: (event: React.MouseEvent, href: string) => void;
}) {
  const [config, setConfig] = useState<PracticeConfig>(() => defaultPracticeConfig());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [planResult, setPlanResult] = useState<AssessmentRunResult | null>(null);
  const [planVersion, setPlanVersion] = useState(0);
  const request = useRef<AbortController | null>(null);

  useEffect(() => {
    const abort = () => request.current?.abort();
    window.addEventListener("pagehide", abort);
    return () => {
      window.removeEventListener("pagehide", abort);
      abort();
    };
  }, []);

  const total = practiceConfigTotal(config);
  const valid = total > 0 && isValidPracticeConfig(config);

  async function createPlan() {
    if (request.current || !valid) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    try {
      const next = await api.createNextPlan(submission.id, config, controller.signal);
      if (!controller.signal.aborted) {
        setPlanResult(next);
        setPlanVersion((n) => n + 1);
      }
    } catch (e) {
      if (!controller.signal.aborted) {
        setError(messageOf(e, "Chưa lập được kế hoạch. Hãy thử lại sau ít phút."));
      }
    } finally {
      if (request.current === controller) request.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <section aria-labelledby="next-plan-heading" className="space-y-4 rounded-xl border border-slate-200 bg-white p-4 sm:p-5">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-1">
          <h2 id="next-plan-heading" className="text-base font-semibold text-slate-900">Tạo đề tiếp theo</h2>
          <p className="text-sm text-slate-600">Dựa trên các câu sai và đúng một phần đã công bố.</p>
        </div>
        {submission.profile_id && (
          <Link
            href={`/students/${submission.profile_id}`}
            onClick={(event) => onNavigate(event, `/students/${submission.profile_id}`)}
            className="inline-flex min-h-11 items-center gap-1.5 text-sm font-medium text-ink-700 hover:underline"
          >
            Xem các đề luyện và kế hoạch trước
            <ExternalLink aria-hidden className="h-4 w-4 shrink-0" />
          </Link>
        )}
      </div>

      <PracticeConfigFields value={config} onChange={setConfig} disabled={busy} />

      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          disabled={busy || !valid}
          onClick={createPlan}
          className="inline-flex min-h-11 items-center justify-center gap-2 rounded-lg bg-ink-600 px-4 py-2 text-sm font-semibold text-white hover:bg-ink-700 disabled:opacity-50"
        >
          {busy ? <LoaderCircle aria-hidden className="h-4 w-4 animate-spin" /> : <Sparkles aria-hidden className="h-4 w-4" />}
          {busy ? "Đang lập kế hoạch…" : "Lập kế hoạch"}
        </button>
        <span aria-live="polite" className="text-sm text-slate-600">
          {busy
            ? "Đang lập kế hoạch…"
            : total === 0
              ? "Chọn ít nhất 1 câu để lập kế hoạch."
              : total > 100
                ? "Tổng số câu tối đa là 100."
                : ""}
        </span>
        {error && (
          <p role="alert" className="w-full rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700 sm:w-auto">
            {error}
          </p>
        )}
      </div>

      {planResult && (
        <AssessmentRunCard
          key={`${planResult.id ?? planResult.run_id ?? ""}:${planVersion}`}
          result={planResult}
          showStudentName={false}
          className="border-t border-slate-200 pt-4"
        />
      )}
    </section>
  );
}
