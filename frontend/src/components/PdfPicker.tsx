"use client";

import { useEffect, useId, useState } from "react";
import { AlertTriangle, Check, FileText } from "lucide-react";
import { MAX_PAGES, countPdfPages, readPages, type PageRange } from "@/lib/pdf-pages";

export type { PageRange };

const CHIP_LIMIT = 24;
export const emptyRange = (): PageRange => ({ start: "", end: "" });
export const rangePayload = (range: PageRange) => ({ start: range.start ? Number(range.start) : null, end: range.end ? Number(range.end) : null });

interface PdfPickerProps {
  label: string;
  file: File | null;
  range: PageRange;
  disabled?: boolean;
  onFile: (file: File | null) => void;
  onRange: (range: PageRange) => void;
}

/** Chọn một tệp PDF và cho thấy chính xác những trang nào sẽ được đọc. Mặc định đọc cả tệp. */
export function PdfPicker({ label, file, range, disabled = false, onFile, onRange }: PdfPickerProps) {
  const id = useId();
  const [counted, setCounted] = useState<{ file: File; pages: number | null } | null>(null);
  const [choosing, setChoosing] = useState(false);

  useEffect(() => {
    if (!file) return;
    let active = true;
    void countPdfPages(file).then((pages) => { if (active) setCounted({ file, pages }); });
    return () => { active = false; };
  }, [file]);

  const pages = counted && counted.file === file ? counted.pages : null;
  const custom = Boolean(range.start || range.end);

  return (
    <div className="flex flex-wrap items-center gap-x-5 gap-y-3">
      <div className="min-w-0 flex-[1_1_13rem]">
        <p className="font-medium text-slate-900">{label}</p>
        <p className="mt-0.5 flex items-center gap-1.5 text-sm text-slate-500">
          <FileText aria-hidden className="h-4 w-4 shrink-0" />
          <span className="min-w-0 truncate">{file ? file.name : "Chưa có tệp"}</span>
        </p>
      </div>
      {file && <PageStatus pages={pages} range={range} onReadAll={() => { onRange(emptyRange()); setChoosing(false); }} />}
      <div className="flex gap-2">
        {file && (
          <button type="button" disabled={disabled} aria-expanded={choosing || custom} onClick={() => setChoosing((value) => !value)}
            className="min-h-11 rounded-lg px-2 text-sm font-semibold text-ink-600 underline underline-offset-4 hover:text-ink-700 disabled:opacity-50">
            Chọn trang
          </button>
        )}
        <label htmlFor={id}
          className={`inline-flex min-h-11 items-center rounded-lg border bg-white px-4 text-sm font-semibold focus-within:ring-2 focus-within:ring-ink-500 focus-within:ring-offset-2 ${
            disabled ? "opacity-50" : "cursor-pointer hover:bg-slate-50"} ${file ? "border-slate-200 text-slate-900" : "border-ink-300 text-ink-600"}`}>
          {file ? "Đổi tệp" : "Chọn tệp"}
          <input id={id} aria-label={label} className="sr-only" type="file" accept=".pdf,application/pdf" disabled={disabled}
            onChange={(event) => {
              const next = event.target.files?.[0];
              event.target.value = "";
              if (!next) return;
              onFile(next);
              onRange(emptyRange());
            }} />
        </label>
      </div>
      {file && (choosing || custom) && (
        <fieldset disabled={disabled} className="flex basis-full flex-wrap items-center gap-2 text-sm text-slate-600">
          <legend className="sr-only">Trang cần đọc của {label}</legend>
          <span>Từ trang</span>
          <input aria-label={`${label}, từ trang`} type="number" min="1" max={pages ?? undefined} placeholder="1" value={range.start}
            onChange={(event) => onRange({ ...range, start: event.target.value })} className="min-h-11 w-20 rounded-lg border border-slate-300 px-3" />
          <span>đến trang</span>
          <input aria-label={`${label}, đến trang`} type="number" min="1" max={pages ?? undefined} placeholder={pages ? String(pages) : "cuối"} value={range.end}
            onChange={(event) => onRange({ ...range, end: event.target.value })} className="min-h-11 w-20 rounded-lg border border-slate-300 px-3" />
          <span className="text-slate-500">Để trống “đến trang” là đọc tới hết tệp.</span>
        </fieldset>
      )}
    </div>
  );
}

function PageStatus({ pages, range, onReadAll }: { pages: number | null; range: PageRange; onReadAll: () => void }) {
  if (pages === null) {
    return <p className="text-sm text-slate-500">{range.start || range.end ? "Chỉ đọc các trang đã chọn" : "Đọc cả tệp"}</p>;
  }
  const { first, last, valid, reading, blocker } = readPages(pages, range);
  const complete = reading === pages;
  const problem = blocker || (complete ? "" : `Chỉ đọc ${reading} trong ${pages} trang`);
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2" role="status">
      {pages <= CHIP_LIMIT && (
        <span aria-hidden className="flex flex-wrap gap-1.5">
          {Array.from({ length: pages }, (_, index) => index + 1).map((page) => (
            <span key={page} className={`grid h-11 w-8 place-items-center text-sm font-semibold ${
              valid && page >= first && page <= last ? "border-2 border-ink-600 bg-white text-ink-600" : "border border-dashed border-slate-400 bg-slate-50 text-slate-500"
            }`}>{page}</span>
          ))}
        </span>
      )}
      {problem ? (
        <span className="flex items-start gap-1.5 text-sm font-semibold text-amber-800">
          <AlertTriangle aria-hidden className="mt-0.5 h-5 w-5 shrink-0" />
          <span>
            {problem}
            {!complete && pages <= MAX_PAGES && (
              <button type="button" onClick={onReadAll} className="block min-h-8 text-ink-600 underline underline-offset-4">Đọc cả tệp</button>
            )}
          </span>
        </span>
      ) : (
        <span className="flex items-center gap-1.5 text-sm font-medium text-emerald-800">
          <Check aria-hidden strokeWidth={3} className="h-5 w-5" />Đọc đủ {pages} trang
        </span>
      )}
    </div>
  );
}
