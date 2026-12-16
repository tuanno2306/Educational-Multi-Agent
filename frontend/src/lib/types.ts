export type DifferentiationBand = "can_ho_tro" | "dat_chuan" | "kha" | "gioi";

export interface AbilityItem {
  dimension_code: string;
  dimension_name: string;
  score: number;
  rounded_level: number;
  tier_code: DifferentiationBand | null;
  level_label: string | null;
  level_description: string | null;
  typical_errors: string[];
  score_source: string;
}

export interface StudentProfile {
  student_profile_id: string;
  student_id: string;
  student_code: string | null;
  full_name: string;
  grade_level: number;
  classroom_id: string | null;
  classroom_name: string | null;
  school_level: "tieu_hoc" | "thcs" | "thpt" | null;
  tree_code: string;
  input_mode: "plain_text" | "structured" | "hybrid";
  plain_text_profile: string | null;
  current_total_score: number | null;
  differentiation_band: DifferentiationBand | null;
  last_updated_source: string;
  updated_at: string;
  abilities: AbilityItem[];
}

export interface Classroom {
  id: string;
  name: string;
  grade_level: number;
  school_level: "tieu_hoc" | "thcs" | "thpt";
  academic_year: string | null;
  student_count: number;
  created_at: string;
}

export type DocumentLibrary = "materials" | "reference_exams";

export interface DocumentItem {
  id: string;
  title: string;
  doc_type: "syllabus" | "textbook" | "lesson_plan" | "reference";
  grade_level: number;
  topic_name: string | null;
  storage_path: string | null;
  extracted_text: string | null;
  metadata: Record<string, unknown>;
  index_status?: "pending" | "indexing" | "ready" | "failed" | "needs_reindex" | null;
  index_error?: string | null;
  chunk_count?: number | null;
  created_at: string;
}

export interface ParsedExamQuestion {
  id: string;
  text: string;
  diagram_description: string;
  references: string[];
}

interface QuestionPerformance {
  correctness: "correct" | "partially_correct" | "incorrect" | "unknown";
  completion: "complete" | "incomplete" | "not_attempted" | "unknown";
}

interface AssessmentRecommendation {
  target_question_ids: string[];
  recommend_type: string;
  reason: string;
  recommendation: string;
}

export interface AssessmentData {
  test_id: string;
  student_id: string;
  questions: {
    question_id: string;
    performance: QuestionPerformance;
    errors: { error_type: string; description: string; evidence: string; possible_cause: string | null; severity: string }[];
  }[];
  recommendations: AssessmentRecommendation[];
}

export interface GeneratorInput {
  grade_level: number;
  groups: {
    group_id: string;
    source_question_ids: string[];
    query: string;
    recommend_type: string | null;
    recommendation: string;
  }[];
}

interface GeneratedExercise {
  question: string;
  hints: string[];
  answer: string;
  solution: string;
}

type OptionLabel = "A" | "B" | "C" | "D";

interface GeneratedMultipleChoice extends GeneratedExercise {
  options: Record<OptionLabel, string>;
  answer: OptionLabel;
}

export interface GeneratorResult {
  groups: {
    group_id: string;
    source_question_ids: string[];
    recommendation: string;
    reference_count: number;
    multiple_choice: GeneratedMultipleChoice[];
    written: GeneratedExercise[];
  }[];
  warnings: string[];
}

export interface HealthStatus {
  status: string;
  services: {
    supabase_db: { ok: boolean; message: string };
    storage: { ok: boolean; message: string };
    gemini: { ok: boolean; model: string; base_url: string; message: string };
    nvidia_nim: { ok: boolean; model: string; base_url: string; message: string };
  };
}
