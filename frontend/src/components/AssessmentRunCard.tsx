"use client";

import { buildGeneratorGroups, questionNamer } from "@/lib/generator";
import { AssessmentDebug } from "@/components/AssessmentDebug";
import { AssessmentResult } from "@/components/AssessmentResult";
import { ExerciseGenerator } from "@/components/ExerciseGenerator";
import { MathMarkdown } from "@/components/MathMarkdown";
import type { AssessmentRunResult } from "@/lib/types";

const defaultPanel = "rounded-2xl border border-slate-200 bg-white p-5 shadow-sm";

interface AssessmentRunCardProps {
  result: AssessmentRunResult;
  fallbackGradeLevel?: number;
  className?: string;
  showStudentName?: boolean;
}

export function AssessmentRunCard({
  result: r,
  fallbackGradeLevel,
  className = defaultPanel,
  showStudentName = true,
}: AssessmentRunCardProps) {
  const gradeLevel =
    typeof r.learning_profile?.grade_level === "number"
      ? r.learning_profile.grade_level
      : fallbackGradeLevel;
  const nameOf = questionNamer(r.parsed_questions);
  const hasParsedQuestions = (r.parsed_questions?.length ?? 0) > 0;

  return (
    <article className={className}>
      {showStudentName && <h3 className="mb-3 font-semibold">{r.student_name}</h3>}
      {r.grading_mode === "answer_key" && (
        <p className="mb-3 text-xs font-medium text-blue-700">Chấm theo đáp án giáo viên</p>
      )}
      {r.error ? (
        <p className="text-sm text-rose-600">{r.error}</p>
      ) : r.assessment ? (
        <AssessmentResult data={r.assessment} nameOf={nameOf} />
      ) : (
        <MathMarkdown content={r.result || "Model không trả về nội dung."} />
      )}
      {!r.error &&
        r.assessment &&
        hasParsedQuestions &&
        r.parsed_questions &&
        gradeLevel &&
        r.generation_plan &&
        r.learning_profile &&
        r.practice_config && (
          <ExerciseGenerator
            key={`${r.run_id ?? ""}:${r.created_at ?? ""}`}
            nameOf={nameOf}
            input={{
              assessment_run_id: r.run_id,
              student_profile_id: r.profile_id,
              grade_level: gradeLevel,
              groups: buildGeneratorGroups(r.assessment, r.parsed_questions, r.generation_plan),
              learning_profile: r.learning_profile,
              practice_config: r.practice_config,
              generation_plan: r.generation_plan,
            }}
          />
        )}
      {r.saved_path && (
        <p className="mt-3 break-all text-xs text-slate-600">Folder: {r.saved_path}</p>
      )}
      {r.save_error && <p className="mt-3 text-sm text-amber-700">{r.save_error}</p>}
      {r.debug && <AssessmentDebug data={r.debug} />}
      {r.parsed_questions && (
        <details className="mt-5 rounded-lg border border-slate-200 p-3 text-sm">
          <summary className="cursor-pointer font-medium text-slate-700">
            Xem đề đã tách để tìm học liệu
          </summary>
          <p className="mt-2 text-xs text-amber-700">
            Model có thể đọc sai hoặc bỏ sót câu, hình và tham chiếu; hãy đối chiếu đề gốc.
          </p>
          <div className="mt-3 space-y-3">
            {r.parsed_questions.map((q) => (
              <div key={q.id} className="border-t border-slate-100 pt-2">
                <strong>{nameOf(q.id)}</strong>
                <p className="whitespace-pre-wrap">{q.text}</p>
                {q.diagram_description && (
                  <p className="mt-1 text-slate-600">Hình: {q.diagram_description}</p>
                )}
                {q.references.length > 0 && (
                  <p className="mt-1 text-slate-500">Tham chiếu: {q.references.join(", ")}</p>
                )}
              </div>
            ))}
          </div>
        </details>
      )}
    </article>
  );
}
