"use client";

import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { ArrowLeft, LoaderCircle } from "lucide-react";
import { ApiError, api } from "@/lib/api";
import { formatDateTime, formatScore } from "@/lib/assignments";
import type { ClassroomOverview } from "@/lib/types";

const RANGES = [7, 30, 90] as const;
const DEFAULT_RANGE = 30;
const ATTENTION_PREVIEW = 8;

export default function ClassroomOverviewPage() {
  return (
    <Suspense fallback={<Loading />}>
      <Overview />
    </Suspense>
  );
}

function Loading() {
  return (
    <p role="status" className="flex items-center gap-2 px-6 py-10 text-sm text-slate-600">
      <LoaderCircle aria-hidden className="h-5 w-5 animate-spin text-blue-600" />Đang tải tổng quan lớp…
    </p>
  );
}

function Overview() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const requested = Number(useSearchParams().get("days"));
  const days = RANGES.find((range) => range === requested) ?? DEFAULT_RANGE;

  const [data, setData] = useState<ClassroomOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{ message: string; missing: boolean } | null>(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    api
      .getClassroomOverview(id, days, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setData(result);
      })
      .catch((e: unknown) => {
        if (controller.signal.aborted) return;
        setData(null);
        setError({
          message: e instanceof Error ? e.message : "Chưa tải được tổng quan lớp.",
          missing: e instanceof ApiError && (e.status === 404 || e.status === 422),
        });
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [id, days, tick]);

  return (
    <div className="mx-auto max-w-6xl space-y-6 px-4 py-6 sm:px-6">
      <Link href={`/?class=${id}`} className="inline-flex items-center gap-1.5 text-sm font-medium text-slate-600 hover:text-slate-900">
        <ArrowLeft aria-hidden className="h-4 w-4" />Lớp học
      </Link>

      <header className="flex flex-wrap items-end justify-between gap-4 border-b border-slate-200 pb-5">
        <div className="min-w-0">
          <h1 className="break-words text-xl font-semibold tracking-tight text-slate-900">
            {data ? `Tổng quan lớp ${data.classroom.name}` : "Tổng quan lớp"}
          </h1>
          {data && (
            <p className="mt-1 text-sm text-slate-600">
              {data.student_count} học sinh đang học, {data.assignment_count} bài giao trong {data.days} ngày gần đây.
            </p>
          )}
        </div>
        <div role="group" aria-label="Khoảng thời gian" className="flex rounded-lg border border-slate-200 bg-white p-1">
          {RANGES.map((range) => (
            <button
              key={range}
              type="button"
              aria-pressed={range === days}
              onClick={() => router.replace(`/classrooms/${id}?days=${range}`, { scroll: false })}
              className={`min-h-10 rounded-md px-3 text-sm font-medium transition ${
                range === days ? "bg-blue-600 text-white" : "text-slate-700 hover:bg-slate-50"
              }`}
            >
              {range} ngày
            </button>
          ))}
        </div>
      </header>

      {error ? (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          <span>{error.missing ? "Không tìm thấy lớp học này." : error.message}</span>
          {!error.missing && (
            <button type="button" onClick={() => setTick((n) => n + 1)}
              className="min-h-10 rounded-lg border border-rose-300 bg-white px-4 font-medium">
              Thử lại
            </button>
          )}
        </div>
      ) : !data ? (
        <Loading />
      ) : (
        <div aria-busy={loading} className={`space-y-6 transition-opacity ${loading ? "opacity-50" : ""}`}>
          <Attention items={data.attention} />
          <Numbers data={data} />
          <div className="grid items-start gap-6 lg:grid-cols-2">
            <CommonErrors items={data.common_errors} />
            <Averages items={data.score_by_assignment} />
          </div>
        </div>
      )}
    </div>
  );
}

