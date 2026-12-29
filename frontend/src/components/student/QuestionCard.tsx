"use client";

import { memo, useLayoutEffect, useRef } from "react";
import { CheckCircle2, CircleDashed, Clock, RotateCcw } from "lucide-react";
import { MathMarkdown } from "@/components/MathMarkdown";
import type { Correctness, OptionLabel, QuestionType, StudentQuestion, StudentQuestionResult } from "@/lib/types";
import { MathToolbar } from "./MathToolbar";

const MAX_ANSWER_LENGTH = 5000;
const optionLabels: OptionLabel[] = ["A", "B", "C", "D"];
const typeHints: Record<QuestionType, string> = {
  multiple_choice: "Chọn một đáp án",
  fill_blank: "Điền vào chỗ trống",
  short_answer: "Trả lời ngắn gọn",
  written: "Trình bày bài làm",
};

const resultMeta: Record<Correctness, { label: string; icon: typeof CheckCircle2; className: string }> = {
  correct: { label: "Đúng rồi", icon: CheckCircle2, className: "bg-emerald-50 text-emerald-800" },
  partially_correct: { label: "Gần đúng", icon: CircleDashed, className: "bg-amber-50 text-amber-900" },
  incorrect: { label: "Cần xem lại", icon: RotateCcw, className: "border-2 border-slate-900 bg-white text-slate-900" },
  unknown: { label: "Em hỏi thêm thầy cô", icon: CircleDashed, className: "bg-slate-100 text-slate-700" },
};

export const questionAnchor = (number: number) => `cau-${number}`;

interface QuestionCardProps {
  question: StudentQuestion;
  value: string;
  readOnly?: boolean;
  hideAnswer?: boolean;
  disabled?: boolean;
  /** Đang làm từng câu một: bỏ khung, chữ đề to hơn. */
  focused?: boolean;
  /** Kết quả đã công bố, hoặc đúng/sai tạm tính của câu trắc nghiệm. */
  result?: StudentQuestionResult;
  /** Bài đã nộp nhưng câu này còn chờ thầy cô chấm. */
  pending?: boolean;
  onChange?: (exerciseId: string, value: string) => void;
}

export const QuestionCard = memo(function QuestionCard({ question, value, readOnly = false, hideAnswer = false, disabled = false, focused = false, result, pending = false, onChange }: QuestionCardProps) {
  const headingId = `${questionAnchor(question.number)}-de`;
  const heading = question.label?.trim() || `Câu ${question.number}`;
  const typeHint = question.question_type ? typeHints[question.question_type] : null;
  const hasOptions = Boolean(question.options && optionLabels.some((label) => question.options?.[label] !== undefined));
  const change = (next: string) => onChange?.(question.exercise_id, next);
  return (
    <section
      id={questionAnchor(question.number)}
      aria-labelledby={headingId}
      tabIndex={-1}
      className={focused ? "space-y-5 outline-none" : "scroll-mt-20 space-y-4 rounded-xl border border-slate-200 bg-white p-4 outline-none focus-visible:ring-2 focus-visible:ring-ink-500 target:ring-2 target:ring-ink-500 sm:p-5 lg:scroll-mt-6"}
    >
      <div id={headingId} className="space-y-2">
        <h2 className={focused ? "text-slate-500" : "flex flex-wrap items-baseline gap-x-3 text-lg font-semibold text-slate-900"}>
          <span className="min-w-0 break-words">{heading}</span>
          {typeHint && (focused ? `, ${typeHint.toLowerCase()}` : <span className="text-base font-normal text-slate-500">{typeHint}</span>)}
        </h2>
        {question.question.trim() && (
          <MathMarkdown content={question.question} className={focused ? "overflow-x-auto !text-xl font-semibold !leading-snug !text-slate-900 sm:!text-2xl" : "overflow-x-auto !text-base sm:!text-lg"} />
        )}
      </div>

      {hideAnswer
        ? (hasOptions
          ? <Options question={question} heading={heading} value="" headingId={headingId} locked readOnly hideAnswer onChange={change} />
          : null)
        : question.question_type === "multiple_choice"
          ? <Options question={question} heading={heading} value={value} headingId={headingId} locked={readOnly || disabled} readOnly={readOnly} hideAnswer={false} onChange={change} />
          : readOnly
            ? <p className="whitespace-pre-wrap break-words rounded-xl bg-slate-50 px-4 py-3 text-base text-slate-900">
                {value.trim() ? value : <span className="text-slate-500">Em để trống câu này.</span>}
              </p>
            : <TextAnswer question={question} value={value} headingId={headingId} disabled={disabled} onChange={change} />}

      {result && <QuestionResult question={question} result={result} />}
      {pending && !result && (
        <p className="inline-flex items-center gap-2 rounded-full bg-slate-100 px-3 py-1.5 font-semibold text-slate-700">
          <Clock aria-hidden className="h-5 w-5 shrink-0" />Chờ thầy cô chấm
        </p>
      )}

      {question.hints.length > 0 && !result && (
        <details>
          <summary className="flex min-h-11 cursor-pointer items-center font-medium text-ink-700">Xem gợi ý</summary>
          <ol className="ml-5 list-decimal space-y-1">
            {question.hints.map((hint, index) => <li key={index}><MathMarkdown content={hint} className="!text-base" /></li>)}
          </ol>
        </details>
      )}
    </section>
  );
});

