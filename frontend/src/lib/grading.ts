/** Nhãn tiếng Việt và cách tính điểm dùng chung cho mọi màn hình hiển thị kết quả chấm. */
import type { Correctness, GradedBy } from "./types";

export const correctnessMeta: Record<Correctness, { label: string; badgeClass: string }> = {
  correct: { label: "Đúng", badgeClass: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  partially_correct: { label: "Đúng một phần", badgeClass: "bg-amber-50 text-amber-800 border-amber-200" },
  incorrect: { label: "Sai", badgeClass: "bg-rose-50 text-rose-700 border-rose-200" },
  unknown: { label: "Chưa rõ", badgeClass: "bg-violet-50 text-violet-700 border-violet-200" },
};

export const gradedByLabels: Record<GradedBy, string> = { code: "Tự động", ai: "AI", teacher: "Giáo viên" };

const completionLabels: Record<string, string> = {
  complete: "Làm đủ", incomplete: "Còn dở", not_attempted: "Bỏ trống", unknown: "Chưa rõ mức hoàn thành",
};
const severityLabels: Record<string, string> = {
  low: "Ảnh hưởng ít", medium: "Ảnh hưởng vừa", high: "Ảnh hưởng nhiều", unknown: "Chưa rõ mức ảnh hưởng",
};
const recommendLabels: Record<string, string> = {
  difficulty: "Độ khó", scaffolding: "Hỗ trợ từng bước", knowledge_focus: "Trọng tâm kiến thức",
  question_formulation: "Cách đặt câu hỏi", problem_context: "Bối cảnh bài toán",
  exercise_quantity: "Số lượng bài", sequencing: "Thứ tự luyện tập",
};

export const correctnessLabel = (value: string) => correctnessMeta[value as Correctness]?.label ?? value;
export const completionLabel = (value: string) => completionLabels[value] ?? value;
export const severityLabel = (value: string) => severityLabels[value] ?? value;
export const recommendLabel = (value: string) => recommendLabels[value] ?? value;

const points: Partial<Record<Correctness, number>> = { correct: 1, partially_correct: 0.5, incorrect: 0 };

/** Thang 10, chia đều các câu, giống `suggest_score` ở máy chủ. Null khi còn câu chưa rõ. */
export function suggestScore(marks: Correctness[]): number | null {
  if (marks.length === 0 || marks.includes("unknown")) return null;
  const total = marks.reduce((sum, mark) => sum + (points[mark] ?? 0), 0);
  return Math.round((total * 1000) / marks.length + 1e-9) / 100;
}

/** Nhận cả "7,5" lẫn "7.5". Null khi không phải số từ 0 đến 10. */
export function parseScore(text: string): number | null {
  const clean = text.trim().replace(",", ".");
  if (!/^\d{1,2}(\.\d{1,2})?$/.test(clean)) return null;
  const value = Number(clean);
  return value <= 10 ? value : null;
}
