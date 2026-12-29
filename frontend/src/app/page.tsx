"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { api } from "@/lib/api";
import type { AssignmentListItem, Classroom, ClassroomOverview } from "@/lib/types";

const OVERVIEW_DAYS = 90;
const PREVIEW = 5;
const CLASS_KEY = "eduagent:class";
const today = new Intl.DateTimeFormat("vi-VN", { weekday: "long", day: "numeric", month: "numeric" });
const secondary = "inline-flex min-h-11 items-center rounded-lg border border-slate-200 bg-white px-4 text-sm font-semibold text-slate-900 hover:bg-slate-50";

interface Job {
  key: string;
  count: number;
  title: string;
  detail: string;
  action: string;
  href: string;
}

function buildJobs(classId: string, assignments: AssignmentListItem[], overview: ClassroomOverview): Job[] {
  const jobs: Job[] = [];
  const describe = (item: AssignmentListItem) => (item.student_name ? `${item.title}, ${item.student_name}` : item.title);
  for (const item of assignments) {
    const { graded, failed } = item.status_counts;
    if (item.questions_state === "needs_review") {
      jobs.push({ key: `questions-${item.id}`, count: 1, title: "Câu hỏi đề kiểm tra chờ xác nhận", detail: item.title, action: "Kiểm tra câu hỏi", href: `/assignments/${item.id}` });
    }
    if (item.questions_state === "error") {
      jobs.push({ key: `questions-${item.id}`, count: 1, title: "Máy chưa đọc được đề", detail: item.title, action: "Xem lỗi", href: `/assignments/${item.id}` });
    }
    if (graded > 0) {
      jobs.push({ key: `graded-${item.id}`, count: graded, title: "Bài chờ trả điểm", detail: describe(item), action: "Xem và trả bài", href: `/assignments/${item.id}` });
    }
    if (failed > 0) {
      jobs.push({ key: `failed-${item.id}`, count: failed, title: "Bài chấm bị lỗi", detail: describe(item), action: "Xem lỗi", href: `/assignments/${item.id}` });
    }
  }
  for (const review of overview.draft_reviews) {
    jobs.push({ key: `review-${review.id}`, count: 1, title: "Đề luyện chờ duyệt", detail: `Đề cho ${review.full_name}`, action: "Duyệt đề", href: `/practice-review/${review.id}` });
  }
  if (overview.pending_proposals > 0) {
    jobs.push({ key: "proposals", count: overview.pending_proposals, title: "Đề xuất đổi điểm năng lực", detail: "Dựa trên các bài đã trả", action: "Xem đề xuất", href: `/classrooms?class=${classId}` });
  }
  return jobs;
}

