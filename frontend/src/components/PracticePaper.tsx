import { difficultyLabels, questionFormats } from "@/lib/generator";
import type { EvaluationCheck, EvaluationReport, EvaluatorRubric, GeneratorResult } from "@/lib/types";
import { MathMarkdown } from "./MathMarkdown";

const optionLabels = ["A", "B", "C", "D"] as const;
const rubricLabels: Record<EvaluatorRubric, string> = {
  math_correctness: "Đáp án và lời giải",
  question_clarity: "Độ rõ của đề",
  knowledge_scope: "Phạm vi kiến thức",
  learner_fit: "Phù hợp năng lực",
  plan_alignment: "Khớp mục tiêu",
};
const statusLabels: Record<EvaluationCheck["status"], string> = {
  pass: "Đạt",
  needs_revision: "Cần sửa",
  insufficient_evidence: "Chưa đủ căn cứ",
};

function CheckFeedback({ check, label }: { check: EvaluationCheck; label: string }) {
  const color = check.status === "pass" ? "text-emerald-700"
    : check.status === "needs_revision" ? "text-rose-700" : "text-amber-700";
  return <div>
    <p><strong>{label}</strong> · <span className={color}>{statusLabels[check.status]}</span></p>
    {check.observation && <MathMarkdown content={check.observation} />}
    {check.suggestion && <div className="mt-1 text-slate-700"><strong>Gợi ý sửa</strong><MathMarkdown content={check.suggestion} /></div>}
  </div>;
}

export function PracticePaper({ paper, evaluation }: { paper: GeneratorResult; evaluation?: EvaluationReport | null }) {
  const feedback = new Map(evaluation?.exercises.map((exercise) => [exercise.exercise_id, exercise.checks]));
  return <div className="space-y-4">
    {paper.warnings.map((warning, index) => <p key={index} role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{warning}</p>)}
    {evaluation && <section aria-label="Tổng quan đánh giá" className="space-y-2 rounded-lg bg-slate-50 p-3 text-sm">
      <p className="font-medium">{evaluation.summary}</p>
      <CheckFeedback check={evaluation.paper_structure} label="Cấu trúc toàn đề" />
    </section>}
    {paper.sections.map((section, sectionIndex) => {
      const start = paper.sections.slice(0, sectionIndex).reduce((sum, previous) => sum + previous.exercises.length, 0);
      return <section key={section.question_type} className="space-y-3 rounded-xl border border-slate-200 p-4">
        <header className="flex flex-wrap items-center justify-between gap-2">
          <h5 className="font-semibold">{questionFormats.find(({ key }) => key === section.question_type)?.title}</h5>
          <span className="text-xs text-slate-500">{section.exercises.length} câu</span>
        </header>
        {section.exercises.map((exercise, index) => {
          const checks = exercise.exercise_id ? feedback.get(exercise.exercise_id) : undefined;
          const hasIssue = checks && Object.values(checks).some((check) => check.status !== "pass");
          return <article key={exercise.exercise_id ?? index} className="space-y-2 rounded-lg bg-slate-50 p-3 text-sm">
            <h6 className="font-semibold">Câu {start + index + 1}</h6>
            <span className="text-xs text-slate-500">Từ {exercise.source_question_ids.join(", ")} · Độ khó mục tiêu: {difficultyLabels[exercise.difficulty]}</span>
            <MathMarkdown content={exercise.question} />
            {exercise.options && <ul className="grid gap-2 sm:grid-cols-2" aria-label="Các phương án">
              {optionLabels.map((label) => <li key={label} className="flex gap-2 rounded-md border border-slate-200 bg-white px-3 py-2">
                <strong>{label}.</strong><MathMarkdown content={exercise.options![label]} />
              </li>)}
            </ul>}
            {exercise.hints.length > 0 && <details>
              <summary className="cursor-pointer font-medium text-blue-700">Gợi ý</summary>
              <ol className="ml-5 mt-2 list-decimal space-y-1">
                {exercise.hints.map((hint, i) => <li key={i}><MathMarkdown content={hint} /></li>)}
              </ol>
            </details>}
            <details>
              <summary className="cursor-pointer font-medium text-blue-700">Đáp án và lời giải</summary>
              <div className="mt-2"><strong>Đáp án</strong><MathMarkdown content={exercise.answer} /></div>
              <div className="mt-2"><strong>Lời giải</strong><MathMarkdown content={exercise.solution} /></div>
            </details>
            {checks && <details open={hasIssue || undefined} className="border-t border-slate-200 pt-2">
              <summary className="cursor-pointer font-medium text-blue-700">Feedback Evaluator</summary>
              <div className="mt-2 space-y-2">
                {(Object.keys(rubricLabels) as EvaluatorRubric[]).map((rubric) => (
                  <CheckFeedback key={rubric} check={checks[rubric]} label={rubricLabels[rubric]} />
                ))}
              </div>
            </details>}
          </article>;
        })}
      </section>;
    })}
  </div>;
}
