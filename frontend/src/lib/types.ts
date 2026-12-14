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

export interface DocumentItem {
  id: string;
  title: string;
  doc_type: "syllabus" | "textbook" | "lesson_plan";
  grade_level: number;
  topic_name: string | null;
  storage_path: string | null;
  extracted_text: string | null;
  metadata: Record<string, unknown>;
  index_status?: "pending" | "indexing" | "ready" | "failed" | null;
  index_error?: string | null;
  chunk_count?: number | null;
  created_at: string;
}

export interface HealthStatus {
  status: string;
  services: {
    supabase_db: { ok: boolean; message: string };
    storage: { ok: boolean; message: string };
    nvidia_nim: { ok: boolean; model: string; base_url: string; message: string };
  };
}