function QuestionResult({ question, result }: { question: StudentQuestion; result: StudentQuestionResult }) {
  const { label, icon: Icon, className } = resultMeta[result.correctness] ?? resultMeta.unknown;
  const answerText = result.correct_answer?.trim() ?? "";
  const solutionText = result.solution?.trim() ?? "";
  const option = answerText ? question.options?.[answerText as OptionLabel] : undefined;
  return (
    <div className="space-y-3 border-t border-slate-200 pt-4">
      <p className={`inline-flex items-center gap-2 rounded-full px-3 py-1.5 font-semibold ${className}`}>
        <Icon aria-hidden className="h-5 w-5 shrink-0" />{label}
      </p>
      {result.feedback?.trim() && <MathMarkdown content={result.feedback} className="!text-base" />}
      {answerText && (
        <div className="flex flex-wrap items-baseline gap-x-2">
          <strong className="font-semibold text-slate-900">Đáp án:</strong>
          <MathMarkdown content={option ? `${answerText}. ${option}` : answerText} className="min-w-0 overflow-x-auto !text-base" />
        </div>
      )}
      {solutionText && (
        <details open={result.correctness !== "correct"}>
          <summary className="flex min-h-11 cursor-pointer items-center font-medium text-ink-700">Xem lời giải</summary>
          <MathMarkdown content={solutionText} className="o-ly overflow-x-auto border border-slate-200 p-4 !text-base" />
        </details>
      )}
    </div>
  );
}

function Options({ question, heading, value, headingId, locked, readOnly, hideAnswer, onChange }: {
  question: StudentQuestion; heading: string; value: string; headingId: string; locked: boolean; readOnly: boolean; hideAnswer: boolean; onChange: (value: string) => void;
}) {
  if (hideAnswer) {
    return (
      <ul aria-label={`Các phương án ${heading}`} className="space-y-2">
        {optionLabels.filter((label) => question.options?.[label] !== undefined).map((label) => (
          <li
            key={label}
            className="flex min-h-12 items-center gap-3 rounded-xl border border-slate-200 px-4 py-2.5"
          >
            <span className="font-semibold">{label}.</span>
            <MathMarkdown content={question.options![label]!} className="min-w-0 overflow-x-auto !text-base" />
          </li>
        ))}
      </ul>
    );
  }
  return (
    <fieldset disabled={locked} aria-labelledby={headingId} className="space-y-2">
      <legend className="sr-only">Đáp án {heading}</legend>
      {optionLabels.filter((label) => question.options?.[label] !== undefined).map((label) => (
        <label
          key={label}
          className={`flex min-h-[3.75rem] items-center gap-3.5 rounded-xl border px-3.5 py-2.5 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ink-500 has-[:focus-visible]:ring-offset-2 ${locked ? "" : "cursor-pointer hover:border-ink-400"} ${
            value === label ? "border-ink-600 bg-ink-50 font-semibold ring-1 ring-ink-600" : "border-slate-200 bg-white"
          }`}
        >
          <input
            type="radio"
            name={question.exercise_id}
            value={label}
            checked={value === label}
            onChange={() => onChange(label)}
            className="sr-only"
          />
          <span aria-hidden className={`grid h-9 w-9 shrink-0 place-items-center rounded-full font-bold ${value === label ? "bg-ink-600 text-white" : "bg-slate-50 text-slate-500"}`}>{label}</span>
          <span className="sr-only">{label}.</span>
          <MathMarkdown content={question.options![label]!} className="min-w-0 overflow-x-auto !text-lg" />
        </label>
      ))}
      {value && !locked && (
        <button type="button" onClick={() => onChange("")} className="min-h-11 text-base font-medium text-slate-600 underline">Bỏ chọn</button>
      )}
      {readOnly && !value && <p className="text-base text-slate-500">Em để trống câu này.</p>}
    </fieldset>
  );
}

function TextAnswer({ question, value, headingId, disabled, onChange }: {
  question: StudentQuestion; value: string; headingId: string; disabled: boolean; onChange: (value: string) => void;
}) {
  const ref = useRef<HTMLInputElement & HTMLTextAreaElement>(null);
  const focusedOnce = useRef(false);
  const caret = useRef<number | null>(null);
  const multiline = question.question_type === "written";

  useLayoutEffect(() => {
    const field = ref.current;
    if (!field) return;
    if (multiline) {
      field.style.height = "auto";
      field.style.height = `${field.scrollHeight + 2}px`;
    }
    if (caret.current !== null) {
      field.focus({ preventScroll: true });
      field.setSelectionRange(caret.current, caret.current);
      caret.current = null;
    }
  }, [value, multiline]);

  function insert(text: string) {
    const field = ref.current;
    if (!field || disabled) return;
    const start = focusedOnce.current ? field.selectionStart ?? value.length : value.length;
    const end = focusedOnce.current ? field.selectionEnd ?? start : value.length;
    const next = value.slice(0, start) + text + value.slice(end);
    if (next.length > MAX_ANSWER_LENGTH) return;
    caret.current = start + text.length;
    onChange(next);
  }

  const shared = {
    ref,
    value,
    disabled,
    maxLength: MAX_ANSWER_LENGTH,
    "aria-labelledby": headingId,
    autoComplete: "off",
    spellCheck: false,
    onFocus: () => { focusedOnce.current = true; },
    onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => onChange(event.target.value),
    className: "w-full rounded-xl border border-slate-300 px-4 py-3 text-lg text-slate-900 focus:border-ink-500 focus:outline-none focus:ring-1 focus:ring-ink-500 disabled:opacity-60",
  };
  return (
    <div className="space-y-2">
      {multiline
        ? <textarea {...shared} rows={6} placeholder="Em viết bài làm ở đây" className={`${shared.className} o-ly !rounded-none resize-none overflow-hidden !py-[calc(1.75rem-1px)] !leading-7`} />
        : <input {...shared} type="text" placeholder="Câu trả lời của em" />}
      {!disabled && <MathToolbar questionNumber={question.number} onInsert={insert} />}
    </div>
  );
}
