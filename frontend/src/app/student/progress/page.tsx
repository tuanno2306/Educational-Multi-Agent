"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { AbilityTrend } from "@/components/AbilityTrend";
import { ScoreTrend } from "@/components/ScoreTrend";
import { api } from "@/lib/api";
import type { StudentProgressResponse } from "@/lib/types";

export default function StudentProgressPage() {
  const [data, setData] = useState<StudentProgressResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);

  const load = useCallback(() => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError("");
    api
      .getStudentProgress(controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setData(result);
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) {
          setError(e instanceof Error ? e.message : "Chưa tải được quá trình học tập của em.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
  }, []);

  useEffect(() => {
    load();
    return () => request.current?.abort();
  }, [load]);

  return (
    <div className="mx-auto max-w-5xl space-y-8 px-4 py-6 text-base sm:px-6">
      <header className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Tiến bộ của em</h1>
        <p className="text-slate-600">
          Xem lại điểm các bài em đã làm và sự thay đổi từng năng lực theo thời gian. Mỗi bài làm đều giúp em hiểu bài chắc hơn.
        </p>
      </header>

      {error && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
        >
          <span>{error}</span>
          <button
            type="button"
            onClick={load}
            className="min-h-11 rounded-lg border border-rose-300 bg-white px-4 font-medium"
          >
            Thử lại
          </button>
        </div>
      )}

      {loading && !data && !error && (
        <p role="status" className="flex items-center gap-2 py-8 text-slate-600">
          <LoaderCircle className="h-5 w-5 animate-spin text-blue-600" />
          Đang tải quá trình học tập của em…
        </p>
      )}

      {data && (
        <>
          <section aria-labelledby="student-scores-heading" className="space-y-3">
            <h2 id="student-scores-heading" className="text-lg font-semibold text-slate-900">
              Điểm các bài đã làm
            </h2>
            <ScoreTrend
              items={data.results}
              emptyMessage="Chưa có bài nào được trả điểm. Khi thầy cô công bố kết quả, điểm của em sẽ hiện ở đây."
            />
          </section>

          <section aria-labelledby="student-ability-heading" className="space-y-3">
            <h2 id="student-ability-heading" className="text-lg font-semibold text-slate-900">
              Các năng lực toán học của em
            </h2>
            <AbilityTrend
              dimensions={data.dimensions}
              items={data.ability}
              emptyMessage="Chưa có đủ dữ liệu để vẽ biểu đồ năng lực. Cứ tiếp tục làm bài đều đặn nhé!"
            />
          </section>
        </>
      )}
    </div>
  );
}