export default function TodayPage() {
  const [classrooms, setClassrooms] = useState<Classroom[] | null>(null);
  const [classId, setClassId] = useState("");
  const [data, setData] = useState<{ jobs: Job[]; overview: ClassroomOverview } | null>(null);
  const [error, setError] = useState("");
  const [showAll, setShowAll] = useState(false);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    api.listClassrooms(controller.signal)
      .then(({ items }) => {
        if (controller.signal.aborted) return;
        const saved = window.localStorage.getItem(CLASS_KEY);
        setClassrooms(items);
        setClassId((current) => current || (items.find(({ id }) => id === saved) ?? items[0])?.id || "");
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Chưa tải được danh sách lớp.");
      });
    return () => controller.abort();
  }, [tick]);

  useEffect(() => {
    if (!classId) return;
    const controller = new AbortController();
    setData(null);
    setShowAll(false);
    Promise.all([api.listAssignments(classId, controller.signal), api.getClassroomOverview(classId, OVERVIEW_DAYS, controller.signal)])
      .then(([assignments, overview]) => {
        if (!controller.signal.aborted) setData({ jobs: buildJobs(classId, assignments.items, overview), overview });
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Chưa tải được việc của lớp.");
      });
    return () => controller.abort();
  }, [classId, tick]);

  function selectClass(id: string) {
    setError("");
    setClassId(id);
    window.localStorage.setItem(CLASS_KEY, id);
  }

  const current = classrooms?.find(({ id }) => id === classId);
  const jobs = data?.jobs ?? [];
  const visible = showAll ? jobs : jobs.slice(0, PREVIEW);

  return (
    <div className="mx-auto max-w-5xl space-y-7 px-4 py-7 sm:px-8 lg:py-9">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-semibold text-slate-900">{current ? `Hôm nay ở lớp ${current.name}` : "Hôm nay"}</h1>
          <p className="mt-1 text-slate-500">
            <span className="inline-block first-letter:uppercase">{today.format(new Date())}</span>
            {data && (jobs.length > 0 ? `, có ${jobs.length} việc đang chờ thầy cô` : ", không còn việc nào đang chờ")}
          </p>
        </div>
        <div className="flex flex-wrap gap-2.5">
          {classrooms && classrooms.length > 1 && (
            <select aria-label="Chọn lớp" value={classId} onChange={(event) => selectClass(event.target.value)} className={secondary}>
              {classrooms.map(({ id, name }) => <option key={id} value={id}>Lớp {name}</option>)}
            </select>
          )}
          <Link href="/assessment" className={secondary}>Gia sư AI</Link>
          <Link href="/assignments/new" className={secondary}>Giao bài</Link>
        </div>
      </header>

      {error && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-rose-700">
          <span>{error}</span>
          <button type="button" onClick={() => { setError(""); setTick((n) => n + 1); }} className="min-h-11 rounded-lg border border-rose-300 bg-white px-4 font-semibold">Thử lại</button>
        </div>
      )}
      {!error && (!classrooms || (classId && !data)) && (
        <p role="status" className="flex items-center gap-2 py-8 text-slate-600">
          <LoaderCircle aria-hidden className="h-5 w-5 animate-spin text-ink-600" />Đang tải việc hôm nay…
        </p>
      )}
      {classrooms?.length === 0 && (
        <div className="rounded-xl border border-slate-200 bg-white px-6 py-12 text-center">
          <p className="text-lg font-semibold text-slate-900">Thầy cô chưa có lớp nào</p>
          <p className="mt-1 text-slate-600">Tạo lớp và thêm học sinh để bắt đầu giao bài.</p>
          <Link href="/classrooms" className="mt-5 inline-flex min-h-11 items-center rounded-lg bg-ink-600 px-5 font-semibold text-white hover:bg-ink-700">Tới trang Lớp học</Link>
        </div>
      )}

      {data && (
        <>
          <section aria-labelledby="jobs-heading" className="overflow-hidden rounded-xl border border-slate-200 bg-white">
            <h2 id="jobs-heading" className="px-5 py-4 text-lg font-semibold text-slate-900">Cần thầy cô xử lý</h2>
            {jobs.length === 0 && <p className="border-t border-slate-200 px-5 py-6 text-slate-600">Thầy cô đã xử lý hết. Bài học sinh vừa nộp sẽ hiện ở đây khi chấm xong.</p>}
            <ul>
              {visible.map((job, index) => (
                <li key={job.key} className="flex flex-wrap items-center gap-x-5 gap-y-2 border-t border-slate-200 px-5 py-4">
                  <strong className="w-9 text-3xl font-semibold leading-none text-ink-600">{job.count}</strong>
                  <div className="min-w-0 flex-[1_1_14rem]">
                    <p className="font-semibold text-slate-900">{job.title}</p>
                    <p className="break-words text-sm text-slate-500">{job.detail}</p>
                  </div>
                  <Link href={job.href} aria-label={`${job.action}: ${job.detail}`}
                    className={`inline-flex min-h-11 items-center rounded-lg border px-4 text-sm font-semibold ${
                      index === 0 ? "border-ink-600 bg-ink-600 text-white hover:bg-ink-700" : "border-ink-300 bg-white text-ink-600 hover:bg-ink-50"
                    }`}>
                    {job.action}
                  </Link>
                </li>
              ))}
            </ul>
            {jobs.length > PREVIEW && (
              <button type="button" aria-expanded={showAll} onClick={() => setShowAll((value) => !value)}
                className="min-h-12 w-full border-t border-slate-200 text-sm font-semibold text-ink-600 hover:bg-ink-50">
                {showAll ? "Thu gọn" : `Xem thêm ${jobs.length - PREVIEW} việc`}
              </button>
            )}
          </section>

          <Attention classId={classId} overview={data.overview} />
        </>
      )}
    </div>
  );
}

function Attention({ classId, overview }: { classId: string; overview: ClassroomOverview }) {
  const { attention, common_errors: errors } = overview;
  return (
    <section aria-labelledby="attention-heading" className="overflow-hidden rounded-xl border border-slate-200 bg-white">
      <div className="flex flex-wrap items-center justify-between gap-x-4 px-5 py-2.5">
        <h2 id="attention-heading" className="text-lg font-semibold text-slate-900">Học sinh cần chú ý</h2>
        <Link href={`/classrooms/${classId}`} className="inline-flex min-h-11 items-center text-sm font-semibold text-ink-600 underline underline-offset-4 hover:text-ink-700">Tổng quan lớp</Link>
      </div>
      {attention.length === 0
        ? <p className="border-t border-slate-200 px-5 py-6 text-slate-600">Chưa có em nào cần chú ý trong {overview.days} ngày qua.</p>
        : (
          <ul>
            {attention.slice(0, 8).map((student) => (
              <li key={student.student_id} className="flex flex-wrap items-baseline gap-x-5 gap-y-1 border-t border-slate-200 px-5 py-3">
                <p className="flex-[0_1_13rem] font-semibold text-slate-900">
                  {student.profile_id
                    ? <Link href={`/students/${student.profile_id}`} className="hover:text-ink-600 hover:underline">{student.full_name}</Link>
                    : student.full_name}
                </p>
                <p className="flex-[1_1_16rem] text-slate-600">{student.reasons.map(({ text }) => text).join(" ")}</p>
              </li>
            ))}
          </ul>
        )}
      {errors.length > 0 && (
        <p className="border-t border-slate-200 bg-slate-50 px-5 py-3.5 text-slate-600">
          <strong className="font-semibold text-slate-900">Lỗi cả lớp hay gặp: </strong>
          {errors.slice(0, 3).map(({ error_type, student_count }) => `${error_type} (${student_count} em)`).join(", ")}
        </p>
      )}
    </section>
  );
}
