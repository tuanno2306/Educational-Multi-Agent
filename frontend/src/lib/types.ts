export type DifferentiationBand = "can_ho_tro" | "dat_chuan" | "kha" | "gioi";

export interface AbilityItem {
  dimension_code: string;
  dimension_name: string;
  score: number;
  rounded_level: number;
  tier_code: DifferentiationBand | null;
  level_label: string | null;
  level_description: string | null;
  simulator_behavior: string | null;
  typical_errors: string[];
  score_source: string;
}

export interface StudentSimulatorContext {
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
  avg_last_10_exam_score: number | null;
  exams_counted: number;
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

export interface ProfileHistoryItem {
  id: string;
  trigger_source: string;
  exam_record_id: string | null;
  previous_scores: Record<string, number> | null;
  new_scores: Record<string, number> | null;
  previous_plain_text: string | null;
  new_plain_text: string | null;
  note: string | null;
  created_at: string;
}

export interface ExamRecord {
  id: string;
  exam_title: string;
  grade_level: number;
  topic_name: string | null;
  overall_score: number;
  ability_scores: Record<string, number>;
  taken_at: string;
  created_at: string;
}

export interface DocumentItem {
  id: string;
  title: string;
  doc_type: "syllabus" | "textbook" | "lesson_plan" | "worksheet" | "reference";
  grade_level: number;
  topic_name: string | null;
  storage_path: string | null;
  extracted_text: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface QuestionItem {
  id: string;
  document_id: string | null;
  document_title?: string | null;
  grade_level: number;
  topic_name: string | null;
  question_type: "multiple_choice" | "short_answer" | "essay" | "word_problem";
  content: string;
  reference_answer: string | null;
  difficulty_level: number | null;
  target_dimensions: string[];
  metadata: {
    image_object_key?: string;
    image_url?: string;
    [key: string]: unknown;
  };
  created_at: string;
}

export interface SimulationRunSummary {
  id: string;
  classroom_id: string | null;
  classroom_name: string | null;
  document_id: string | null;
  document_title: string | null;
  title: string | null;
  llm_model: string;
  prompt_version: string;
  config: Record<string, unknown>;
  status: string;
  answer_count: number;
  created_at: string;
  completed_at: string | null;
}

export interface SimulatedAnswerItem {
  id: string;
  student_profile_id: string;
  question_id: string;
  question_content: string;
  question_metadata: Record<string, unknown>;
  question_grade_level: number;
  question_topic_name: string | null;
  profile_snapshot: StudentSimulatorContext;
  simulated_thought_process: string | null;
  simulated_answer: string;
  token_usage: Record<string, unknown>;
  latency_ms: number | null;
  created_at: string;
}

export interface SimulationRunDetail extends SimulationRunSummary {
  answers: SimulatedAnswerItem[];
}

export interface HealthStatus {
  status: string;
  services: {
    supabase_db: { ok: boolean; message: string };
    minio: { ok: boolean; message: string; endpoint: string };
    nvidia_nim: { ok: boolean; model: string; base_url: string; message: string };
  };
}
