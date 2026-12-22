"use client";

import { useEffect, useRef, useState } from "react";
import { LoaderCircle, Sparkles } from "lucide-react";
import { api } from "@/lib/api";
import { difficultyLabels, questionFormats } from "@/lib/generator";
import { registerNavigationGuard } from "@/lib/navigation-guard";
import type { GeneratorInput, GeneratorResult } from "@/lib/types";
import { MathMarkdown } from "./MathMarkdown";

const optionLabels = ["A", "B", "C", "D"] as const;

export function ExerciseGenerator({ input }: { input: GeneratorInput }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<GeneratorResult | null>(null);
  const request = useRef<AbortController | null>(null);
  const incorrectCount = new Set(input.groups.flatMap((group) => group.source_question_ids)).size;
  const total = Object.values(input.practice_config).reduce((sum, count) => sum + count, 0);
  const plannedCount = Object.values(input.generation_plan).reduce((sum, slots) => sum + slots.length, 0);
  const generatedCount = result?.sections.reduce((sum, section) => sum + section.exercises.length, 0) ?? 0;

  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    if (!busy) return;
    const removeGuard = registerNavigationGuard(async () => {
      if (!window.confirm("Đang sinh đề luyện. Chuyển trang sẽ hủy lượt sinh và mất kết quả chưa hoàn tất. Tiếp tục?")) return false;
      request.current?.abort();
      return true;
    });
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    const pageHide = () => request.current?.abort();
    window.addEventListener("beforeunload", beforeUnload);
    window.addEventListener("pagehide", pageHide);
    return () => { removeGuard(); window.removeEventListener("beforeunload", beforeUnload); window.removeEventListener("pagehide", pageHide); };
  }, [busy]);

  async function generate() {
    if (request.current || !incorrectCount || !total || plannedCount !== total) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    try {
      const response = await api.generateExercises(input, controller.signal);
      if (!controller.signal.aborted) setResult(response);
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Không sinh được bài tập.");
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <section className="mt-5 space-y-4 border-t border-slate-200 pt-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h4 className="font-semibold text-slate-900">Đề luyện cá nhân theo câu sai</h4>
        <p className="mt-1 text-xs text-slate-500">{incorrectCount ? `${incorrectCount} câu sai · ${total} câu luyện cho toàn bộ đề.` : "Không có câu sai khớp với đề đã tách để sinh bài luyện."}</p>
        <p className="mt-1 text-xs text-slate-500">{questionFormats.filter(({ key }) => input.practice_config[key] > 0).map(({ key, title }) => `${input.practice_config[key]} ${title.toLowerCase()}`).join(" · ") || "Đã chọn chỉ đánh giá, không sinh bài luyện."}</p>
      </div>
      {incorrectCount > 0 && total > 0 && <button type="button" disabled={busy || plannedCount !== total} onClick={generate}
        className="inline-flex items-center gap-2 rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50">
        {busy ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
        {busy ? "Đang sinh đề…" : result ? "Sinh lại đề luyện" : "Sinh đề luyện"}
      </button>}
    </div>
    {plannedCount > 0 && <details className="rounded-lg border border-slate-200 p-3 text-sm">
      <summary className="cursor-pointer font-medium">Kế hoạch đề và độ khó mục tiêu · {plannedCount} câu</summary>
      {questionFormats.map(({ key, title }) => input.generation_plan[key].length > 0 && <div key={key} className="mt-3 space-y-2">
        <h5 className="font-semibold">{title}</h5>
        {input.generation_plan[key].map((slot, index) => <div key={index} className="rounded-lg bg-slate-50 p-3">
          <p>{index + 1}. {slot.learning_objective}</p>
          <p className="mt-1 text-xs text-slate-500">Từ {slot.target_question_ids.join(", ")} · {difficultyLabels[slot.difficulty]}</p>
          <p className="mt-1 text-xs text-slate-600">{slot.difficulty_reason}</p>
          {slot.support && <p className="mt-1 text-xs text-slate-600">Hỗ trợ: {slot.support}</p>}
        </div>)}
      </div>)}
    </details>}
    {busy && <p role="status" className="text-sm text-slate-600">Đang tìm đoạn tham khảo theo nhóm đề xuất và sinh từng dạng câu theo kế hoạch chung.</p>}
    {error && <p role="alert" className="rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{error}</p>}
    {result && <p className="text-sm text-slate-600">Đã sinh {generatedCount}/{total} câu{result.complete ? "." : "; các phần hoàn tất được giữ bên dưới."}</p>}
    {result?.warnings.map((warning, index) => <p key={index} role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{warning}</p>)}
    {result?.sections.map((section, sectionIndex) => {
      const start = result.sections.slice(0, sectionIndex).reduce((sum, previous) => sum + previous.exercises.length, 0);
      return <section key={section.question_type} className="space-y-3 rounded-xl border border-slate-200 p-4">
        <header className="flex items-center justify-between gap-3">
          <h5 className="font-semibold text-slate-900">{questionFormats.find(({ key }) => key === section.question_type)?.title}</h5>
          <span className="text-xs text-slate-500">{section.exercises.length} câu</span>
        </header>
        {section.exercises.map((exercise, index) => <article key={index} className="space-y-2 rounded-lg bg-slate-50 p-3 text-sm">
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <h6 className="font-semibold">Câu {start + index + 1}</h6>
            <span className="text-xs text-slate-500">Từ {exercise.source_question_ids.join(", ")} · Độ khó mục tiêu: {difficultyLabels[exercise.difficulty]}</span>
          </div>
          <MathMarkdown content={exercise.question} />
          {exercise.options && <ul className="grid gap-2 sm:grid-cols-2" aria-label="Các phương án">
            {optionLabels.map((label) => <li key={label} className="flex items-start gap-2 rounded-md border border-slate-200 bg-white px-3 py-2">
              <strong>{label}.</strong><MathMarkdown content={exercise.options![label]} />
            </li>)}
          </ul>}
          {exercise.hints.length > 0 && <details><summary className="cursor-pointer font-medium text-blue-700">Gợi ý</summary>
            <ol className="ml-5 mt-2 list-decimal space-y-1">{exercise.hints.map((hint, i) => <li key={i}><MathMarkdown content={hint} /></li>)}</ol>
          </details>}
          <details><summary className="cursor-pointer font-medium text-blue-700">Đáp án và lời giải</summary>
            <div className="mt-2"><strong>Đáp án</strong><MathMarkdown content={exercise.answer} /></div>
            <div className="mt-2"><strong>Lời giải</strong><MathMarkdown content={exercise.solution} /></div>
          </details>
        </article>)}
      </section>;
    })}
  </section>;
}
