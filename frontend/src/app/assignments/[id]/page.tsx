"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ArrowLeft, ExternalLink, LoaderCircle, RefreshCw } from "lucide-react";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ExamQuestions } from "@/components/ExamQuestions";
import { PracticePaper } from "@/components/PracticePaper";
import { api, assignmentAnswerKeyFileUrl, assignmentExamFileUrl } from "@/lib/api";
import { formatDateTime, formatScore, hasWork, isBeingGraded, submissionStatusMeta } from "@/lib/assignments";
import { usePolling } from "@/lib/usePolling";
import type { AssignmentDetail, PublishAllResult } from "@/lib/types";

export default function AssignmentDetailPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [assignment, setAssignment] = useState<AssignmentDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [tick, setTick] = useState(0);
  const [confirming, setConfirming] = useState<"revoke" | "publish" | null>(null);
  const [revoking, setRevoking] = useState(false);
  const [revokeError, setRevokeError] = useState("");
  const [publishing, setPublishing] = useState(false);
  const [publishError, setPublishError] = useState("");
  const [published, setPublished] = useState<PublishAllResult | null>(null);
  const [profileIdsByStudent, setProfileIdsByStudent] = useState<Record<string, string>>({});

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    api.getAssignment(id, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setAssignment(result); })
      .catch((e: unknown) => {
        if (controller.signal.aborted) return;
        setAssignment(null);
        setError(e instanceof Error ? e.message : "Không tải được bài giao.");
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [id, tick]);

  const hasPendingProposals = assignment?.submissions.some(({ pending_proposals }) => (pending_proposals ?? 0) > 0) ?? false;
  const classroomId = assignment?.classroom_id;

  useEffect(() => {
    if (!classroomId || !hasPendingProposals) return;
    const controller = new AbortController();
    api
      .listClassroomStudents(classroomId, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        const map: Record<string, string> = {};
        for (const item of res.items) {
          map[item.student_id] = item.student_profile_id;
        }
        setProfileIdsByStudent(map);
      })
      .catch(() => {
        // Không làm gián đoạn trang chi tiết nếu tải danh sách hồ sơ bị lỗi tạm thời.
      });
    return () => controller.abort();
  }, [classroomId, hasPendingProposals]);

  // Bài đang chấm: tự cập nhật. Lỗi mạng tạm thời thì bỏ qua, lần sau thử lại.
  const waiting = assignment?.questions_state === "reading" || (assignment?.submissions.some(({ status }) => isBeingGraded(status)) ?? false);
  usePolling(waiting, async (signal) => {
    const result = await api.getAssignment(id, signal);
    if (!signal.aborted) setAssignment(result);
  });

  async function publishAll() {
    setPublishing(true);
    setPublishError("");
    try {
      setPublished(await api.publishAssignment(id));
      setConfirming(null);
      setTick((n) => n + 1);
    } catch (e) {
      setPublishError(e instanceof Error ? e.message : "Chưa công bố được.");
    } finally {
      setPublishing(false);
    }
  }

  async function revoke() {
    setRevoking(true);
    setRevokeError("");
    try {
      await api.revokeAssignment(id);
      router.replace("/assignments");
    } catch (e) {
      setRevokeError(e instanceof Error ? e.message : "Chưa thu hồi được bài.");
      setRevoking(false);
      setTick((n) => n + 1); // Có thể học sinh vừa nộp: tải lại trạng thái mới nhất.
    }
  }

  const gradedCount = assignment?.submissions.filter(({ status }) => status === "graded").length ?? 0;
  const questionsReady = assignment?.kind !== "exam" || assignment.questions_state === "reviewed";
  const canRevoke = assignment?.submissions.every(({ status }) => status === "assigned" || status === "in_progress") ?? false;

  return (
    <div className="mx-auto max-w-5xl space-y-6 px-5 py-6 lg:px-8">
      <Link href="/assignments" className="inline-flex items-center gap-1.5 text-sm font-medium text-slate-600 hover:text-slate-900">
        <ArrowLeft className="h-4 w-4" />Danh sách bài giao
      </Link>

      {error && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          <span>{error}</span>
          <button type="button" onClick={() => setTick((n) => n + 1)} className="rounded-md border border-rose-300 bg-white px-2.5 py-1 text-xs font-medium">Thử lại</button>
        </div>
      )}
      {loading && !assignment && (
        <p role="status" className="flex items-center gap-2 py-8 text-sm text-slate-500">
          <LoaderCircle className="h-4 w-4 animate-spin text-ink-600" />Đang tải bài giao…
        </p>
      )}

      {assignment && (
        <>
          <header className="flex flex-wrap items-start justify-between gap-4 border-b border-slate-200 pb-5">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2.5">
                <h1 className="break-words text-2xl font-semibold text-slate-900">{assignment.title}</h1>
                <span className={`shrink-0 rounded-full border px-2 py-0.5 text-xs font-medium ${
                  assignment.kind === "exam"
                    ? "border-sky-200 bg-sky-50 text-sky-700"
                    : "border-slate-200 bg-slate-50 text-slate-700"
                }`}>
                  {assignment.kind === "exam" ? "Đề kiểm tra" : "Đề luyện"}
                </span>
              </div>
              <p className="mt-1 text-sm text-slate-500">
                {assignment.classroom_name} · Giao lúc {formatDateTime(assignment.created_at)} ·{" "}
                {assignment.due_at ? `Hạn nộp ${formatDateTime(assignment.due_at)}` : "Không đặt hạn nộp"}
              </p>
              {assignment.instructions && (
                <p className="mt-3 whitespace-pre-wrap break-words rounded-lg bg-slate-50 px-3 py-2 text-sm text-slate-700">
                  <strong className="font-medium">Lời dặn: </strong>{assignment.instructions}
                </p>
              )}
              {assignment.kind === "exam" && (assignment.has_exam_file || assignment.has_answer_key) && (
                <div className="mt-3 flex flex-wrap gap-2">
                  {assignment.has_exam_file && (
                    <a
                      href={assignmentExamFileUrl(assignment.id)}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex min-h-11 items-center gap-1.5 rounded-lg border border-ink-200 bg-ink-50 px-3.5 text-sm font-medium text-ink-800 hover:bg-ink-100"
                    >
                      <ExternalLink aria-hidden className="h-4 w-4 shrink-0" />
                      Xem đề
                    </a>
                  )}
                  {assignment.has_answer_key && (
                    <a
                      href={assignmentAnswerKeyFileUrl(assignment.id)}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex min-h-11 items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3.5 text-sm font-medium text-slate-800 hover:bg-slate-50"
                    >
                      <ExternalLink aria-hidden className="h-4 w-4 shrink-0" />
                      Xem đáp án
                    </a>
                  )}
                </div>
              )}
            </div>
            <div className="flex flex-wrap gap-2">
              <button type="button" disabled={loading} onClick={() => setTick((n) => n + 1)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50">
                <RefreshCw className="h-4 w-4" />Làm mới
              </button>
              {gradedCount > 0 && questionsReady && (
                <button type="button" onClick={() => { setPublishError(""); setConfirming("publish"); }}
                  className="rounded-lg bg-ink-600 px-3 py-2 text-sm font-semibold text-white hover:bg-ink-700">
                  Công bố tất cả bài đã chấm
                </button>
              )}
              {canRevoke && (
                <button type="button" onClick={() => { setRevokeError(""); setConfirming("revoke"); }}
                  className="rounded-lg border border-rose-200 px-3 py-2 text-sm font-medium text-rose-700 hover:bg-rose-50">
                  Thu hồi bài
                </button>
              )}
            </div>
          </header>

          {published && (
            <div role="status" className="space-y-1 rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-sm text-slate-700">
              <p className="font-medium text-slate-900">
                {published.published > 0 ? `Đã công bố ${published.published} bài.` : "Chưa có bài nào được công bố."}
              </p>
              {published.skipped.length > 0 && (
                <>
                  <p>Chưa công bố {published.skipped.length} bài:</p>
                  <ul className="ml-5 list-disc space-y-1">
                    {published.skipped.map((item) => (
                      <li key={item.submission_id}>
                        <Link href={`/assignments/submissions/${item.submission_id}`} className="font-medium text-ink-700 hover:underline">{item.full_name}</Link>: {item.reason}
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          )}

          {assignment.kind === "exam" && (
            <ExamQuestions key={`${assignment.questions_state}:${assignment.questions_reviewed_at}`} assignment={assignment} onChange={setAssignment} />
          )}

          <section aria-labelledby="submissions-heading" className="space-y-3">
            <h2 id="submissions-heading" className="font-semibold text-slate-900">Bài làm của học sinh</h2>
            <div className="overflow-x-auto rounded-xl border border-slate-200">
              <table className="w-full text-left text-sm">
                <thead className="bg-slate-50 text-xs text-slate-500">
                  <tr>
                    <th scope="col" className="px-4 py-2.5 font-medium">Học sinh</th>
                    <th scope="col" className="px-4 py-2.5 font-medium">Trạng thái</th>
                    <th scope="col" className="px-4 py-2.5 font-medium">Nộp lúc</th>
                    <th scope="col" className="px-4 py-2.5 text-right font-medium">Điểm</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {assignment.submissions.map((submission) => {
                    const status = submissionStatusMeta[submission.status];
                    const pendingCount = submission.pending_proposals ?? 0;
                    const profileId = profileIdsByStudent[submission.student_id];
                    return (
                      <tr key={submission.id}>
                        <td className="px-4 py-3 font-medium text-slate-900">
                          <div className="flex flex-wrap items-center gap-2">
                            {hasWork(submission.status)
                              ? <Link href={`/assignments/submissions/${submission.id}`} className="text-ink-700 hover:underline">{submission.full_name}</Link>
                              : <span>{submission.full_name}</span>}
                            {pendingCount > 0 && (
                              profileId ? (
                                <Link
                                  href={`/students/${profileId}`}
                                  className="inline-flex items-center whitespace-nowrap rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-800 hover:bg-amber-100"
                                >
                                  {pendingCount} đề xuất chờ duyệt
                                </Link>
                              ) : (
                                <span className="inline-flex items-center whitespace-nowrap rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-800">
                                  {pendingCount} đề xuất chờ duyệt
                                </span>
                              )
                            )}
                          </div>
                        </td>
                        <td className="px-4 py-3">
                          <span className={`inline-block whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-medium ${status.badgeClass}`}>{status.label}</span>
                        </td>
                        <td className="whitespace-nowrap px-4 py-3 text-slate-600">
                          {submission.submitted_at ? formatDateTime(submission.submitted_at) : "—"}
                          {submission.is_late && <span className="ml-2 text-xs font-medium text-rose-700">Nộp muộn</span>}
                        </td>
                        <td className="px-4 py-3 text-right tabular-nums text-slate-900">
                          {submission.score === null ? "—" : formatScore(submission.score)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>

          {assignment.kind !== "exam" && assignment.paper && (
            <section aria-labelledby="paper-heading" className="space-y-3">
              <h2 id="paper-heading" className="font-semibold text-slate-900">Đề đã giao</h2>
              <PracticePaper paper={{ ...assignment.paper, warnings: [] }} />
            </section>
          )}
        </>
      )}

      {confirming === "publish" && (
        <ConfirmDialog title="Công bố kết quả?" confirmLabel="Công bố" busyLabel="Đang công bố…"
          busy={publishing} error={publishError} onConfirm={publishAll} onCancel={() => setConfirming(null)}>
          <p>
            Học sinh của {gradedCount} bài đã chấm sẽ thấy điểm, nhận xét
            {assignment?.kind === "exam" ? " và kết quả từng câu." : ", đáp án và lời giải."}
          </p>
          <p>Bài còn câu chưa rõ đúng sai hoặc chưa có điểm sẽ được giữ lại.</p>
        </ConfirmDialog>
      )}
      {confirming === "revoke" && (
        <ConfirmDialog title="Thu hồi bài này?" confirmLabel="Thu hồi bài" busyLabel="Đang thu hồi…" cancelLabel="Giữ lại" danger
          busy={revoking} error={revokeError} onConfirm={revoke} onCancel={() => setConfirming(null)}>
          <p>Học sinh sẽ không còn thấy bài. Phần đang làm dở, nếu có, sẽ bị xóa.</p>
        </ConfirmDialog>
      )}
    </div>
  );
}
