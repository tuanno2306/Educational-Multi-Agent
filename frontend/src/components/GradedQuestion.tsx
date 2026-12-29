"use client";

import { memo } from "react";
import { questionFormats } from "@/lib/generator";
import { correctnessMeta, gradedByLabels, severityLabel } from "@/lib/grading";
import type { Correctness, OptionLabel, SubmissionQuestion } from "@/lib/types";
import { MathMarkdown } from "./MathMarkdown";

export interface QuestionEdit {
  correctness: Correctness;
  feedback: string;
}

const choices = ["correct", "partially_correct", "incorrect"] as const;
const optionLabels: OptionLabel[] = ["A", "B", "C", "D"];

function emptyAnswerLabel(isPaper: boolean, result: SubmissionQuestion["result"]): string {
  if (!isPaper) return "Bỏ trống";
  if (result?.correctness === "unknown") return "Không đọc được, hãy xem ảnh bài làm";
  if (result?.completion === "not_attempted") return "Bỏ trống";
  if (result?.completion === "unknown") return "Không đọc được, hãy xem ảnh bài làm";
  return "Bỏ trống";
}

/** Một câu trong bài làm. Bài học sinh gõ hiện dạng văn bản thuần, không render markdown hay HTML. */
export const GradedQuestion = memo(function GradedQuestion({ question, edit, editable, isPaper = false, onEdit }: {
  question: SubmissionQuestion;
  edit?: QuestionEdit;
  editable: boolean;
  isPaper?: boolean;
  onEdit: (exerciseId: string, next: QuestionEdit | null) => void;
}) {
  const { exercise_id: id, result } = question;
  const headingId = `question-${question.number}`;
  const title = question.label?.trim() || `Câu ${question.number}`;
  const current = result && (edit ?? { correctness: result.correctness, feedback: result.feedback });
  const undecided = current?.correctness === "unknown";
  // Đổi thành "Đúng" thì máy chủ sẽ xóa các lỗi đã ghi, nên ẩn luôn từ lúc chọn.
  const errors = edit?.correctness === "correct" && result?.correctness !== "correct" ? [] : result?.errors ?? [];

  function change(next: Partial<QuestionEdit>) {
    if (!result || !current) return;
    const merged = { ...current, ...next };
    const same = merged.correctness === result.correctness && merged.feedback.trim() === result.feedback;
    onEdit(id, same ? null : merged);
  }

  return (
    <article aria-labelledby={headingId} className={`space-y-4 rounded-xl border bg-white p-4 text-sm ${undecided ? "border-violet-300 ring-1 ring-violet-200" : "border-slate-200"}`}>
      <header className="flex flex-wrap items-center gap-2">
        <h2 id={headingId} className="min-w-0 break-words font-semibold text-slate-900">{title}</h2>
        <span className="text-xs text-slate-500">{questionFormats.find(({ key }) => key === question.question_type)?.title}</span>
        {current && result && (
          <span className="ml-auto flex flex-wrap items-center gap-2">
            {result.machine && result.machine.correctness !== current.correctness && (
              <span className="text-xs text-slate-500">Máy chấm: {correctnessMeta[result.machine.correctness].label}</span>
            )}
            <span className="text-xs text-slate-500">Chấm bởi: {edit ? gradedByLabels.teacher : gradedByLabels[result.graded_by]}</span>
            <span className={`rounded-full border px-2 py-0.5 text-xs font-medium ${correctnessMeta[current.correctness].badgeClass}`}>{correctnessMeta[current.correctness].label}</span>
          </span>
        )}
      </header>

      <MathMarkdown content={question.question} className="overflow-x-auto" />
      {question.options && (
        <ul aria-label="Các phương án" className="grid gap-2 sm:grid-cols-2">
          {optionLabels.filter((label) => question.options?.[label] !== undefined).map((label) => (
            <li key={label} className="flex flex-wrap items-baseline gap-x-2 rounded-md border border-slate-200 px-3 py-2">
              <strong>{label}.</strong><MathMarkdown content={question.options![label]!} className="min-w-0" />
              {question.student_answer === label && <span className="ml-auto text-xs font-medium text-ink-700">Học sinh chọn</span>}
            </li>
          ))}
        </ul>
      )}

      <div className="grid gap-3 sm:grid-cols-2">
        <div className="min-w-0 rounded-lg bg-slate-50 p-3">
          <h3 className="text-xs font-semibold text-slate-500">
            {isPaper ? "Máy đọc từ bài giấy" : "Bài làm của học sinh"}
          </h3>
          <p className="mt-1 whitespace-pre-wrap break-words text-slate-900">
            {question.student_answer.trim()
              ? question.student_answer
              : <span className="text-slate-500">{emptyAnswerLabel(isPaper, result)}</span>}
          </p>
        </div>
        <div className="min-w-0 rounded-lg bg-slate-50 p-3">
          <h3 className="text-xs font-semibold text-slate-500">Đáp án</h3>
          {question.answer.trim()
            ? <MathMarkdown content={question.answer} className="mt-1 overflow-x-auto" />
            : <p className="mt-1 text-slate-500">Chưa có đáp án, AI tự giải để đối chiếu</p>}
        </div>
      </div>
      {question.solution.trim() && (
        <details>
          <summary className="cursor-pointer font-medium text-ink-700">Lời giải</summary>
          <MathMarkdown content={question.solution} className="mt-2 overflow-x-auto" />
        </details>
      )}

      {errors.length > 0 && (
        <section aria-label="Lỗi AI chỉ ra" className="space-y-3">
          {errors.map((error, index) => (
            <div key={index} className="space-y-1 border-l-2 border-amber-300 pl-3">
              <p className="font-medium text-slate-900">{error.error_type}<span className="ml-2 text-xs font-normal text-slate-500">{severityLabel(error.severity)}</span></p>
              <MathMarkdown content={error.description} />
              <p className="whitespace-pre-wrap break-words text-slate-600">Trong bài: “{error.evidence}”</p>
              {error.possible_cause && <p className="text-slate-500">Có thể do: {error.possible_cause}</p>}
            </div>
          ))}
        </section>
      )}

      {current && editable && (
        <div className="space-y-3 border-t border-slate-100 pt-4">
          <fieldset>
            <legend className="sr-only">Kết quả {title}</legend>
            <div className="flex flex-wrap gap-2">
              {choices.map((choice) => (
                <label key={choice} className={`cursor-pointer rounded-lg border px-3 py-1.5 font-medium has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ink-500 ${
                  current.correctness === choice ? correctnessMeta[choice].badgeClass : "border-slate-200 text-slate-600 hover:bg-slate-50"
                }`}>
                  <input type="radio" name={`mark-${id}`} className="sr-only" checked={current.correctness === choice} onChange={() => change({ correctness: choice })} />
                  {correctnessMeta[choice].label}
                </label>
              ))}
            </div>
          </fieldset>
          <label className="block">
            <span className="text-xs font-semibold text-slate-500">Nhận xét cho học sinh</span>
            <textarea rows={2} maxLength={2000} value={current.feedback} onChange={(event) => change({ feedback: event.target.value })}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 focus:border-ink-500 focus:outline-none focus:ring-2 focus:ring-ink-100" />
          </label>
        </div>
      )}
      {current && !editable && current.feedback && (
        <div className="border-t border-slate-100 pt-3"><h3 className="text-xs font-semibold text-slate-500">Nhận xét cho học sinh</h3><MathMarkdown content={current.feedback} /></div>
      )}
    </article>
  );
});
