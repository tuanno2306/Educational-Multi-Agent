"use client";

import { useMemo, useState } from "react";
import { formatDateTime, formatScore } from "@/lib/assignments";
import type { AbilityDimensionRef } from "@/lib/types";

export interface AbilityTrendPoint {
  created_at: string;
  scores: Record<string, number>;
}

export interface AbilityTrendExtraColumn<T extends AbilityTrendPoint> {
  header: string;
  render: (item: T, index: number) => React.ReactNode;
}

interface AbilityTrendProps<T extends AbilityTrendPoint> {
  dimensions: AbilityDimensionRef[];
  items: T[];
  extraColumns?: AbilityTrendExtraColumn<T>[];
  emptyMessage?: string;
}

const CHART_WIDTH = 280;
const CHART_HEIGHT = 136;
const PAD_LEFT = 24;
const PAD_RIGHT = 10;
const PAD_TOP = 12;
const PAD_BOTTOM = 24;
const PLOT_W = CHART_WIDTH - PAD_LEFT - PAD_RIGHT;
const PLOT_H = CHART_HEIGHT - PAD_TOP - PAD_BOTTOM;
const LINE_COLOR = "#2563eb";
const GRID_LEVELS = [1, 5, 10] as const;

const shortDateFormat = new Intl.DateTimeFormat("vi-VN", {
  day: "2-digit",
  month: "2-digit",
});

function formatShortDate(ms: number): string {
  const date = new Date(ms);
  return Number.isNaN(date.getTime()) ? "" : shortDateFormat.format(date);
}

function parseTimestamp(iso: string): number {
  const ms = new Date(iso).getTime();
  return Number.isFinite(ms) ? ms : 0;
}

function yForScore(score: number): number {
  const clamped = Math.max(1, Math.min(10, score));
  return PAD_TOP + ((10 - clamped) / 9) * PLOT_H;
}

function formatDelta(delta: number): { label: string; kind: "up" | "down" | "flat" } {
  const rounded = Math.round(delta * 100) / 100;
  if (rounded > 0) return { label: `+${formatScore(rounded)}`, kind: "up" };
  if (rounded < 0) return { label: `−${formatScore(Math.abs(rounded))}`, kind: "down" };
  return { label: "Chưa đổi", kind: "flat" };
}

