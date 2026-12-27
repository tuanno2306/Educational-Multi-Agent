"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ChevronRight, LoaderCircle, Plus, RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import { formatDateTime, submittedCount } from "@/lib/assignments";
import type { AssignmentListItem, Classroom } from "@/lib/types";

export default function AssignmentsPage() {
  const [classrooms, setClassrooms] = useState<Classroom[]>([]);
  const [classroomId, setClassroomId] = useState("");
  const [items, setItems] = useState<AssignmentListItem[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    api.listClassrooms(controller.signal)
      .then((result) => { if (!controller.signal.aborted) setClassrooms(result.items); })
      .catch(() => undefined); // Thiếu danh sách lớp chỉ làm mất bộ lọc, không chặn trang.
    return () => controller.abort();
  }, [tick]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    api.listAssignments(classroomId || undefined, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setItems(result.items); })
      .catch((e: unknown) => {
        if (controller.signal.aborted) return;
        setItems(null);
        setError(e instanceof Error ? e.message : "Không tải được danh sách bài giao.");
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [classroomId, tick]);

  return (
    <div className="mx-auto max-w-5xl space-y-6 px-5 py-6 lg:px-8">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 pb-5">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-900">Giao bài</h1>
          <p className="mt-1 text-sm text-slate-500">Bài đã giao và tình trạng nộp của học sinh.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select aria-label="Lọc theo lớp" value={classroomId} onChange={(event) => setClassroomId(event.target.value)}
            className="min-h-11 rounded-lg border border-slate-200 bg-white px-3 text-sm text-slate-700">
            <option value="">Tất cả các lớp</option>
            {classrooms.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
          <button type="button" disabled={loading} onClick={() => setTick((n) => n + 1)}
            className="inline-flex min-h-11 items-center gap-1.5 rounded-lg border border-slate-200 px-3 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50">
            <RefreshCw className="h-4 w-4" />Làm mới
          </button>
          <Link href="/assignments/new"
            className="inline-flex min-h-11 items-center gap-1.5 rounded-lg bg-blue-600 px-3.5 text-sm font-semibold text-white hover:bg-blue-700">
            <Plus className="h-4 w-4" />Giao đề kiểm tra
          </Link>
        </div>
      </header>

      {error && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          <span>{error}</span>
          <button type="button" onClick={() => setTick((n) => n + 1)} className="rounded-md border border-rose-300 bg-white px-2.5 py-1 text-xs font-medium">Thử lại</button>
        </div>
      )}

      {loading && !items && (
        <p role="status" className="flex items-center gap-2 py-8 text-sm text-slate-500">
          <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />Đang tải bài đã giao…
        </p>
      )}

      {items?.length === 0 && (
        <div className="rounded-2xl border border-dashed border-slate-300 px-6 py-12 text-center text-sm text-slate-600">
          <p className="font-medium text-slate-800">{classroomId ? "Lớp này chưa có bài nào được giao." : "Chưa có bài nào được giao."}</p>
          <p className="mx-auto mt-2 max-w-md">
            Bấm <Link href="/assignments/new" className="font-medium text-blue-700 underline">Giao đề kiểm tra</Link> cho cả lớp,
            hoặc mở hồ sơ học sinh ở trang <Link href="/" className="font-medium text-blue-700 underline">Lớp học</Link> để duyệt và giao đề luyện.
          </p>
        </div>
      )}

      {items && items.length > 0 && (
        <ul aria-busy={loading} className={`divide-y divide-slate-100 overflow-hidden rounded-xl border border-slate-200 ${loading ? "opacity-60" : ""}`}>
          {items.map((item) => <AssignmentRow key={item.id} item={item} />)}
        </ul>
      )}
    </div>
  );
}

function AssignmentRow({ item }: { item: AssignmentListItem }) {
  const submitted = submittedCount(item);
  const { graded, failed } = item.status_counts;
  const overdue = item.due_at !== null && new Date(item.due_at).getTime() < Date.now() && submitted < item.total_submissions;
  return (
    <li>
      <Link href={`/assignments/${item.id}`} className="flex items-center gap-4 px-4 py-3.5 transition hover:bg-slate-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-blue-500">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <p className="break-words font-medium text-slate-900">{item.title}</p>
            <span className={`shrink-0 rounded-full border px-2 py-0.5 text-xs font-medium ${
              item.kind === "exam"
                ? "border-indigo-200 bg-indigo-50 text-indigo-700"
                : "border-slate-200 bg-slate-50 text-slate-700"
            }`}>
              {item.kind === "exam" ? "Đề kiểm tra" : "Đề luyện"}
            </span>
          </div>
          <p className="mt-0.5 text-sm text-slate-500">
            {item.student_name ? `${item.student_name} · ` : ""}{item.classroom_name}
            {" · "}{item.due_at ? `Hạn ${formatDateTime(item.due_at)}` : "Không đặt hạn"}
          </p>
          <div className="mt-1.5 flex flex-wrap gap-1.5 text-xs font-medium empty:hidden">
            {graded > 0 && <span className="rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-amber-800">{graded} bài chờ xác nhận</span>}
            {failed > 0 && <span className="rounded-full border border-rose-200 bg-rose-50 px-2 py-0.5 text-rose-700">{failed} bài chấm bị lỗi</span>}
            {overdue && <span className="rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 text-slate-600">Quá hạn, còn {item.total_submissions - submitted} bài chưa nộp</span>}
          </div>
        </div>
        <div className="shrink-0 text-right">
          <p className="font-mono text-sm font-semibold tabular-nums text-slate-900">{submitted}/{item.total_submissions}</p>
          <p className="text-xs text-slate-500">đã nộp</p>
        </div>
        <ChevronRight aria-hidden className="h-4 w-4 shrink-0 text-slate-400" />
      </Link>
    </li>
  );
}
