"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ChevronRight, LoaderCircle } from "lucide-react";
import { useAuth } from "@/components/AuthProvider";
import { api } from "@/lib/api";
import { describeDue, formatDateTime, formatScore } from "@/lib/assignments";
import type { StudentAssignmentItem } from "@/lib/types";

const dueTime = (item: StudentAssignmentItem) => (item.due_at ? new Date(item.due_at).getTime() : Infinity);
const submittedTime = (item: StudentAssignmentItem) => (item.submitted_at ? new Date(item.submitted_at).getTime() : 0);

export default function StudentHomePage() {
  const { user } = useAuth();
  const [items, setItems] = useState<StudentAssignmentItem[] | null>(null);
  const [error, setError] = useState("");
  const [now, setNow] = useState(() => Date.now());
  const request = useRef<AbortController | null>(null);

  function load() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setError("");
    api.listStudentAssignments(controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setItems(result.items);
        setNow(Date.now());
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Chưa tải được bài của em.");
      });
  }

  useEffect(() => {
    load();
    const onVisible = () => { if (document.visibilityState === "visible") load(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      request.current?.abort();
    };
  }, []);

  const todo = (items ?? [])
    .filter(({ status }) => status === "assigned" || status === "in_progress")
    .sort((a, b) => (dueTime(a) === dueTime(b) ? 0 : dueTime(a) - dueTime(b)));
  const waiting = (items ?? []).filter(({ status }) => status === "submitted").sort((a, b) => submittedTime(b) - submittedTime(a));
  const done = (items ?? []).filter(({ status }) => status === "published").sort((a, b) => submittedTime(b) - submittedTime(a));

  return (
    <div className="mx-auto max-w-3xl space-y-8 px-4 py-6 text-base sm:px-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Bài của em</h1>
        {items && (
          <p className="mt-1 text-slate-600">
            {todo.length > 0
              ? `Chào ${user?.full_name ?? "em"}, em có ${todo.length} bài cần làm.`
              : `Chào ${user?.full_name ?? "em"}, em không còn bài nào phải làm.`}
          </p>
        )}
      </header>

      {error && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-rose-700">
          <span>{error}</span>
          <button type="button" onClick={load} className="min-h-11 rounded-lg border border-rose-300 bg-white px-4 font-medium">Thử lại</button>
        </div>
      )}

      {!items && !error && (
        <p role="status" className="flex items-center gap-2 py-8 text-slate-600">
          <LoaderCircle className="h-5 w-5 animate-spin text-ink-600" />Đang tải bài của em…
        </p>
      )}

      {items?.length === 0 && (
        <div className="rounded-2xl border border-dashed border-slate-300 bg-slate-50/60 px-6 py-12 text-center">
          <p className="text-lg font-medium text-slate-900">Chưa có bài nào cả!</p>
          <p className="mt-1 text-slate-600">Khi thầy cô giao bài, bài sẽ hiện ở đây.</p>
        </div>
      )}

      {todo.length > 0 && (
        <Group title="Cần làm">{todo.map((item) => <TodoCard key={item.submission_id} item={item} now={now} />)}</Group>
      )}
      {waiting.length > 0 && (
        <Group title="Đã nộp, chờ thầy cô">
          {waiting.map((item) => (
            <WorkCard key={item.submission_id} item={item}>
              <p className="text-slate-600">
                Em nộp lúc {item.submitted_at ? formatDateTime(item.submitted_at) : "—"}{item.is_late ? " (nộp muộn)" : ""}
              </p>
            </WorkCard>
          ))}
        </Group>
      )}
      {done.length > 0 && (
        <Group title="Đã có kết quả">
          {done.map((item) => (
            <WorkCard key={item.submission_id} item={item}>
              <p className="text-slate-600">
                {item.score === null ? "Thầy cô đã trả bài" : <>Điểm <strong className="font-hand text-3xl font-normal leading-none text-pen">{formatScore(item.score)}</strong>/10</>}
              </p>
            </WorkCard>
          ))}
        </Group>
      )}
    </div>
  );
}

function Group({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section aria-label={title} className="space-y-3">
      <h2 className="text-lg font-semibold text-slate-900">{title}</h2>
      <ul className="space-y-3">{children}</ul>
    </section>
  );
}

function TodoCard({ item, now }: { item: StudentAssignmentItem; now: number }) {
  const due = item.due_at ? describeDue(item.due_at, now) : null;
  return (
    <WorkCard item={item} action={item.kind === "exam" ? "Xem bài" : item.status === "in_progress" ? "Làm tiếp" : "Bắt đầu làm"}>
      {item.question_count !== null && item.question_count > 0 && <p className="text-slate-600">{item.question_count} câu</p>}
      {due && item.due_at ? (
        <p className={due.overdue ? "text-rose-700" : due.soon ? "text-amber-800" : "text-slate-600"}>
          <strong className="font-semibold">{due.text}</strong> · hạn {formatDateTime(item.due_at)}
          {due.overdue && <span className="block">Em vẫn nộp được, bài sẽ ghi là nộp muộn.</span>}
        </p>
      ) : <p className="text-slate-600">Không có hạn nộp</p>}
    </WorkCard>
  );
}

function WorkCard({ item, action, children }: { item: StudentAssignmentItem; action?: string; children: React.ReactNode }) {
  return (
    <li>
      <Link
        href={`/student/work/${item.submission_id}`}
        className="flex min-h-[4.5rem] items-center gap-3 rounded-xl border border-slate-200 bg-white p-4 transition hover:border-ink-300 hover:bg-ink-50/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ink-500"
      >
        <div className="min-w-0 flex-1 space-y-1">
          <p className="break-words text-lg font-semibold leading-snug text-slate-900">{item.title}</p>
          {children}
          {action && <p className="pt-1 font-semibold text-ink-700">{action}</p>}
        </div>
        <ChevronRight aria-hidden className="h-5 w-5 shrink-0 text-slate-400" />
      </Link>
    </li>
  );
}