export function AbilityTrend<T extends AbilityTrendPoint>({
  dimensions,
  items,
  extraColumns = [],
  emptyMessage = "Chưa có dữ liệu lịch sử thay đổi năng lực.",
}: AbilityTrendProps<T>) {
  const [nowMs] = useState(() => Date.now());

  const timeDomain = useMemo(() => {
    const timestamps = items
      .map((item) => parseTimestamp(item.created_at))
      .filter((ms) => ms > 0);
    if (timestamps.length === 0) return { minMs: nowMs, maxMs: nowMs };
    const minMs = Math.min(...timestamps);
    const maxData = Math.max(...timestamps);
    return { minMs, maxMs: Math.max(nowMs, maxData) };
  }, [items, nowMs]);

  if (dimensions.length === 0 || items.length === 0) {
    return (
      <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50/50 px-5 py-8 text-center text-sm text-slate-600">
        {emptyMessage}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {dimensions.map((dimension) => (
          <DimensionTrendCard
            key={dimension.code}
            dimension={dimension}
            items={items}
            minMs={timeDomain.minMs}
            maxMs={timeDomain.maxMs}
          />
        ))}
      </div>

      <details className="rounded-xl border border-slate-200 bg-slate-50/40 p-3.5 text-sm">
        <summary className="cursor-pointer font-medium text-slate-700 hover:text-slate-900">
          Xem dạng bảng ({items.length} mốc)
        </summary>
        <div className="mt-3 overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full text-left text-xs sm:text-sm">
            <thead className="bg-slate-50 text-xs text-slate-500">
              <tr>
                <th scope="col" className="whitespace-nowrap px-3 py-2 font-medium">
                  Thời điểm
                </th>
                {extraColumns.map((col) => (
                  <th key={col.header} scope="col" className="whitespace-nowrap px-3 py-2 font-medium">
                    {col.header}
                  </th>
                ))}
                {dimensions.map((dim) => (
                  <th key={dim.code} scope="col" className="px-3 py-2 text-right font-medium">
                    {dim.name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {items.map((item, idx) => (
                <tr key={`${item.created_at}:${idx}`}>
                  <td className="whitespace-nowrap px-3 py-2 text-slate-700">
                    {formatDateTime(item.created_at)}
                  </td>
                  {extraColumns.map((col) => (
                    <td key={col.header} className="px-3 py-2 text-slate-700">
                      {col.render(item, idx)}
                    </td>
                  ))}
                  {dimensions.map((dim) => {
                    const score = item.scores[dim.code];
                    return (
                      <td
                        key={dim.code}
                        className="whitespace-nowrap px-3 py-2 text-right font-mono tabular-nums text-slate-900"
                      >
                        {typeof score === "number" && Number.isFinite(score)
                          ? formatScore(score)
                          : "—"}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

interface PlottedPoint {
  index: number;
  created_at: string;
  ms: number;
  score: number;
  x: number;
  y: number;
}

function DimensionTrendCard({
  dimension,
  items,
  minMs,
  maxMs,
}: {
  dimension: AbilityDimensionRef;
  items: AbilityTrendPoint[];
  minMs: number;
  maxMs: number;
}) {
  const [activeIndex, setActiveIndex] = useState<number | null>(null);

  const points: PlottedPoint[] = useMemo(() => {
    const span = maxMs - minMs;
    const rawPoints: Array<{ order: number; created_at: string; ms: number; score: number }> = [];
    for (const item of items) {
      const raw = item.scores[dimension.code];
      if (typeof raw !== "number" || !Number.isFinite(raw)) continue;
      rawPoints.push({
        order: rawPoints.length,
        created_at: item.created_at,
        ms: parseTimestamp(item.created_at),
        score: raw,
      });
    }
    rawPoints.sort((a, b) => a.ms - b.ms || a.order - b.order);
    return rawPoints.map((pt, index) => {
      const ratio = span > 0 ? Math.max(0, Math.min(1, (pt.ms - minMs) / span)) : 0;
      return {
        index,
        created_at: pt.created_at,
        ms: pt.ms,
        score: pt.score,
        x: PAD_LEFT + ratio * PLOT_W,
        y: yForScore(pt.score),
      };
    });
  }, [dimension.code, items, minMs, maxMs]);

  if (points.length === 0) {
    return (
      <article className="flex flex-col justify-between rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="text-sm font-semibold text-slate-900">{dimension.name}</h3>
        <p className="mt-3 text-sm text-slate-500">Chưa có dữ liệu.</p>
      </article>
    );
  }

  const first = points[0];
  const latest = points[points.length - 1];

  if (points.length === 1) {
    return (
      <article className="flex flex-col justify-between space-y-2 rounded-xl border border-slate-200 bg-white p-4">
        <h3 className="break-words text-sm font-semibold text-slate-900">{dimension.name}</h3>
        <div className="flex flex-wrap items-baseline gap-2">
          <span className="font-mono text-2xl font-bold tabular-nums text-slate-900">
            {formatScore(latest.score)}
          </span>
          <span className="text-xs text-slate-500">/10</span>
          <span className="rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 text-xs font-medium text-slate-600">
            Chưa có thay đổi
          </span>
        </div>
        <p className="text-xs text-slate-500">Mốc ghi nhận: {formatDateTime(latest.created_at)}</p>
      </article>
    );
  }

  const delta = formatDelta(latest.score - first.score);
  const deltaBadgeClass =
    delta.kind === "up"
      ? "border-blue-200 bg-blue-50 text-blue-700"
      : "border-slate-200 bg-slate-100 text-slate-700";

  const xEnd = PAD_LEFT + PLOT_W;
  const stepPath = [
    `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)}`,
    ...points.slice(1).map((pt) => `H ${pt.x.toFixed(1)} V ${pt.y.toFixed(1)}`),
    `H ${xEnd.toFixed(1)}`,
  ].join(" ");

  const activePoint = activeIndex !== null ? points[activeIndex] ?? null : null;
  const clustered =
    activePoint !== null
      ? points.filter((pt) => Math.abs(pt.x - activePoint.x) <= 16)
      : [];

  const ariaLabel = `Biểu đồ ${dimension.name}: điểm mới nhất ${formatScore(latest.score)} trên 10, ${
    delta.kind === "flat" ? "chưa đổi" : `thay đổi ${delta.label}`
  } so với mốc đầu ${formatScore(first.score)} qua ${points.length} mốc.`;

  return (
    <article className="flex flex-col space-y-2.5 rounded-xl border border-slate-200 bg-white p-4">
      <div className="space-y-1">
        <h3 className="break-words text-sm font-semibold leading-snug text-slate-900">
          {dimension.name}
        </h3>
        <div className="flex flex-wrap items-baseline gap-2">
          <span className="font-mono text-2xl font-bold tabular-nums text-slate-900">
            {formatScore(latest.score)}
          </span>
          <span className="text-xs text-slate-500">/10</span>
          <span
            className={`inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium ${deltaBadgeClass}`}
          >
            {delta.label}
          </span>
        </div>
      </div>

      <svg
        viewBox={`0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`}
        role="group"
        aria-label={ariaLabel}
        className="h-auto w-full select-none"
      >
        {GRID_LEVELS.map((level) => {
          const y = yForScore(level);
          return (
            <g key={level}>
              <line
                x1={PAD_LEFT}
                y1={y}
                x2={xEnd}
                y2={y}
                stroke="#e2e8f0"
                strokeWidth={1}
                strokeDasharray={level === 5 ? "3 3" : undefined}
              />
              <text
                x={PAD_LEFT - 5}
                y={y + 3}
                textAnchor="end"
                fontSize="9"
                fill="#94a3b8"
                className="font-mono"
              >
                {level}
              </text>
            </g>
          );
        })}

        <text x={PAD_LEFT} y={CHART_HEIGHT - 5} textAnchor="start" fontSize="9" fill="#94a3b8">
          {formatShortDate(minMs)}
        </text>
        <text x={xEnd} y={CHART_HEIGHT - 5} textAnchor="end" fontSize="9" fill="#94a3b8">
          Hôm nay
        </text>

        {activePoint && (
          <line
            x1={activePoint.x}
            y1={PAD_TOP}
            x2={activePoint.x}
            y2={PAD_TOP + PLOT_H}
            stroke="#93c5fd"
            strokeWidth={1}
            strokeDasharray="2 2"
          />
        )}

        <path
          d={stepPath}
          fill="none"
          stroke={LINE_COLOR}
          strokeWidth={2}
          strokeLinejoin="round"
        />

        {points.map((pt) => {
          const isActive = activeIndex === pt.index;
          return (
            <g
              key={`${pt.created_at}:${pt.index}`}
              role="button"
              tabIndex={0}
              aria-label={`${dimension.name}: ${formatScore(pt.score)} trên 10 lúc ${formatDateTime(pt.created_at)}`}
              className="cursor-pointer outline-none"
              onMouseEnter={() => setActiveIndex(pt.index)}
              onFocus={() => setActiveIndex(pt.index)}
              onClick={() => setActiveIndex(pt.index)}
              onKeyDown={(e) => {
                if (e.key === "Escape") setActiveIndex(null);
              }}
            >
              {/* Vùng bắt chuột/chạm tối thiểu 24px kể cả ở lưới 3 cột */}
              <circle cx={pt.x} cy={pt.y} r={16} fill="transparent" />
              {isActive && <circle cx={pt.x} cy={pt.y} r={7} fill="#dbeafe" />}
              <circle
                cx={pt.x}
                cy={pt.y}
                r={isActive ? 4.5 : 3.5}
                fill={LINE_COLOR}
                stroke="#ffffff"
                strokeWidth={1.5}
              />
            </g>
          );
        })}
      </svg>

      <div
        aria-live="polite"
        className="min-h-[2.75rem] rounded-lg border border-slate-100 bg-slate-50 px-2.5 py-1.5 text-xs text-slate-600"
      >
        {clustered.length > 0 ? (
          <ul className="space-y-1">
            {clustered.map((pt) => (
              <li
                key={`${pt.created_at}:${pt.index}`}
                className={`flex flex-wrap items-center justify-between gap-x-2 ${
                  pt.index === activeIndex ? "font-medium text-slate-900" : "text-slate-600"
                }`}
              >
                <span>{formatDateTime(pt.created_at)}</span>
                <strong className="font-mono text-slate-900">{formatScore(pt.score)}/10</strong>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-slate-400">Chạm hoặc rê chuột vào một mốc để xem ngày giờ và điểm.</p>
        )}
      </div>
    </article>
  );
}
