"use client";

import { useEffect, useRef, useState } from "react";
import { LoaderCircle, Sparkles } from "lucide-react";
import { api } from "@/lib/api";
import type { AssessmentData, GeneratorResult, ParsedExamQuestion } from "@/lib/types";
import { MathMarkdown } from "./MathMarkdown";

const exerciseSections = [
  { key: "multiple_choice", title: "Trắc nghiệm" },
  { key: "written", title: "Tự luận" },
] as const;

const optionLabels = ["A", "B", "C", "D"] as const;

export function ExerciseGenerator({ assessment, questions, gradeLevel }: {
  assessment: AssessmentData;
  questions: ParsedExamQuestion[];
  gradeLevel: number;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<GeneratorResult | null>(null);
  const request = useRef<AbortController | null>(null);
  const incorrectCount = assessment.questions.filter((item) => item.performance.correctness === "incorrect").length;

  useEffect(() => () => request.current?.abort(), []);

  async function generate() {
    if (request.current || !incorrectCount) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    try {
      const response = await api.generateExercises({
        grade_level: gradeLevel,
        parsed_questions: questions,
        questions: assessment.questions.map(({ question_id, performance }) => ({ question_id, performance })),
        recommendations: assessment.recommendations,
      }, controller.signal);
      if (!controller.signal.aborted) setResult(response);
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Không sinh được bài tập.");
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <section className="mt-5 space-y-4 border-t border-slate-200 pt-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h4 className="font-semibold text-slate-900">Bài luyện theo câu sai</h4>
          <p className="mt-1 text-xs text-slate-500">{incorrectCount ? `${incorrectCount} câu được Assessment đánh dấu sai.` : "Không có câu nào được Assessment đánh dấu sai."}</p>
        </div>
        {incorrectCount > 0 && (
          <button type="button" disabled={busy} onClick={generate}
            className="inline-flex items-center gap-2 rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50">
            {busy ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
            {busy ? "Đang sinh bài…" : result ? "Sinh lại bài luyện" : "Sinh bài luyện"}
          </button>
        )}
      </div>
      {busy && <p role="status" className="text-sm text-slate-600">Đang tìm đoạn tham khảo và sinh bài luyện.</p>}
      {error && <p role="alert" className="rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{error}</p>}
      {result?.warnings.map((warning) => <p key={warning} role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{warning}</p>)}
      {result && exerciseSections.map(({ key, title }) => {
        const items = result.groups.flatMap((group) => group[key].map((exercise, index) => ({
          exercise, group, id: `${group.group_id}-${index}`,
        })));
        if (!items.length) return null;

        return (
          <section key={key} className="space-y-3 rounded-xl border border-slate-200 p-4">
            <header className="flex items-center justify-between gap-3">
              <h5 className="font-semibold text-slate-900">{title}</h5>
              <span className="text-xs text-slate-500">{items.length} câu</span>
            </header>
            {items.map(({ exercise, group, id }, index) => (
              <article key={id} className="space-y-2 rounded-lg bg-slate-50 p-3 text-sm">
                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                  <h6 className="font-semibold">Câu {index + 1}</h6>
                  <span className="text-xs text-slate-500">Từ {group.source_question_ids.join(", ")}</span>
                </div>
                <MathMarkdown content={exercise.question} />
                {"options" in exercise && (
                  <ul className="grid gap-2 sm:grid-cols-2" aria-label="Các phương án">
                    {optionLabels.map((label) => (
                      <li key={label} className="flex items-start gap-2 rounded-md border border-slate-200 bg-white px-3 py-2">
                        <strong>{label}.</strong><MathMarkdown content={exercise.options[label]} />
                      </li>
                    ))}
                  </ul>
                )}
                {exercise.hints.length > 0 && <details>
                  <summary className="cursor-pointer font-medium text-blue-700">Gợi ý</summary>
                  <ol className="ml-5 mt-2 list-decimal space-y-1">{exercise.hints.map((hint, hintIndex) => <li key={hintIndex}><MathMarkdown content={hint} /></li>)}</ol>
                </details>}
                <details>
                  <summary className="cursor-pointer font-medium text-blue-700">Đáp án và lời giải</summary>
                  <div className="mt-2"><strong>Đáp án</strong><MathMarkdown content={exercise.answer} /></div>
                  <div className="mt-2"><strong>Lời giải</strong><MathMarkdown content={exercise.solution} /></div>
                </details>
              </article>
            ))}
          </section>
        );
      })}
    </section>
  );
}
