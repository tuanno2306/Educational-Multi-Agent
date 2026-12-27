"use client";

import { memo, useLayoutEffect, useRef } from "react";
import { MathMarkdown } from "@/components/MathMarkdown";
import type { OptionLabel, StudentQuestion } from "@/lib/types";
import { MathToolbar } from "./MathToolbar";

const MAX_ANSWER_LENGTH = 5000;
const optionLabels: OptionLabel[] = ["A", "B", "C", "D"];
const typeHints: Record<StudentQuestion["question_type"], string> = {
  multiple_choice: "Chọn một đáp án",
  fill_blank: "Điền vào chỗ trống",
  short_answer: "Trả lời ngắn gọn",
  written: "Trình bày bài làm",
};

export const questionAnchor = (number: number) => `cau-${number}`;

interface QuestionCardProps {
  question: StudentQuestion;
  value: string;
  readOnly?: boolean;
  disabled?: boolean;
  onChange?: (exerciseId: string, value: string) => void;
}

export const QuestionCard = memo(function QuestionCard({ question, value, readOnly = false, disabled = false, onChange }: QuestionCardProps) {
  const headingId = `${questionAnchor(question.number)}-de`;
  const change = (next: string) => onChange?.(question.exercise_id, next);
  return (
    <section
      id={questionAnchor(question.number)}
      aria-labelledby={headingId}
      tabIndex={-1}
      className="scroll-mt-52 space-y-4 rounded-2xl border border-slate-200 bg-white p-4 outline-none focus-visible:ring-2 focus-visible:ring-blue-500 sm:p-5 lg:scroll-mt-40"
    >
      <div id={headingId} className="space-y-2">
        <h2 className="flex flex-wrap items-baseline gap-x-3 text-lg font-semibold text-slate-900">
          Câu {question.number}
          <span className="text-base font-normal text-slate-500">{typeHints[question.question_type]}</span>
        </h2>
        <MathMarkdown content={question.question} className="overflow-x-auto !text-base sm:!text-lg" />
      </div>

      {question.question_type === "multiple_choice"
        ? <Options question={question} value={value} headingId={headingId} locked={readOnly || disabled} readOnly={readOnly} onChange={change} />
        : readOnly
          ? <p className="whitespace-pre-wrap break-words rounded-xl bg-slate-50 px-4 py-3 text-base text-slate-900">
              {value.trim() ? value : <span className="text-slate-500">Em để trống câu này.</span>}
            </p>
          : <TextAnswer question={question} value={value} headingId={headingId} disabled={disabled} onChange={change} />}

      {question.hints.length > 0 && (
        <details>
          <summary className="flex min-h-11 cursor-pointer items-center font-medium text-blue-700">Xem gợi ý</summary>
          <ol className="ml-5 list-decimal space-y-1">
            {question.hints.map((hint, index) => <li key={index}><MathMarkdown content={hint} className="!text-base" /></li>)}
          </ol>
        </details>
      )}
    </section>
  );
});

function Options({ question, value, headingId, locked, readOnly, onChange }: {
  question: StudentQuestion; value: string; headingId: string; locked: boolean; readOnly: boolean; onChange: (value: string) => void;
}) {
  return (
    <fieldset disabled={locked} aria-labelledby={headingId} className="space-y-2">
      <legend className="sr-only">Đáp án câu {question.number}</legend>
      {optionLabels.filter((label) => question.options?.[label] !== undefined).map((label) => (
        <label
          key={label}
          className={`flex min-h-12 items-center gap-3 rounded-xl border px-4 py-2.5 ${locked ? "" : "cursor-pointer hover:bg-blue-50/50"} ${
            value === label ? "border-blue-500 bg-blue-50 ring-1 ring-blue-500" : "border-slate-200"
          }`}
        >
          <input
            type="radio"
            name={question.exercise_id}
            value={label}
            checked={value === label}
            onChange={() => onChange(label)}
            className="h-5 w-5 shrink-0 accent-blue-600"
          />
          <span className="font-semibold">{label}.</span>
          <MathMarkdown content={question.options![label]!} className="min-w-0 overflow-x-auto !text-base" />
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
    className: "w-full rounded-xl border border-slate-300 px-4 py-3 text-lg text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500 disabled:opacity-60",
  };
  return (
    <div className="space-y-2">
      {multiline
        ? <textarea {...shared} rows={5} placeholder="Em viết bài làm ở đây" className={`${shared.className} resize-none overflow-hidden`} />
        : <input {...shared} type="text" placeholder="Câu trả lời của em" />}
      {!disabled && <MathToolbar questionNumber={question.number} onInsert={insert} />}
    </div>
  );
}
