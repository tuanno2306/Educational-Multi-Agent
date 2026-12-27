import type { AssignmentListItem, SubmissionStatus } from "./types";

export const submissionStatusMeta: Record<SubmissionStatus, { label: string; badgeClass: string }> = {
  assigned: { label: "Chưa làm", badgeClass: "bg-slate-50 text-slate-600 border-slate-200" },
  in_progress: { label: "Đang làm", badgeClass: "bg-blue-50 text-blue-700 border-blue-200" },
  submitted: { label: "Đã nộp, chờ chấm", badgeClass: "bg-indigo-50 text-indigo-700 border-indigo-200" },
  grading: { label: "Đang chấm", badgeClass: "bg-indigo-50 text-indigo-700 border-indigo-200" },
  graded: { label: "Chờ thầy cô xác nhận", badgeClass: "bg-amber-50 text-amber-800 border-amber-200" },
  published: { label: "Đã công bố", badgeClass: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  failed: { label: "Chấm bị lỗi", badgeClass: "bg-rose-50 text-rose-700 border-rose-200" },
};

/** Học sinh đã nộp, nên giáo viên có bài để mở xem. */
export const hasWork = (status: SubmissionStatus) => status !== "assigned" && status !== "in_progress";
export const isBeingGraded = (status: SubmissionStatus) => status === "submitted" || status === "grading";

/** Số bài học sinh đã nộp, gồm cả bài đang chấm, đã công bố và bài chấm lỗi. */
export function submittedCount(item: AssignmentListItem): number {
  const counts = item.status_counts;
  return counts.submitted + counts.grading + counts.graded + counts.published + counts.failed;
}

const dateTimeFormat = new Intl.DateTimeFormat("vi-VN", {
  day: "2-digit",
  month: "2-digit",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

export function formatDateTime(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : dateTimeFormat.format(date);
}

export function formatScore(score: number): string {
  return score.toLocaleString("vi-VN", { maximumFractionDigits: 2 });
}

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** Diễn đạt hạn nộp cho học sinh, ví dụ "Còn 2 ngày" hoặc "Quá hạn 3 giờ". */
export function describeDue(iso: string, now: number): { text: string; overdue: boolean; soon: boolean } {
  const diff = new Date(iso).getTime() - now;
  const size = Math.abs(diff);
  const amount =
    size >= DAY ? `${Math.floor(size / DAY)} ngày`
    : size >= HOUR ? `${Math.floor(size / HOUR)} giờ`
    : `${Math.max(1, Math.floor(size / MINUTE))} phút`;
  const overdue = diff < 0;
  return { text: overdue ? `Quá hạn ${amount}` : `Còn ${amount}`, overdue, soon: !overdue && diff < DAY };
}
