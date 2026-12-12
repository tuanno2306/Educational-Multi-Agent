"use client";

import { useState } from "react";
import { GDPT_DIMENSIONS } from "@/lib/api";
import type { AbilityItem } from "@/lib/types";

interface AbilityRadarChartProps {
  abilities: AbilityItem[];
  size?: number;
}

export function AbilityRadarChart({ abilities, size = 270 }: AbilityRadarChartProps) {
  const [hoveredCode, setHoveredCode] = useState<string | null>(null);

  const cx = size / 2;
  const cy = size / 2;
  const maxR = size * 0.34;
  const levels = [2, 4, 6, 8, 10];

  const ordered = GDPT_DIMENSIONS.map((dim) => {
    const found = abilities.find((a) => a.dimension_code === dim.code);
    return {
      ...dim,
      score: found ? Number(found.score) : 5,
      rounded: found ? found.rounded_level : 5,
      label: found?.level_label || "",
      behavior: found?.simulator_behavior || "",
    };
  });

  const angleFor = (idx: number) => (-Math.PI / 2) + (idx * 2 * Math.PI) / ordered.length;

  const pointAt = (idx: number, val: number) => {
    const r = (Math.max(0, Math.min(10, val)) / 10) * maxR;
    const a = angleFor(idx);
    return { x: cx + r * Math.cos(a), y: cy + r * Math.sin(a) };
  };

  const dataPoints = ordered.map((d, i) => pointAt(i, d.score));
  const polygonPoints = dataPoints.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");

  const hovered = ordered.find((d) => d.code === hoveredCode) || null;

  return (
    <div className="flex flex-col items-center">
      <svg
        width={size}
        height={size}
        viewBox={`0 0 ${size} ${size}`}
        className="overflow-visible select-none"
      >
        {/* Concentric grid pentagons */}
        {levels.map((lv) => {
          const pts = ordered
            .map((_, i) => {
              const p = pointAt(i, lv);
              return `${p.x.toFixed(1)},${p.y.toFixed(1)}`;
            })
            .join(" ");
          return (
            <polygon
              key={lv}
              points={pts}
              fill={lv === 10 ? "#F8FAFC" : "none"}
              stroke="#E2E8F0"
              strokeWidth={lv === 10 ? 1.25 : 1}
              strokeDasharray={lv === 10 ? undefined : "3 3"}
            />
          );
        })}

        {/* Axis spokes */}
        {ordered.map((d, i) => {
          const end = pointAt(i, 10);
          return (
            <line
              key={d.code}
              x1={cx}
              y1={cy}
              x2={end.x}
              y2={end.y}
              stroke="#E2E8F0"
              strokeWidth={1}
            />
          );
        })}

        {/* Scale labels along top axis */}
        {[4, 8, 10].map((lv) => {
          const p = pointAt(0, lv);
          return (
            <text
              key={lv}
              x={p.x + 4}
              y={p.y + 3}
              fontSize="10"
              fill="#94A3B8"
              className="font-mono"
            >
              {lv}
            </text>
          );
        })}

        {/* Data polygon */}
        <polygon
          points={polygonPoints}
          fill="rgba(37, 99, 235, 0.14)"
          stroke="#2563EB"
          strokeWidth={2}
          strokeLinejoin="round"
        />

        {/* Vertex dots + interactive labels */}
        {ordered.map((d, i) => {
          const pt = dataPoints[i];
          const labelPt = pointAt(i, 12.6);
          const isHovered = hoveredCode === d.code;
          const anchor =
            Math.abs(labelPt.x - cx) < 12
              ? "middle"
              : labelPt.x > cx
              ? "start"
              : "end";

          return (
            <g
              key={d.code}
              className="cursor-pointer"
              onMouseEnter={() => setHoveredCode(d.code)}
              onMouseLeave={() => setHoveredCode(null)}
            >
              <circle
                cx={pt.x}
                cy={pt.y}
                r={isHovered ? 6 : 4}
                fill="#FFFFFF"
                stroke="#2563EB"
                strokeWidth={2.2}
              />
              <text
                x={labelPt.x}
                y={labelPt.y}
                textAnchor={anchor}
                fontSize="11"
                fontWeight={isHovered ? 600 : 500}
                fill={isHovered ? "#1D4ED8" : "#334155"}
              >
                {d.short}
              </text>
              <text
                x={labelPt.x}
                y={labelPt.y + 13}
                textAnchor={anchor}
                fontSize="10"
                fill="#64748B"
                className="font-mono"
              >
                {d.score.toFixed(1)}/10
              </text>
            </g>
          );
        })}
      </svg>

      {hovered ? (
        <div className="mt-2 w-full rounded-lg border border-blue-200 bg-blue-50/50 px-3 py-2 text-xs">
          <div className="flex items-center justify-between font-semibold text-slate-900">
            <span>{hovered.name}</span>
            <span className="font-mono text-blue-700">
              {hovered.score.toFixed(1)}/10 (Mức {hovered.rounded})
            </span>
          </div>
          {hovered.label && <div className="text-slate-700 mt-0.5">{hovered.label}</div>}
          {hovered.behavior && (
            <div className="text-slate-500 mt-1">
              <span className="font-medium text-slate-600">Hành vi Simulator:</span> {hovered.behavior}
            </div>
          )}
        </div>
      ) : (
        <p className="mt-1 text-xs text-slate-400">Di chuột vào từng trục năng lực để xem mô tả nhập vai</p>
      )}
    </div>
  );
}
