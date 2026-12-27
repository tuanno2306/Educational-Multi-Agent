"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  BarChart3,
  Cpu,
  LoaderCircle,
  RefreshCw,
  Users,
} from "lucide-react";
import { api } from "@/lib/api";
import { ROLE_LABEL } from "@/lib/navigation";
import type { AdminUsageByDay, AdminUsageResponse, UsageWindowDays } from "@/lib/types";

const DAY_OPTIONS: UsageWindowDays[] = [7, 30, 90];

const FEATURE_LABELS: Record<string, string> = {
  assessment: "Chấm bài từ PDF",
  generation: "Sinh đề",
  evaluation: "Kiểm định đề",
  grading: "Chấm bài online",
  planning: "Lập kế hoạch đề",
  ability: "Đề xuất năng lực",
};

const INT_FMT = new Intl.NumberFormat("vi-VN");

function formatInt(n: number): string {
  return INT_FMT.format(n);
}

function formatCompactTokens(n: number): string {
  if (n >= 1_000_000_000) return `${(n / 1_000_000_000).toFixed(1).replace(".", ",")}B`;
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1).replace(".", ",")}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(n >= 10_000 ? 0 : 1).replace(".", ",")}K`;
  return String(n);
}

function formatDayShort(iso: string): string {
  const [, month, day] = iso.split("-");
  return month && day ? `${day}/${month}` : iso;
}

function formatDayFull(iso: string): string {
  const [year, month, day] = iso.split("-");
  return year && month && day ? `${day}/${month}/${year}` : iso;
}

function featureLabel(feature: string): string {
  return FEATURE_LABELS[feature] ?? "Khác";
}

function computeNiceMax(maxVal: number): number {
  if (maxVal <= 4) return 4;
  const rawStep = maxVal / 4;
  const magnitude = Math.pow(10, Math.floor(Math.log10(rawStep)));
  const normalized = rawStep / magnitude;
  let niceStep = 10;
  if (normalized <= 1) niceStep = 1;
  else if (normalized <= 2) niceStep = 2;
  else if (normalized <= 2.5) niceStep = 2.5;
  else if (normalized <= 5) niceStep = 5;
  return Math.ceil(niceStep * magnitude) * 4;
}

function DailyTokenChart({ byDay }: { byDay: AdminUsageByDay[] }) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [containerWidth, setContainerWidth] = useState(0);
  const [activeIndex, setActiveIndex] = useState<number | null>(null);

  const count = byDay.length;
  const maxRaw = useMemo(
    () => byDay.reduce((max, row) => (row.total_tokens > max ? row.total_tokens : max), 0),
    [byDay]
  );
  const niceMax = computeNiceMax(maxRaw);

  const marginLeft = 56;
  const marginRight = 20;
  const marginTop = 20;
  const marginBottom = 34;
  const plotHeight = 200;
  const svgHeight = marginTop + plotHeight + marginBottom;

  const minSvgWidth = count <= 7 ? 300 : count <= 30 ? 520 : 820;
  const svgWidth = Math.max(containerWidth, minSvgWidth);
  const needsHorizontalScroll = containerWidth > 0 && svgWidth > containerWidth;
  const plotWidth = svgWidth - marginLeft - marginRight;
  const slotWidth = count > 0 ? plotWidth / count : plotWidth;
  const barWidth =
    count <= 7
      ? Math.min(44, Math.max(16, slotWidth * 0.55))
      : count <= 30
      ? Math.max(8, slotWidth * 0.65)
      : Math.max(5, slotWidth * 0.68);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const measure = () => {
      const width = Math.floor(el.clientWidth);
      setContainerWidth((prev) => (prev === width ? prev : width));
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    setActiveIndex(null);
  }, [byDay]);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (containerWidth > 0 && svgWidth > containerWidth) {
      el.scrollLeft = Math.max(0, el.scrollWidth - el.clientWidth);
    } else {
      el.scrollLeft = 0;
    }
  }, [byDay, containerWidth, svgWidth]);

  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((ratio) => ({
    value: Math.round(niceMax * ratio),
    y: marginTop + plotHeight * (1 - ratio),
  }));

  const xLabelStep = count <= 7 ? 1 : count <= 30 ? 5 : 10;
  const shouldShowXLabel = (idx: number) => {
    if (count <= 7) return true;
    if (idx === count - 1) return true;
    if (idx % xLabelStep === 0 && count - 1 - idx >= Math.ceil(xLabelStep / 2)) return true;
    return false;
  };

  const activeDay = activeIndex !== null ? byDay[activeIndex] ?? null : null;
  const activeCenterX =
    activeIndex !== null ? marginLeft + activeIndex * slotWidth + slotWidth / 2 : 0;

  const edgeThreshold = Math.min(130, svgWidth / 2);
  const tooltipAlignClass =
    activeCenterX < edgeThreshold
      ? "left-2 translate-x-0"
      : activeCenterX > svgWidth - edgeThreshold
      ? "right-2 translate-x-0"
      : "-translate-x-1/2";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
        <span>Đơn vị trục dọc: token</span>
        {needsHorizontalScroll && <span>Vuốt ngang để xem các ngày trước</span>}
      </div>

      <div
        ref={scrollRef}
        data-usage-chart-scroll=""
        className="w-full overflow-x-auto pb-2"
        onMouseLeave={() => setActiveIndex(null)}
      >
        <div className="relative" style={{ width: `${svgWidth}px` }}>
          {activeDay && activeIndex !== null && (
            <div
              role="status"
              aria-live="polite"
              style={
                activeCenterX >= edgeThreshold && activeCenterX <= svgWidth - edgeThreshold
                  ? { left: `${activeCenterX}px` }
                  : undefined
              }
              className={`pointer-events-none absolute top-1 z-10 whitespace-nowrap rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white shadow-md ${tooltipAlignClass}`}
            >
              <p className="font-semibold">{formatDayFull(activeDay.day)}</p>
              <p className="mt-0.5 font-mono text-blue-200">
                {formatInt(activeDay.total_tokens)} token
              </p>
              <p className="text-[11px] text-slate-300">
                {formatInt(activeDay.requests)} lượt
                {activeDay.error_count > 0 ? ` · ${formatInt(activeDay.error_count)} lỗi` : ""}
              </p>
            </div>
          )}

          <svg
            width={svgWidth}
            height={svgHeight}
            viewBox={`0 0 ${svgWidth} ${svgHeight}`}
            role="img"
            aria-label={`Biểu đồ cột tổng token theo ngày trong ${count} ngày`}
            className="block select-none"
          >
            {/* Lưới ngang & nhãn trục Y */}
            {yTicks.map((tick) => (
              <g key={tick.value}>
                <line
                  x1={marginLeft}
                  y1={tick.y}
                  x2={svgWidth - marginRight}
                  y2={tick.y}
                  stroke={tick.value === 0 ? "#cbd5e1" : "#e2e8f0"}
                  strokeDasharray={tick.value === 0 ? undefined : "3 3"}
                />
                <text
                  x={marginLeft - 8}
                  y={tick.y + 4}
                  textAnchor="end"
                  className="fill-slate-500 text-[11px] font-mono"
                >
                  {formatCompactTokens(tick.value)}
                </text>
              </g>
            ))}

            {/* Đường trục Y */}
            <line
              x1={marginLeft}
              y1={marginTop}
              x2={marginLeft}
              y2={marginTop + plotHeight}
              stroke="#cbd5e1"
            />

            {/* Các cột ngày (một màu xanh, tương tác hover + focus) */}
            {byDay.map((row, idx) => {
              const xSlot = marginLeft + idx * slotWidth;
              const xBar = xSlot + (slotWidth - barWidth) / 2;
              const ratio = maxRaw > 0 ? row.total_tokens / niceMax : 0;
              const barHeight =
                row.total_tokens > 0 ? Math.max(2, ratio * plotHeight) : 0;
              const yBar = marginTop + plotHeight - barHeight;
              const isActive = activeIndex === idx;

              return (
                <g
                  key={row.day}
                  tabIndex={0}
                  role="button"
                  aria-label={`Ngày ${formatDayFull(row.day)}: ${formatInt(row.total_tokens)} token, ${formatInt(row.requests)} lượt${row.error_count > 0 ? `, ${formatInt(row.error_count)} lỗi` : ""}`}
                  className="cursor-pointer outline-none"
                  onMouseEnter={() => setActiveIndex(idx)}
                  onFocus={() => setActiveIndex(idx)}
                  onBlur={() => setActiveIndex((curr) => (curr === idx ? null : curr))}
                >
                  {/* Nền nhấn khi rê chuột/focus */}
                  <rect
                    x={xSlot}
                    y={marginTop}
                    width={slotWidth}
                    height={plotHeight}
                    fill={isActive ? "#eff6ff" : "transparent"}
                  />

                  {/* Cột dữ liệu */}
                  {barHeight > 0 && (
                    <rect
                      x={xBar}
                      y={yBar}
                      width={barWidth}
                      height={barHeight}
                      rx={Math.min(3, barWidth / 3)}
                      fill={isActive ? "#1d4ed8" : "#2563eb"}
                    />
                  )}

                  {/* Nhãn trục X */}
                  {shouldShowXLabel(idx) && (
                    <text
                      x={xSlot + slotWidth / 2}
                      y={marginTop + plotHeight + 20}
                      textAnchor="middle"
                      className="fill-slate-500 text-[11px] font-mono"
                    >
                      {formatDayShort(row.day)}
                    </text>
                  )}
                </g>
              );
            })}
          </svg>
        </div>
      </div>

      {/* Bảng số liệu thay thế trong <details> */}
      <details className="rounded-xl border border-slate-200 bg-slate-50/50">
        <summary className="cursor-pointer select-none px-4 py-2.5 text-xs font-medium text-slate-700 hover:text-slate-900">
          Xem bảng số liệu theo ngày ({byDay.length} ngày)
        </summary>
        <div className="max-h-72 overflow-auto border-t border-slate-200 bg-white">
          <table className="w-full border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                <th className="px-4 py-2">Ngày</th>
                <th className="px-4 py-2 text-right">Số lượt</th>
                <th className="px-4 py-2 text-right">Lượt lỗi</th>
                <th className="px-4 py-2 text-right">Tổng token</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {byDay.map((row) => (
                <tr key={row.day} className="hover:bg-slate-50/60">
                  <td className="px-4 py-2 font-mono text-slate-700 whitespace-nowrap">
                    {formatDayFull(row.day)}
                  </td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums text-slate-800">
                    {formatInt(row.requests)}
                  </td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums text-slate-600">
                    {formatInt(row.error_count)}
                  </td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums font-medium text-slate-900">
                    {formatInt(row.total_tokens)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

export default function AdminUsagePage() {
  const [days, setDays] = useState<UsageWindowDays>(30);
  const [data, setData] = useState<AdminUsageResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [reloadTick, setReloadTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    api
      .getAdminUsage(days, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setData(res);
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) {
          setError(
            e instanceof Error ? e.message : "Không thể tải thống kê lượt dùng AI."
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [days, reloadTick]);

  const errorRate =
    data && data.totals.requests > 0
      ? ((data.totals.error_count / data.totals.requests) * 100).toFixed(1)
      : null;

  return (
    <div className="mx-auto max-w-6xl min-w-0 space-y-6 px-4 py-6 sm:px-5 lg:px-8">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 pb-5">
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Lượt dùng AI
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            Thống kê số lượt gọi Gemini và lượng token tiêu thụ theo ngày, người dùng và chức năng.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div
            role="group"
            aria-label="Khoảng thời gian thống kê"
            className="inline-flex rounded-lg border border-slate-200 bg-white p-0.5 shadow-sm"
          >
            {DAY_OPTIONS.map((option) => (
              <button
                key={option}
                type="button"
                aria-pressed={days === option}
                onClick={() => setDays(option)}
                className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${
                  days === option
                    ? "bg-blue-600 text-white shadow-sm"
                    : "text-slate-600 hover:bg-slate-50 hover:text-slate-900"
                }`}
              >
                {option} ngày
              </button>
            ))}
          </div>

          <button
            type="button"
            disabled={loading}
            onClick={() => setReloadTick((n) => n + 1)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50 transition"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Làm mới
          </button>
        </div>
      </header>

      {loading ? (
        <div className="flex items-center gap-2 rounded-2xl border border-slate-200 bg-white px-6 py-10 text-sm text-slate-500 shadow-sm">
          <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
          Đang tải thống kê lượt dùng AI ({days} ngày)…
        </div>
      ) : error ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-rose-200 bg-rose-50 px-5 py-4 text-sm text-rose-700"
        >
          <span className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0" />
            {error}
          </span>
          <button
            type="button"
            onClick={() => setReloadTick((n) => n + 1)}
            className="rounded-lg border border-rose-300 bg-white px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-50"
          >
            Thử lại
          </button>
        </div>
      ) : data ? (
        <div className="min-w-0 space-y-6">
          {/* Các số tổng */}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
              <div className="flex items-center gap-2 text-xs font-medium text-slate-600">
                <Activity className="h-4 w-4 text-blue-600" />
                Tổng lượt gọi AI
              </div>
              <div className="mt-3 text-3xl font-bold font-mono tabular-nums text-slate-900">
                {formatInt(data.totals.requests)}
              </div>
              <p className="mt-2 text-xs text-slate-500">
                {formatInt(data.totals.requests - data.totals.error_count)} lượt thành công trong{" "}
                {data.days} ngày qua
              </p>
            </div>

            <div
              className={`rounded-2xl border p-5 shadow-sm ${
                data.totals.error_count > 0
                  ? "border-amber-200 bg-amber-50/40"
                  : "border-slate-200 bg-white"
              }`}
            >
              <div className="flex items-center gap-2 text-xs font-medium text-slate-600">
                <AlertTriangle
                  className={`h-4 w-4 ${
                    data.totals.error_count > 0 ? "text-amber-600" : "text-slate-400"
                  }`}
                />
                Lượt lỗi
              </div>
              <div
                className={`mt-3 text-3xl font-bold font-mono tabular-nums ${
                  data.totals.error_count > 0 ? "text-amber-700" : "text-slate-900"
                }`}
              >
                {formatInt(data.totals.error_count)}
              </div>
              <p className="mt-2 text-xs text-slate-500">
                {errorRate !== null ? `Chiếm ${errorRate}% tổng số lượt gọi` : "Không có lỗi"}
              </p>
            </div>

            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
              <div className="flex items-center gap-2 text-xs font-medium text-slate-600">
                <Cpu className="h-4 w-4 text-blue-600" />
                Tổng token
              </div>
              <div className="mt-3 text-3xl font-bold font-mono tabular-nums text-slate-900">
                {formatInt(data.totals.total_tokens)}
              </div>
              <p className="mt-2 text-xs text-slate-500">
                Đầu vào {formatInt(data.totals.prompt_tokens)} · Đầu ra{" "}
                {formatInt(data.totals.completion_tokens)}
              </p>
            </div>
          </div>

          {data.totals.requests === 0 ? (
            <section className="rounded-2xl border border-slate-200 bg-white px-6 py-12 text-center shadow-sm">
              <BarChart3 className="mx-auto h-8 w-8 text-slate-300" />
              <h2 className="mt-3 text-base font-semibold text-slate-900">
                Chưa có dữ liệu lượt dùng AI
              </h2>
              <p className="mt-1 text-sm text-slate-500">
                Chưa có lượt gọi Gemini nào trong {data.days} ngày qua (theo giờ Việt Nam).
              </p>
            </section>
          ) : (
            <>
              {/* Biểu đồ cột token theo ngày */}
              <section className="min-w-0 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <h2 className="inline-flex items-center gap-2 text-sm font-semibold text-slate-900">
                    <BarChart3 className="h-4 w-4 text-blue-600" />
                    Token tiêu thụ theo ngày ({data.days} ngày qua)
                  </h2>
                  <span className="text-xs text-slate-500">Múi giờ Việt Nam (UTC+7)</span>
                </div>
                <DailyTokenChart byDay={data.by_day} />
              </section>

              {/* Hai bảng chi tiết: theo giáo viên / tài khoản & theo chức năng */}
              <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
                <section className="min-w-0 overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
                  <div className="border-b border-slate-200 px-5 py-3.5">
                    <h2 className="inline-flex items-center gap-2 text-sm font-semibold text-slate-900">
                      <Users className="h-4 w-4 text-blue-600" />
                      Theo người dùng
                    </h2>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left text-sm">
                      <thead>
                        <tr className="border-b border-slate-200 bg-slate-50/70 text-xs font-semibold uppercase tracking-wider text-slate-500">
                          <th className="px-4 py-2.5">Người dùng</th>
                          <th className="px-4 py-2.5">Vai trò</th>
                          <th className="px-4 py-2.5 text-right">Lượt</th>
                          <th className="px-4 py-2.5 text-right">Token</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {data.by_user.map((row, idx) => (
                          <tr
                            key={row.user_id ?? `deleted-${idx}`}
                            className="hover:bg-slate-50/60"
                          >
                            <td className="px-4 py-2.5">
                              <p
                                className={`font-medium ${
                                  row.user_id ? "text-slate-900" : "italic text-slate-500"
                                }`}
                              >
                                {row.full_name}
                              </p>
                              {row.username && (
                                <p className="font-mono text-xs text-slate-500">
                                  @{row.username}
                                </p>
                              )}
                            </td>
                            <td className="px-4 py-2.5 text-xs text-slate-600 whitespace-nowrap">
                              {row.role ? ROLE_LABEL[row.role] : "—"}
                            </td>
                            <td className="px-4 py-2.5 text-right font-mono tabular-nums text-slate-800 whitespace-nowrap">
                              <span>{formatInt(row.requests)}</span>
                              {row.error_count > 0 && (
                                <span className="ml-1 text-xs text-amber-700">
                                  ({formatInt(row.error_count)} lỗi)
                                </span>
                              )}
                            </td>
                            <td className="px-4 py-2.5 text-right font-mono tabular-nums font-medium text-slate-900 whitespace-nowrap">
                              {formatInt(row.total_tokens)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>

                <section className="min-w-0 overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
                  <div className="border-b border-slate-200 px-5 py-3.5">
                    <h2 className="inline-flex items-center gap-2 text-sm font-semibold text-slate-900">
                      <Cpu className="h-4 w-4 text-blue-600" />
                      Theo chức năng
                    </h2>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left text-sm">
                      <thead>
                        <tr className="border-b border-slate-200 bg-slate-50/70 text-xs font-semibold uppercase tracking-wider text-slate-500">
                          <th className="px-4 py-2.5">Chức năng</th>
                          <th className="px-4 py-2.5 text-right">Lượt</th>
                          <th className="px-4 py-2.5 text-right">Token</th>
                          <th className="px-4 py-2.5 text-right">Tỷ lệ</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {data.by_feature.map((row) => {
                          const share =
                            data.totals.total_tokens > 0
                              ? ((row.total_tokens / data.totals.total_tokens) * 100).toFixed(1)
                              : data.totals.requests > 0
                              ? ((row.requests / data.totals.requests) * 100).toFixed(1)
                              : "0.0";
                          return (
                            <tr key={row.feature} className="hover:bg-slate-50/60">
                              <td className="px-4 py-2.5 font-medium text-slate-900">
                                {featureLabel(row.feature)}
                              </td>
                              <td className="px-4 py-2.5 text-right font-mono tabular-nums text-slate-800 whitespace-nowrap">
                                <span>{formatInt(row.requests)}</span>
                                {row.error_count > 0 && (
                                  <span className="ml-1 text-xs text-amber-700">
                                    ({formatInt(row.error_count)} lỗi)
                                  </span>
                                )}
                              </td>
                              <td className="px-4 py-2.5 text-right font-mono tabular-nums font-medium text-slate-900 whitespace-nowrap">
                                {formatInt(row.total_tokens)}
                              </td>
                              <td className="px-4 py-2.5 text-right font-mono tabular-nums text-xs text-slate-600 whitespace-nowrap">
                                {share}%
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </section>
              </div>
            </>
          )}
        </div>
      ) : null}
    </div>
  );
}
