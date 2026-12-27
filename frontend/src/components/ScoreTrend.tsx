"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { formatDateTime, formatScore } from "@/lib/assignments";
import type { StudentProgressResult } from "@/lib/types";

interface ScoreTrendProps {
  items: StudentProgressResult[];
  emptyMessage?: string;
}

const MAX_BARS = 10;
const BAR_STEP = 68;
const BAR_WIDTH = 34;
const PAD_LEFT = 28;
const PAD_RIGHT = 16;
const PAD_TOP = 24;
const PAD_BOTTOM = 42;
const PLOT_H = 140;
const SVG_H = PAD_TOP + PLOT_H + PAD_BOTTOM;
const GRID_LEVELS = [0, 5, 10] as const;

function truncateLabel(title: string, maxLen = 11): string {
  const clean = title.trim();
  return clean.length > maxLen ? `${clean.slice(0, maxLen - 1)}…` : clean;
}

function yForScore(score: number): number {
  const clamped = Math.max(0, Math.min(10, score));
  return PAD_TOP + ((10 - clamped) / 10) * PLOT_H;
}

export function ScoreTrend({
  items,
  emptyMessage = "Chưa có bài nào được công bố điểm.",
}: ScoreTrendProps) {
  const [activeId, setActiveId] = useState<string | null>(null);
  const scroller = useRef<HTMLDivElement>(null);

  // Màn hình hẹp phải cuộn ngang: mở ra ở bài mới nhất.
  useEffect(() => {
    if (scroller.current) scroller.current.scrollLeft = scroller.current.scrollWidth;
  }, [items]);

  if (items.length === 0) {
    return (
      <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50/50 px-5 py-8 text-center text-sm text-slate-600">
        {emptyMessage}
      </div>
    );
  }

  const recent = items.slice(-MAX_BARS);
  const svgWidth = Math.max(300, PAD_LEFT + recent.length * BAR_STEP + PAD_RIGHT);
  const activeItem = recent.find((item) => item.submission_id === activeId) ?? null;

  const ariaLabel = `Biểu đồ điểm ${recent.length} bài gần nhất trên thang 10: ${recent
    .map((item) => `${item.title} ${formatScore(item.score)} điểm`)
    .join(", ")}.`;

  return (
    <div className="space-y-3">
      {items.length > MAX_BARS && (
        <p className="text-xs text-slate-500">
          Hiển thị {MAX_BARS} bài gần nhất trong tổng số {items.length} bài đã công bố.
        </p>
      )}

      <div className="rounded-xl border border-slate-200 bg-white p-4">
        <div ref={scroller} className="overflow-x-auto pb-1">
          <svg
            width={svgWidth}
            height={SVG_H}
            viewBox={`0 0 ${svgWidth} ${SVG_H}`}
            role="group"
            aria-label={ariaLabel}
            className="block select-none"
          >
            {GRID_LEVELS.map((level) => {
              const y = yForScore(level);
              return (
                <g key={level}>
                  <line
                    x1={PAD_LEFT}
                    y1={y}
                    x2={svgWidth - PAD_RIGHT}
                    y2={y}
                    stroke="#e2e8f0"
                    strokeWidth={1}
                    strokeDasharray={level === 5 ? "3 3" : undefined}
                  />
                  <text
                    x={PAD_LEFT - 6}
                    y={y + 3}
                    textAnchor="end"
                    fontSize="10"
                    fill="#94a3b8"
                    className="font-mono"
                  >
                    {level}
                  </text>
                </g>
              );
            })}

            {recent.map((item, idx) => {
              const centerX = PAD_LEFT + idx * BAR_STEP + BAR_STEP / 2;
              const barX = centerX - BAR_WIDTH / 2;
              const barY = yForScore(item.score);
              const barH = Math.max(2, PAD_TOP + PLOT_H - barY);
              const rectY = PAD_TOP + PLOT_H - barH;
              const isActive = activeId === item.submission_id;

              return (
                <g
                  key={item.submission_id}
                  role="button"
                  tabIndex={0}
                  aria-label={`${item.title}: ${formatScore(item.score)} trên 10, công bố lúc ${formatDateTime(item.published_at)}`}
                  className="cursor-pointer outline-none"
                  onMouseEnter={() => setActiveId(item.submission_id)}
                  onFocus={() => setActiveId(item.submission_id)}
                  onClick={() => setActiveId(item.submission_id)}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") setActiveId(null);
                  }}
                >
                  <title>{`${item.title} — ${formatScore(item.score)}/10 (${formatDateTime(item.published_at)})`}</title>
                  <rect
                    x={centerX - BAR_STEP / 2 + 4}
                    y={PAD_TOP}
                    width={BAR_STEP - 8}
                    height={PLOT_H + PAD_BOTTOM - 4}
                    fill="transparent"
                  />
                  <rect
                    x={barX}
                    y={rectY}
                    width={BAR_WIDTH}
                    height={barH}
                    rx={6}
                    fill={isActive ? "#1d4ed8" : "#2563eb"}
                    opacity={isActive ? 1 : 0.88}
                  />
                  <text
                    x={centerX}
                    y={rectY - 6}
                    textAnchor="middle"
                    fontSize="11"
                    fontWeight="600"
                    fill="#1e293b"
                    className="font-mono"
                  >
                    {formatScore(item.score)}
                  </text>
                  <text
                    x={centerX}
                    y={PAD_TOP + PLOT_H + 16}
                    textAnchor="middle"
                    fontSize="10"
                    fill={isActive ? "#1d4ed8" : "#475569"}
                    fontWeight={isActive ? "600" : "400"}
                  >
                    {truncateLabel(item.title)}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>

        <div
          aria-live="polite"
          className="mt-2 min-h-[2.75rem] rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-xs text-slate-600"
        >
          {activeItem ? (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="min-w-0 space-y-0.5">
                <p className="break-words font-semibold text-slate-900">{activeItem.title}</p>
                <p className="text-slate-500">
                  {activeItem.kind === "exam" ? "Đề kiểm tra" : "Đề luyện"} ·{" "}
                  {formatDateTime(activeItem.published_at)}
                </p>
              </div>
              <div className="flex items-center gap-3">
                <strong className="font-mono text-sm text-blue-700">
                  {formatScore(activeItem.score)}/10
                </strong>
                <Link
                  href={`/student/work/${activeItem.submission_id}`}
                  className="font-medium text-blue-700 hover:underline"
                >
                  Xem bài
                </Link>
              </div>
            </div>
          ) : (
            <p className="text-slate-400">
              Rê chuột hoặc chạm vào cột để xem tên đầy đủ và ngày trả bài.
            </p>
          )}
        </div>
      </div>

      <details className="rounded-xl border border-slate-200 bg-slate-50/40 p-3.5 text-sm">
        <summary className="cursor-pointer font-medium text-slate-700 hover:text-slate-900">
          Xem dạng bảng ({items.length} bài)
        </summary>
        <div className="mt-3 overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full text-left text-xs sm:text-sm">
            <thead className="bg-slate-50 text-xs text-slate-500">
              <tr>
                <th scope="col" className="px-3 py-2 font-medium">Bài làm</th>
                <th scope="col" className="whitespace-nowrap px-3 py-2 font-medium">Loại</th>
                <th scope="col" className="whitespace-nowrap px-3 py-2 font-medium">Ngày trả bài</th>
                <th scope="col" className="whitespace-nowrap px-3 py-2 text-right font-medium">Điểm</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {items.map((item) => (
                <tr key={item.submission_id}>
                  <td className="px-3 py-2 font-medium text-slate-900">
                    <Link
                      href={`/student/work/${item.submission_id}`}
                      className="text-blue-700 hover:underline"
                    >
                      {item.title}
                    </Link>
                  </td>
                  <td className="whitespace-nowrap px-3 py-2 text-slate-600">
                    {item.kind === "exam" ? "Đề kiểm tra" : "Đề luyện"}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2 text-slate-600">
                    {formatDateTime(item.published_at)}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2 text-right font-mono font-semibold tabular-nums text-slate-900">
                    {formatScore(item.score)}/10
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
