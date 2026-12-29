import type { AssessmentData, GenerationPlan, GeneratorInput, ParsedExamQuestion, PracticeConfig, QuestionType } from "./types";

export const questionFormats: { key: QuestionType; title: string }[] = [
  { key: "multiple_choice", title: "Trắc nghiệm" },
  { key: "fill_blank", title: "Điền khuyết" },
  { key: "short_answer", title: "Trả lời ngắn" },
  { key: "written", title: "Tự luận" },
];
export const defaultPracticeConfig = (): PracticeConfig => ({ multiple_choice: 5, fill_blank: 0, short_answer: 0, written: 3 });
export const difficultyLabels = { foundation: "Nền tảng", standard: "Cơ bản", application: "Vận dụng", advanced: "Nâng cao" };

/** Tên câu để hiện cho giáo viên; kết quả cũ không có nhãn thì dùng mã câu. */
export function questionNamer(questions: ParsedExamQuestion[] | null | undefined): (id: string) => string {
  const labels = new Map(questions?.map(({ id, label }) => [id, label]));
  return (id) => labels.get(id) || id;
}

const MAX_QUERY_LENGTH = 4000;
const separator = " - ";

function buildQuery(questions: ParsedExamQuestion[], recommendation?: AssessmentData["recommendations"][number]) {
  const sections = questions.map((question) => {
    const diagram = question.diagram_description.trim();
    return {
      label: `đề bài câu sai ${question.id}: `,
      text: diagram ? `${question.text}\nMô tả hình: ${diagram}` : question.text,
    };
  });
  if (recommendation) {
    sections.push(
      { label: "loại lỗi cần chú ý: ", text: recommendation.reason.trim() },
      { label: "recommendation: ", text: recommendation.recommendation.trim() },
    );
  }

  const query = sections.map(({ label, text }) => label + text).join(separator);
  if (query.length <= MAX_QUERY_LENGTH) return query;

  // Leave room for each question and the recommendation in a long group.
  let remaining = MAX_QUERY_LENGTH - sections.reduce((sum, { label }) => sum + label.length, 0)
    - separator.length * (sections.length - 1);
  return sections.map(({ label, text }, index) => {
    const budget = Math.max(0, Math.floor(remaining / (sections.length - index)));
    const characters = Array.from(text);
    const excerpt = characters.length <= budget ? text
      : budget > 0 ? characters.slice(0, budget - 1).join("").trimEnd() + "…" : "";
    remaining -= Array.from(excerpt).length;
    return label + excerpt;
  }).join(separator);
}

export function buildGeneratorGroups(
  assessment: AssessmentData,
  questions: ParsedExamQuestion[],
  plan?: GenerationPlan | null,
): GeneratorInput["groups"] {
  const assessmentsById = new Map<string, AssessmentData["questions"][number][]>();
  for (const item of assessment.questions) {
    const matches = assessmentsById.get(item.question_id) ?? [];
    matches.push(item);
    assessmentsById.set(item.question_id, matches);
  }
  const plannedIds = new Set(
    plan ? Object.values(plan).flatMap((slots) => slots.flatMap((slot) => slot.target_question_ids)) : [],
  );
  const targets = questions.filter(({ id }) => {
    if (plannedIds.has(id)) return true;
    const matches = assessmentsById.get(id);
    return matches?.some((item) => item.performance.correctness === "incorrect");
  });
  const groups: GeneratorInput["groups"] = [];
  const covered = new Set<string>();
  const groupCounts = new Map<string, number>();

  function addGroup(source: ParsedExamQuestion[], recommendation?: AssessmentData["recommendations"][number]) {
    const ids = source.map(({ id }) => id);
    const key = ids.join("_");
    const count = (groupCounts.get(key) ?? 0) + 1;
    groupCounts.set(key, count);
    ids.forEach((id) => covered.add(id));
    groups.push({
      group_id: count === 1 ? key : `${key}_r${count}`,
      source_question_ids: ids,
      query: buildQuery(source, recommendation),
      recommend_type: recommendation?.recommend_type ?? null,
      recommendation: recommendation?.recommendation ?? "",
    });
  }

  for (const recommendation of assessment.recommendations) {
    const recTargets = new Set(recommendation.target_question_ids);
    const source = targets.filter(({ id }) => recTargets.has(id));
    if (source.length) addGroup(source, recommendation);
  }
  for (const question of targets) {
    if (!covered.has(question.id)) addGroup([question]);
  }
  return groups;
}
