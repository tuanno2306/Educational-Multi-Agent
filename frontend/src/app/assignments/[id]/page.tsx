"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ArrowLeft, LoaderCircle, RefreshCw } from "lucide-react";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { PracticePaper } from "@/components/PracticePaper";
import { api } from "@/lib/api";
import { formatDateTime, formatScore, submissionStatusMeta } from "@/lib/assignments";
import type { AssignmentDetail } from "@/lib/types";

export default function AssignmentDetailPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [assignment, setAssignment] = useState<AssignmentDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [tick, setTick] = useState(0);
  const [confirming, setConfirming] = useState(false);
  const [revoking, setRevoking] = useState(false);
  const [revokeError, setRevokeError] = useState("");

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
          <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />Đang tải bài giao…
        </p>
      )}

      {assignment && (
        <>
          <header className="flex flex-wrap items-start justify-between gap-4 border-b border-slate-200 pb-5">
            <div className="min-w-0">
              <h1 className="break-words text-xl font-semibold tracking-tight text-slate-900">{assignment.title}</h1>
              <p className="mt-1 text-sm text-slate-500">
                {assignment.classroom_name} · Giao lúc {formatDateTime(assignment.created_at)} ·{" "}
                {assignment.due_at ? `Hạn nộp ${formatDateTime(assignment.due_at)}` : "Không đặt hạn nộp"}
              </p>
              {assignment.instructions && (
                <p className="mt-3 whitespace-pre-wrap break-words rounded-lg bg-slate-50 px-3 py-2 text-sm text-slate-700">
                  <strong className="font-medium">Lời dặn: </strong>{assignment.instructions}
                </p>
              )}
            </div>
            <div className="flex flex-wrap gap-2">
              <button type="button" disabled={loading} onClick={() => setTick((n) => n + 1)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50">
                <RefreshCw className="h-4 w-4" />Làm mới
              </button>
              {canRevoke && (
                <button type="button" onClick={() => { setRevokeError(""); setConfirming(true); }}
                  className="rounded-lg border border-rose-200 px-3 py-2 text-sm font-medium text-rose-700 hover:bg-rose-50">
                  Thu hồi bài
                </button>
              )}
            </div>
          </header>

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
                    return (
                      <tr key={submission.id}>
                        <td className="px-4 py-3 font-medium text-slate-900">{submission.full_name}</td>
                        <td className="px-4 py-3">
                          <span className={`inline-block whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-medium ${status.badgeClass}`}>{status.label}</span>
                        </td>
                        <td className="whitespace-nowrap px-4 py-3 text-slate-600">
                          {submission.submitted_at ? formatDateTime(submission.submitted_at) : "—"}
                          {submission.is_late && <span className="ml-2 text-xs font-medium text-rose-700">Nộp muộn</span>}
                        </td>
                        <td className="px-4 py-3 text-right font-mono tabular-nums text-slate-900">
                          {submission.score === null ? "—" : formatScore(submission.score)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>

          {assignment.paper && (
            <section aria-labelledby="paper-heading" className="space-y-3">
              <h2 id="paper-heading" className="font-semibold text-slate-900">Đề đã giao</h2>
              <PracticePaper paper={{ ...assignment.paper, warnings: [] }} />
            </section>
          )}
        </>
      )}

      {confirming && (
        <ConfirmDialog title="Thu hồi bài này?" confirmLabel="Thu hồi bài" busyLabel="Đang thu hồi…" cancelLabel="Giữ lại" danger
          busy={revoking} error={revokeError} onConfirm={revoke} onCancel={() => setConfirming(false)}>
          <p>Học sinh sẽ không còn thấy bài. Phần đang làm dở, nếu có, sẽ bị xóa.</p>
        </ConfirmDialog>
      )}
    </div>
  );
}
