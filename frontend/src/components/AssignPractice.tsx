"use client";

import Link from "next/link";
import { useId, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { formatDateTime } from "@/lib/assignments";
import type { AssignmentDetail } from "@/lib/types";

const fieldClass = "mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-60";

/** Giá trị cho <input type="datetime-local"> theo giờ của máy. */
function toLocalInput(date: Date): string {
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function AssignPractice({ reviewId }: { reviewId: string }) {
  const id = useId();
  const [title, setTitle] = useState("");
  const [instructions, setInstructions] = useState("");
  const [due, setDue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [alreadyAssigned, setAlreadyAssigned] = useState(false);
  const [assigned, setAssigned] = useState<AssignmentDetail | null>(null);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    setError("");
    setAlreadyAssigned(false);
    const dueDate = due ? new Date(due) : null;
    if (dueDate && !(dueDate.getTime() > Date.now())) {
      setError("Hạn nộp phải ở thời điểm trong tương lai.");
      return;
    }
    setBusy(true);
    try {
      setAssigned(await api.assignPractice({
        review_id: reviewId,
        title: title.trim() || undefined,
        instructions: instructions.trim() || undefined,
        due_at: dueDate?.toISOString(),
      }));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Chưa giao được bài.");
      setAlreadyAssigned(e instanceof ApiError && e.status === 409 && e.message.includes("đã được giao"));
    } finally {
      setBusy(false);
    }
  }

  if (assigned) {
    return (
      <div role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-900">
        <p className="font-semibold">
          Đã giao “{assigned.title}” cho {assigned.submissions[0]?.full_name ?? "học sinh"}.
        </p>
        <p className="mt-1">
          {assigned.due_at ? `Hạn nộp ${formatDateTime(assigned.due_at)}.` : "Bài không đặt hạn nộp."}{" "}
          <Link href={`/assignments/${assigned.id}`} className="font-medium text-blue-700 underline">Xem bài đã giao</Link>
        </p>
      </div>
    );
  }

  return (
    <form onSubmit={submit} aria-label="Giao bài cho học sinh" className="space-y-3 rounded-xl border border-slate-200 p-4">
      <div>
        <h5 className="font-semibold">Giao bài cho học sinh</h5>
        <p className="mt-0.5 text-sm text-slate-600">Học sinh của đề này sẽ thấy bài trong mục “Bài của em”.</p>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <label htmlFor={`${id}-title`} className="text-sm font-medium">Tiêu đề</label>
          <input id={`${id}-title`} value={title} maxLength={200} disabled={busy} className={fieldClass}
            onChange={(event) => setTitle(event.target.value)} placeholder="Để trống sẽ là “Đề luyện ngày …”" />
        </div>
        <div>
          <label htmlFor={`${id}-due`} className="text-sm font-medium">Hạn nộp (không bắt buộc)</label>
          <input id={`${id}-due`} type="datetime-local" value={due} min={toLocalInput(new Date())} disabled={busy}
            className={fieldClass} onChange={(event) => setDue(event.target.value)} />
        </div>
      </div>
      <div>
        <label htmlFor={`${id}-note`} className="text-sm font-medium">Lời dặn (không bắt buộc)</label>
        <textarea id={`${id}-note`} rows={2} value={instructions} maxLength={2000} disabled={busy} className={fieldClass}
          onChange={(event) => setInstructions(event.target.value)} placeholder="Ví dụ, em nhớ trình bày đủ các bước." />
      </div>
      {error && (
        <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}{" "}
          {alreadyAssigned && <Link href="/assignments" className="font-medium underline">Xem danh sách bài đã giao</Link>}
        </p>
      )}
      <button type="submit" disabled={busy}
        className="rounded-lg bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
        {busy ? "Đang giao bài…" : "Giao bài"}
      </button>
    </form>
  );
}
