"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import {
  AlertCircle,
  ArrowUpRight,
  BookOpen,
  CheckCircle2,
  LoaderCircle,
  RefreshCw,
  School,
  Server,
  Users,
  XCircle,
} from "lucide-react";
import { api } from "@/lib/api";
import type { AdminOverview, HealthStatus } from "@/lib/types";

const HEALTH_TIMEOUT_MS = 20_000;

const INDEX_STATUS_LABELS: {
  key: keyof AdminOverview["documents_by_index_status"];
  label: string;
  badgeClass: string;
}[] = [
  { key: "ready", label: "Sẵn sàng", badgeClass: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  { key: "indexing", label: "Đang lập chỉ mục", badgeClass: "bg-blue-50 text-blue-700 border-blue-200" },
  { key: "pending", label: "Đang chờ", badgeClass: "bg-amber-50 text-amber-700 border-amber-200" },
  { key: "failed", label: "Lỗi", badgeClass: "bg-rose-50 text-rose-700 border-rose-200" },
  { key: "none", label: "Chưa lập chỉ mục", badgeClass: "bg-slate-100 text-slate-600 border-slate-200" },
];

export default function AdminHomePage() {
  const [overview, setOverview] = useState<AdminOverview | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(true);
  const [overviewError, setOverviewError] = useState("");
  const [overviewTick, setOverviewTick] = useState(0);

  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [healthLoading, setHealthLoading] = useState(true);
  const [healthError, setHealthError] = useState("");
  const [healthTick, setHealthTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setOverviewLoading(true);
    setOverviewError("");
    api
      .getAdminOverview(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setOverview(data);
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) {
          setOverviewError(e instanceof Error ? e.message : "Không thể tải số liệu tổng quan.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setOverviewLoading(false);
      });
    return () => controller.abort();
  }, [overviewTick]);

  useEffect(() => {
    const controller = new AbortController();
    let timedOut = false;
    setHealthLoading(true);
    setHealthError("");

    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, HEALTH_TIMEOUT_MS);

    api
      .getHealth(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setHealth(data);
      })
      .catch((e: unknown) => {
        if (timedOut) {
          setHealthError("Kiểm tra quá lâu. Dịch vụ có thể đang phản hồi chậm.");
        } else if (!controller.signal.aborted) {
          setHealthError(
            e instanceof Error ? e.message : "Không thể kiểm tra tình trạng dịch vụ."
          );
        }
      })
      .finally(() => {
        window.clearTimeout(timeoutId);
        if (timedOut || !controller.signal.aborted) {
          setHealthLoading(false);
        }
      });

    return () => {
      window.clearTimeout(timeoutId);
      controller.abort();
    };
  }, [healthTick]);

  const totalActiveUsers = overview
    ? overview.active_users_by_role.admin +
      overview.active_users_by_role.teacher +
      overview.active_users_by_role.student
    : 0;

  const totalDocuments = overview
    ? Object.values(overview.documents_by_index_status).reduce((sum, n) => sum + n, 0)
    : 0;

  const serviceRows = health
    ? [
        {
          key: "supabase_db",
          name: "Cơ sở dữ liệu (PostgreSQL)",
          ok: health.services.supabase_db.ok,
          message: health.services.supabase_db.message,
          meta: null as string | null,
        },
        {
          key: "storage",
          name: "Lưu trữ tệp (Storage)",
          ok: health.services.storage.ok,
          message: health.services.storage.message,
          meta: null as string | null,
        },
        {
          key: "gemini",
          name: "Mô hình AI (Gemini)",
          ok: health.services.gemini.ok,
          message: health.services.gemini.message,
          meta: health.services.gemini.model || null,
        },
        {
          key: "embeddings",
          name: "Embedding & Tìm kiếm",
          ok: health.services.embeddings.ok,
          message: health.services.embeddings.message,
          meta: health.services.embeddings.model || null,
        },
      ]
    : [];

  const failedServiceCount = serviceRows.filter((svc) => !svc.ok).length;
  const allServicesOk = serviceRows.length > 0 && failedServiceCount === 0;

  return (
    <div className="mx-auto max-w-6xl space-y-6 px-5 py-6 lg:px-8">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 pb-5">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Tổng quan quản trị
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            Theo dõi nhanh tài khoản, lớp học, học liệu và tình trạng các dịch vụ hệ thống.
          </p>
        </div>

        <button
          type="button"
          onClick={() => setOverviewTick((n) => n + 1)}
          disabled={overviewLoading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50 transition"
        >
          <RefreshCw className="h-4 w-4" />
          Làm mới số liệu
        </button>
      </header>

      {/* Khối số liệu tổng quan */}
      {overviewLoading ? (
        <div className="flex items-center gap-2 rounded-2xl border border-slate-200 bg-white px-6 py-10 text-sm text-slate-500 shadow-sm">
          <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
          Đang tải số liệu tổng quan…
        </div>
      ) : overviewError ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-rose-200 bg-rose-50 px-5 py-4 text-sm text-rose-700"
        >
          <span className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0" />
            {overviewError}
          </span>
          <button
            type="button"
            onClick={() => setOverviewTick((n) => n + 1)}
            className="rounded-lg border border-rose-300 bg-white px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-50"
          >
            Thử lại
          </button>
        </div>
      ) : overview ? (
        <div className="space-y-6">
          {/* Các mục cần xử lý & chỉ số chính */}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Link
              href="/admin/classrooms?unassigned=1"
              className={`group rounded-2xl border p-5 shadow-sm transition ${
                overview.classrooms_unassigned > 0
                  ? "border-amber-200 bg-amber-50/50 hover:border-amber-300"
                  : "border-slate-200 bg-white hover:border-blue-300"
              }`}
            >
              <div className="flex items-center justify-between text-xs font-medium text-slate-600">
                <span>Lớp chưa có giáo viên</span>
                <ArrowUpRight className="h-4 w-4 text-slate-400 group-hover:text-blue-600" />
              </div>
              <div className="mt-3 flex items-baseline gap-2">
                <span
                  className={`text-3xl font-bold tabular-nums ${
                    overview.classrooms_unassigned > 0 ? "text-amber-700" : "text-slate-900"
                  }`}
                >
                  {overview.classrooms_unassigned}
                </span>
                <span className="text-xs text-slate-500">/ {overview.classrooms_total} lớp</span>
              </div>
              <p className="mt-2 text-xs text-slate-500">
                {overview.classrooms_unassigned > 0
                  ? "Bấm để phân công giáo viên phụ trách"
                  : "Tất cả các lớp đều đã có giáo viên"}
              </p>
            </Link>

            <Link
              href="/admin/classrooms?missing=1"
              className={`group rounded-2xl border p-5 shadow-sm transition ${
                overview.students_without_account > 0
                  ? "border-amber-200 bg-amber-50/50 hover:border-amber-300"
                  : "border-slate-200 bg-white hover:border-blue-300"
              }`}
            >
              <div className="flex items-center justify-between text-xs font-medium text-slate-600">
                <span>Học sinh chưa có tài khoản</span>
                <ArrowUpRight className="h-4 w-4 text-slate-400 group-hover:text-blue-600" />
              </div>
              <div className="mt-3 flex items-baseline gap-2">
                <span
                  className={`text-3xl font-bold tabular-nums ${
                    overview.students_without_account > 0 ? "text-amber-700" : "text-slate-900"
                  }`}
                >
                  {overview.students_without_account}
                </span>
                <span className="text-xs text-slate-500">/ {overview.students_total} học sinh</span>
              </div>
              <p className="mt-2 text-xs text-slate-500">
                {overview.students_without_account > 0
                  ? "Bấm để xem lớp học và cấp tài khoản"
                  : "Mọi học sinh trong lớp đều đã có tài khoản"}
              </p>
              {overview.students_without_classroom > 0 && (
                <p className="mt-1 text-xs font-medium text-slate-600">
                  {overview.students_without_classroom} học sinh chưa xếp lớp
                </p>
              )}
            </Link>

            <Link
              href="/admin/users"
              className="group rounded-2xl border border-slate-200 bg-white p-5 shadow-sm transition hover:border-blue-300"
            >
              <div className="flex items-center justify-between text-xs font-medium text-slate-600">
                <span className="inline-flex items-center gap-1.5">
                  <Users className="h-4 w-4 text-blue-600" />
                  Tài khoản hoạt động
                </span>
                <ArrowUpRight className="h-4 w-4 text-slate-400 group-hover:text-blue-600" />
              </div>
              <div className="mt-3 text-3xl font-bold tabular-nums text-slate-900">
                {totalActiveUsers}
              </div>
              <p className="mt-2 text-xs text-slate-500">
                {overview.active_users_by_role.admin} quản trị ·{" "}
                {overview.active_users_by_role.teacher} giáo viên ·{" "}
                {overview.active_users_by_role.student} học sinh
              </p>
            </Link>

            <Link
              href="/materials"
              className="group rounded-2xl border border-slate-200 bg-white p-5 shadow-sm transition hover:border-blue-300"
            >
              <div className="flex items-center justify-between text-xs font-medium text-slate-600">
                <span className="inline-flex items-center gap-1.5">
                  <BookOpen className="h-4 w-4 text-blue-600" />
                  Tài liệu học liệu & đề
                </span>
                <ArrowUpRight className="h-4 w-4 text-slate-400 group-hover:text-blue-600" />
              </div>
              <div className="mt-3 text-3xl font-bold tabular-nums text-slate-900">
                {totalDocuments}
              </div>
              <p className="mt-2 text-xs text-slate-500">
                {overview.documents_by_index_status.ready} sẵn sàng ·{" "}
                {overview.documents_by_index_status.failed} lỗi
              </p>
            </Link>
          </div>

          {/* Chi tiết tài khoản theo vai trò & tài liệu theo trạng thái lập chỉ mục */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
              <div className="mb-4 flex items-center justify-between">
                <h2 className="inline-flex items-center gap-2 text-sm font-semibold text-slate-900">
                  <School className="h-4 w-4 text-blue-600" />
                  Tài khoản hoạt động theo vai trò
                </h2>
                <Link href="/admin/users" className="text-xs font-medium text-blue-600 hover:underline">
                  Quản lý tài khoản
                </Link>
              </div>
              <dl className="grid grid-cols-3 gap-3">
                <div className="rounded-xl border border-slate-200/80 bg-slate-50/60 p-3.5">
                  <dt className="text-xs text-slate-500">Quản trị viên</dt>
                  <dd className="mt-1 font-mono text-2xl font-semibold text-slate-900">
                    {overview.active_users_by_role.admin}
                  </dd>
                </div>
                <div className="rounded-xl border border-slate-200/80 bg-slate-50/60 p-3.5">
                  <dt className="text-xs text-slate-500">Giáo viên</dt>
                  <dd className="mt-1 font-mono text-2xl font-semibold text-slate-900">
                    {overview.active_users_by_role.teacher}
                  </dd>
                </div>
                <div className="rounded-xl border border-slate-200/80 bg-slate-50/60 p-3.5">
                  <dt className="text-xs text-slate-500">Học sinh</dt>
                  <dd className="mt-1 font-mono text-2xl font-semibold text-slate-900">
                    {overview.active_users_by_role.student}
                  </dd>
                </div>
              </dl>
            </section>

            <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
              <div className="mb-4 flex items-center justify-between">
                <h2 className="inline-flex items-center gap-2 text-sm font-semibold text-slate-900">
                  <BookOpen className="h-4 w-4 text-blue-600" />
                  Tài liệu theo trạng thái lập chỉ mục
                </h2>
                <Link href="/materials" className="text-xs font-medium text-blue-600 hover:underline">
                  Mở Học liệu
                </Link>
              </div>
              <div className="flex flex-wrap gap-2">
                {INDEX_STATUS_LABELS.map(({ key, label, badgeClass }) => (
                  <div
                    key={key}
                    className={`inline-flex items-center gap-2 rounded-lg border px-3 py-2 text-xs font-medium ${badgeClass}`}
                  >
                    <span>{label}</span>
                    <span className="font-mono text-sm font-semibold">
                      {overview.documents_by_index_status[key]}
                    </span>
                  </div>
                ))}
              </div>
            </section>
          </div>
        </div>
      ) : null}

      {/* Khối Tình trạng dịch vụ (độc lập, không chặn phần số liệu) */}
      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Server className="h-5 w-5 text-blue-600" />
            <h2 className="text-base font-semibold text-slate-900">Tình trạng dịch vụ</h2>
            {!healthLoading && !healthError && serviceRows.length > 0 && (
              <span
                className={`rounded-full border px-2.5 py-0.5 text-xs font-medium ${
                  allServicesOk
                    ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                    : "border-amber-200 bg-amber-50 text-amber-700"
                }`}
              >
                {allServicesOk
                  ? "Hệ thống ổn định"
                  : `${failedServiceCount} dịch vụ cần chú ý`}
              </span>
            )}
          </div>

          <button
            type="button"
            disabled={healthLoading}
            onClick={() => setHealthTick((n) => n + 1)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50 transition"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${healthLoading ? "animate-spin" : ""}`} />
            {healthLoading ? "Đang kiểm tra…" : "Kiểm tra lại"}
          </button>
        </div>

        {healthLoading ? (
          <div className="flex items-center gap-2 py-6 text-sm text-slate-500">
            <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
            Đang kiểm tra kết nối 4 dịch vụ (tối đa 20 giây)…
          </div>
        ) : healthError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
          >
            <span className="flex items-center gap-2">
              <AlertCircle className="h-4 w-4 shrink-0" />
              {healthError}
            </span>
            <button
              type="button"
              onClick={() => setHealthTick((n) => n + 1)}
              className="rounded-lg border border-rose-300 bg-white px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-50"
            >
              Thử lại
            </button>
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            {serviceRows.map((svc) => (
              <div
                key={svc.key}
                className={`rounded-xl border p-4 ${
                  svc.ok
                    ? "border-slate-200 bg-slate-50/40"
                    : "border-rose-200 bg-rose-50/50"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-sm font-semibold text-slate-900">{svc.name}</h3>
                  <span
                    className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs font-medium ${
                      svc.ok
                        ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                        : "border-rose-200 bg-rose-50 text-rose-700"
                    }`}
                  >
                    {svc.ok ? (
                      <>
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        Ổn định
                      </>
                    ) : (
                      <>
                        <XCircle className="h-3.5 w-3.5" />
                        Lỗi
                      </>
                    )}
                  </span>
                </div>
                {svc.meta && (
                  <p className="mt-1 font-mono text-[11px] text-slate-500">{svc.meta}</p>
                )}
                <p
                  className={`mt-2 text-xs leading-5 ${
                    svc.ok ? "text-slate-600" : "font-medium text-rose-700"
                  }`}
                >
                  {svc.message}
                </p>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