function Panel({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) {
  return (
    <section aria-label={title} className="min-w-0 rounded-2xl border border-slate-200 bg-white p-4 sm:p-5">
      <h2 className="text-base font-semibold text-slate-900">{title}</h2>
      {note && <p className="mt-1 text-sm text-slate-600">{note}</p>}
      <div className="mt-4">{children}</div>
    </section>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return <p className="text-sm text-slate-600">{children}</p>;
}

function Attention({ items }: { items: ClassroomOverview["attention"] }) {
  const [showAll, setShowAll] = useState(false);
  const visible = showAll ? items : items.slice(0, ATTENTION_PREVIEW);
  return (
    <Panel title={items.length > 0 ? `Học sinh cần chú ý (${items.length})` : "Học sinh cần chú ý"}>
      {items.length === 0 ? (
        <Empty>Chưa có học sinh nào cần chú ý trong khoảng này.</Empty>
      ) : (
        <>
          <ul className="grid gap-x-8 sm:grid-cols-2">
            {visible.map((item) => (
              <li key={item.student_id} className="min-w-0 border-t border-slate-100 py-3">
                {item.profile_id ? (
                  <Link href={`/students/${item.profile_id}`} className="break-words text-sm font-semibold text-blue-700 hover:underline">
                    {item.full_name}
                  </Link>
                ) : (
                  <span className="break-words text-sm font-semibold text-slate-900">{item.full_name}</span>
                )}
                {item.reasons.map((reason) => (
                  <p key={reason.code} className="mt-0.5 text-sm text-slate-700">{reason.text}</p>
                ))}
              </li>
            ))}
          </ul>
          {items.length > ATTENTION_PREVIEW && (
            <button type="button" onClick={() => setShowAll((value) => !value)}
              className="mt-2 min-h-10 text-sm font-medium text-blue-700 hover:underline">
              {showAll ? "Thu gọn" : `Xem tất cả ${items.length} em`}
            </button>
          )}
        </>
      )}
    </Panel>
  );
}

function Numbers({ data }: { data: ClassroomOverview }) {
  const { assigned, submitted, late, overdue_missing } = data.submissions;
  const percent = assigned > 0 ? `${Math.round((submitted / assigned) * 100)}%` : null;
  const tiles: { label: string; value: string; note?: string; href?: string }[] = [
    {
      label: "Đã nộp",
      value: assigned > 0 ? `${submitted}/${assigned}` : "—",
      note: percent ? `${percent} số bài${late > 0 ? `, ${late} bài nộp muộn` : ""}` : "Chưa giao bài nào",
    },
    { label: "Quá hạn chưa nộp", value: String(overdue_missing) },
    {
      label: "Chờ thầy cô xác nhận",
      value: String(data.waiting_review),
      note: data.failed > 0 ? `${data.failed} bài chấm bị lỗi` : undefined,
      href: "/assignments",
    },
    { label: "Đề xuất năng lực chờ duyệt", value: String(data.pending_proposals), href: `/?class=${data.classroom.id}` },
  ];
  return (
    <dl className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {tiles.map((tile) => (
        <div key={tile.label} className="flex flex-col rounded-2xl border border-slate-200 bg-white p-4">
          <dt className="text-sm text-slate-600">{tile.label}</dt>
          <dd className="mt-1 text-2xl font-semibold text-slate-900">{tile.value}</dd>
          {tile.note && <dd className="mt-1 text-sm text-slate-600">{tile.note}</dd>}
          {tile.href && tile.value !== "0" && (
            <dd className="mt-auto pt-2">
              <Link href={tile.href} className="text-sm font-medium text-blue-700 hover:underline">
                {tile.href === "/assignments" ? "Mở Giao bài" : "Xem danh sách lớp"}
              </Link>
            </dd>
          )}
        </div>
      ))}
    </dl>
  );
}

/** Thanh ngang một màu; giá trị luôn viết bằng chữ ở cuối thanh nên không cần chú giải. */
function Bar({ ratio, value }: { ratio: number; value: string }) {
  return (
    <div className="mt-1.5 flex items-center gap-3">
      <div aria-hidden className="h-3 min-w-0 flex-1 rounded-r bg-slate-100">
        <div className="h-full rounded-r bg-blue-600" style={{ width: `${Math.max(0, Math.min(1, ratio)) * 100}%` }} />
      </div>
      <span className="w-16 shrink-0 text-right text-sm font-semibold tabular-nums text-slate-900">{value}</span>
    </div>
  );
}

function CommonErrors({ items }: { items: ClassroomOverview["common_errors"] }) {
  const most = Math.max(1, ...items.map((item) => item.student_count));
  return (
    <Panel title="Lỗi thường gặp" note="Xếp theo số học sinh mắc lỗi, tính trên các bài đã công bố.">
      {items.length === 0 ? (
        <Empty>Chưa ghi nhận lỗi nào trong khoảng này.</Empty>
      ) : (
        <ol className="space-y-4">
          {items.map((item) => (
            <li key={item.error_type}>
              <p className="break-words text-sm text-slate-900">
                {item.error_type} <span className="text-slate-600">({item.count} lượt)</span>
              </p>
              <Bar ratio={item.student_count / most} value={`${item.student_count} em`} />
            </li>
          ))}
        </ol>
      )}
    </Panel>
  );
}

function Averages({ items }: { items: ClassroomOverview["score_by_assignment"] }) {
  return (
    <Panel title="Điểm trung bình theo bài" note="Bài cũ ở trên, bài mới ở dưới. Thanh đầy là 10 điểm.">
      {items.length === 0 ? (
        <Empty>Chưa có bài nào được công bố điểm trong khoảng này.</Empty>
      ) : (
        <ol className="space-y-4">
          {items.map((item) => (
            <li key={item.assignment_id}>
              <Link href={`/assignments/${item.assignment_id}`} className="break-words text-sm font-medium text-blue-700 hover:underline">
                {item.title}
              </Link>
              <p className="text-sm text-slate-600">
                {item.kind === "exam" ? "Đề kiểm tra" : "Đề luyện"}, giao {formatDateTime(item.created_at)}, {item.published_count} bài có điểm
              </p>
              <Bar ratio={item.average / 10} value={formatScore(item.average)} />
            </li>
          ))}
        </ol>
      )}
    </Panel>
  );
}
