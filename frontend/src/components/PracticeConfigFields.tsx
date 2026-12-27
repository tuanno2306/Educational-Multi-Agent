"use client";

import { questionFormats } from "@/lib/generator";
import type { PracticeConfig } from "@/lib/types";

const inputClass =
  "w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100";

export function practiceConfigTotal(config: PracticeConfig): number {
  return Object.values(config).reduce((sum, count) => sum + (Number.isFinite(count) ? count : 0), 0);
}

export function isValidPracticeConfig(config: PracticeConfig): boolean {
  const values = Object.values(config);
  return values.every((n) => Number.isInteger(n) && n >= 0) && practiceConfigTotal(config) <= 100;
}

export function PracticeConfigFields({
  value,
  onChange,
  disabled = false,
  legend,
  labelSuffix,
}: {
  value: PracticeConfig;
  onChange: (next: PracticeConfig) => void;
  disabled?: boolean;
  legend?: string;
  labelSuffix?: string;
}) {
  const total = practiceConfigTotal(value);
  return (
    <fieldset disabled={disabled} className="rounded-xl border border-slate-200 p-4">
      {legend && <legend className="px-1 text-sm font-semibold">{legend}</legend>}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {questionFormats.map(({ key, title }) => (
          <label key={key} className="space-y-1 text-xs font-medium text-slate-600">
            {title}
            <input
              className={inputClass}
              aria-label={labelSuffix ? `${title} ${labelSuffix}` : title}
              type="number"
              min="0"
              max="100"
              step="1"
              value={value[key]}
              onChange={(event) => {
                const raw = event.target.value;
                onChange({ ...value, [key]: raw === "" ? 0 : Number(raw) });
              }}
            />
          </label>
        ))}
      </div>
      <p className="mt-3 text-xs text-slate-500">Tổng: {total} câu · tối đa 100 câu/đề.</p>
    </fieldset>
  );
}
