import type { AssessmentDebugData } from "@/components/AssessmentDebug";

export type Role = "admin" | "teacher" | "student";

export interface AuthUser {
  id: string;
  username: string;
  full_name: string;
  role: Role;
  student_id: string | null;
  must_change_password: boolean;
}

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
  username?: string | null;
  account_active?: boolean | null;
  is_active?: boolean;
  pending_proposals?: number;
}

export interface AdminUserItem {
  id: string;
  username: string;
  full_name: string;
  role: Role;
  is_active: boolean;
  must_change_password: boolean;
  created_at: string;
  student_id: string | null;
  classroom_name: string | null;
  classroom_count: number | null;
}

export interface AdminUserListResponse {
  items: AdminUserItem[];
  total: number;
}

export interface AdminUserWithPassword {
  user: AdminUserItem;
  temporary_password: string;
}

export interface AdminOverview {
  active_users_by_role: Record<Role, number>;
  classrooms_total: number;
  classrooms_unassigned: number;
  students_total: number;
  students_without_account: number;
  students_without_classroom: number;
  documents_by_index_status: {
    pending: number;
    indexing: number;
    ready: number;
    failed: number;
    none: number;
  };
}

export type UsageWindowDays = 7 | 30 | 90;

export interface AdminUsageTotals {
  requests: number;
  error_count: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}

export interface AdminUsageByDay {
  day: string;
  requests: number;
  error_count: number;
  total_tokens: number;
}

export interface AdminUsageByUser {
  user_id: string | null;
  full_name: string;
  username: string | null;
  role: Role | null;
  requests: number;
  error_count: number;
  total_tokens: number;
}

export interface AdminUsageByFeature {
  feature: string;
  requests: number;
  error_count: number;
  total_tokens: number;
}

export interface AdminUsageResponse {
  days: UsageWindowDays;
  totals: AdminUsageTotals;
  by_day: AdminUsageByDay[];
  by_user: AdminUsageByUser[];
  by_feature: AdminUsageByFeature[];
}

export interface StudentAccountCredential {
  student_id: string;
  full_name: string;
  username: string;
  temporary_password: string;
}

export interface BulkStudentAccountsResult {
  created: StudentAccountCredential[];
  skipped: number;
}

export interface Classroom {
  id: string;
  name: string;
  grade_level: number;
  school_level: "tieu_hoc" | "thcs" | "thpt";
  academic_year: string | null;
  student_count: number;
  students_without_account?: number;
  teacher_id?: string | null;
  teacher_name?: string | null;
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
  uploaded_by?: string | null;
  uploaded_by_name?: string | null;
  can_manage?: boolean;
  index_status?: "pending" | "indexing" | "ready" | "failed" | "needs_reindex" | null;
  index_error?: string | null;
  chunk_count?: number | null;
  created_at: string;
}

export interface ParsedExamQuestion {
  id: string;
  /** Tên câu trên đề; chỉ có ở kết quả tạo từ bài đã giao. */
  label?: string;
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

export interface AssessmentRunResult {
  id?: string;
  result_id?: string;
  run_id?: string;
  source?: "upload" | "submission";
  grading_mode?: "self" | "answer_key";
  created_at?: string;
  saved_path?: string;
  save_error?: string;
  debug?: AssessmentDebugData | null;
  assessment?: AssessmentData | null;
  profile_id: string;
  student_name: string;
  result?: string | null;
  error: string | null;
  parsed_questions?: ParsedExamQuestion[] | null;
  generation_plan?: GenerationPlan | null;
  learning_profile?: Record<string, unknown> | null;
  practice_config?: PracticeConfig | null;
}

export interface CorrectnessCounts {
  correct: number;
  partially_correct: number;
  incorrect: number;
  unknown: number;
}

export interface AssessmentHistoryItem {
  id: string;
  run_id: string;
  created_at: string;
  source: "upload" | "submission";
  grading_mode: "self" | "answer_key";
  error: string | null;
  question_count: number;
  correctness_counts: CorrectnessCounts;
  has_plan: boolean;
}

export interface PracticeReviewHistoryItem {
  id: string;
  created_at: string;
  updated_at: string;
  version_count: number;
  question_count: number;
  status: "approved" | "draft";
}

export interface GeneratorInput {
  assessment_run_id?: string;
  student_profile_id?: string;
  grade_level: number;
  learning_profile: Record<string, unknown>;
  practice_config: PracticeConfig;
  generation_plan: GenerationPlan;
  groups: {
    group_id: string;
    source_question_ids: string[];
    query: string;
    recommend_type: string | null;
    recommendation: string;
  }[];
}

export type QuestionType = "multiple_choice" | "fill_blank" | "short_answer" | "written";
export type PracticeConfig = Record<QuestionType, number>;
export interface PlannedExercise {
  target_question_ids: string[];
  learning_objective: string;
  difficulty: "foundation" | "standard" | "application" | "advanced";
  difficulty_reason: string;
  support: string;
}
export type GenerationPlan = Record<QuestionType, PlannedExercise[]>;

interface GeneratedExercise extends Omit<PlannedExercise, "target_question_ids"> {
  exercise_id?: string;
  question: string;
  hints: string[];
  answer: string;
  solution: string;
  source_question_ids: string[];
  options?: Record<OptionLabel, string>;
}

export type OptionLabel = "A" | "B" | "C" | "D";

export interface ProcessingTimingReport {
  policy: "first_full_batch";
  parallel_duration: "max_item_processing_seconds";
  excludes: string[];
  steps: {
    step: string;
    seconds: number | null;
    batch_items: number;
    batch_capacity: number;
    unit: string;
    full_batch: boolean;
    status: "ok" | "error";
  }[];
}

export interface GeneratorResult {
  processing_timings?: ProcessingTimingReport;
  sections: {
    question_type: QuestionType;
    reference_count: number;
    exercises: GeneratedExercise[];
  }[];
  warnings: string[];
  complete: boolean;
  counts?: PracticeConfig;
}

export type EvaluatorRubric =
  | "math_correctness"
  | "question_clarity"
  | "knowledge_scope"
  | "learner_fit"
  | "plan_alignment";

export interface EvaluationCheck {
  status: "pass" | "needs_revision" | "insufficient_evidence";
  observation: string | null;
  suggestion: string | null;
  evidence_node_ids?: string[];
}

export interface EvaluationReport {
  version_id: string;
  rubric_version: "v1";
  model: string;
  summary: string;
  exercises: { exercise_id: string; checks: Record<EvaluatorRubric, EvaluationCheck> }[];
  paper_structure: EvaluationCheck;
}

export interface RevisionProposal {
  processing_timings?: ProcessingTimingReport;
  proposal_id: string;
  version_id: string;
  instruction: string;
  targets: { exercise_id: string }[];
  clarification: string | null;
}

export interface PracticeReview {
  review_id: string;
  approved_version_id: string | null;
  pending_proposal: RevisionProposal | null;
  versions: {
    version_id: string;
    paper: GeneratorResult;
    evaluation: EvaluationReport | null;
    evaluation_timings?: ProcessingTimingReport;
    revision: RevisionProposal | null;
  }[];
}

export interface HealthStatus {
  status: string;
  services: {
    supabase_db: { ok: boolean; message: string };
    storage: { ok: boolean; message: string };
    generation: { provider: string; ok: boolean; model: string; base_url: string; message: string };
    embeddings: { ok: boolean; provider: string; model: string; dimensions: number; base_url: string; message: string };
  };
}

export type SubmissionStatus =
  | "assigned"
  | "in_progress"
  | "submitted"
  | "grading"
  | "graded"
  | "published"
  | "failed";

export interface AssignmentListItem {
  id: string;
  title: string;
  kind: "practice" | "exam";
  classroom_id: string;
  classroom_name: string;
  due_at: string | null;
  created_at: string;
  has_exam_file: boolean;
  has_answer_key: boolean;
  questions_state: ExamQuestionsState | null;
  total_submissions: number;
  status_counts: Record<SubmissionStatus, number>;
  student_name: string | null;
}

export interface AssignmentSubmission {
  id: string;
  student_id: string;
  full_name: string;
  status: SubmissionStatus;
  mode: "online" | "paper" | null;
  submitted_at: string | null;
  is_late: boolean;
  has_file: boolean;
  score: number | null;
  pending_proposals?: number;
}

/** Máy đọc câu hỏi từ tệp đề, rồi giáo viên xác nhận. Null với đề luyện. */
export type ExamQuestionsState = "reading" | "error" | "needs_review" | "reviewed";

export interface ExamQuestion {
  /** Null: câu giáo viên mới thêm. */
  id: string | null;
  label: string;
  question_type: QuestionType;
  text: string;
  options: { label: OptionLabel; text: string }[];
  diagram_description: string;
  reference_answer: string | null;
}

export interface AssignmentDetail {
  id: string;
  classroom_id: string;
  classroom_name: string;
  kind: "practice" | "exam";
  title: string;
  instructions: string | null;
  due_at: string | null;
  review_id: string | null;
  version_id: string | null;
  /** Bản chụp đề lúc giao; máy chủ đã bỏ `warnings` và số liệu thời gian xử lý. */
  paper: Omit<GeneratorResult, "warnings"> | null;
  has_exam_file: boolean;
  has_answer_key: boolean;
  questions_state: ExamQuestionsState | null;
  questions_error: string | null;
  questions_reviewed_at: string | null;
  exam_questions: ExamQuestion[];
  created_at: string;
  submissions: AssignmentSubmission[];
}

export interface AssignExamConfig {
  classroom_id: string;
  title: string;
  instructions?: string;
  due_at?: string;
  student_ids?: string[];
  document_ids?: string[];
}

export type Correctness = "correct" | "partially_correct" | "incorrect" | "unknown";
export type GradedBy = "code" | "ai" | "teacher";

export interface QuestionGrade {
  exercise_id: string;
  number: number;
  correctness: Correctness;
  completion: string;
  errors: AssessmentData["questions"][number]["errors"];
  feedback: string;
  graded_by: GradedBy;
  /** Kết quả gốc của máy, có từ lần đầu giáo viên sửa câu này. */
  machine?: { correctness: Correctness; graded_by: GradedBy };
  read_answer?: string;
}

export interface SubmissionQuestion {
  exercise_id: string;
  number: number;
  label: string;
  question_type: QuestionType;
  question: string;
  options: Partial<Record<OptionLabel, string>> | null;
  answer: string;
  solution: string;
  student_answer: string;
  result: QuestionGrade | null;
}

/** Bài làm của một học sinh, kèm đáp án và kết quả chấm, dành cho giáo viên. */
export interface SubmissionDetail {
  id: string;
  assignment_id: string;
  title: string;
  kind: "practice" | "exam";
  classroom_id: string;
  classroom_name: string;
  due_at: string | null;
  student_id: string;
  profile_id: string | null;
  full_name: string;
  status: SubmissionStatus;
  mode: "online" | "paper" | null;
  has_file: boolean;
  has_answer_key: boolean;
  questions_state: ExamQuestionsState | null;
  submitted_at: string | null;
  is_late: boolean;
  graded_at: string | null;
  published_at: string | null;
  teacher_comment: string | null;
  error: string | null;
  score: number | null;
  suggested_score: number | null;
  questions: SubmissionQuestion[];
}

export interface SubmissionReviewInput {
  questions?: { exercise_id: string; correctness: Exclude<Correctness, "unknown">; feedback?: string }[];
  /** Null: dùng lại điểm gợi ý. */
  score?: number | null;
  teacher_comment?: string | null;
}

export interface PublishAllResult {
  published: number;
  skipped: { submission_id: string; full_name: string; reason: string }[];
}

/** Trạng thái đã quy đổi cho học sinh: mọi bước chấm nội bộ đều là "submitted". */
export type StudentWorkStatus = "assigned" | "in_progress" | "submitted" | "published";

export interface StudentAssignmentItem {
  submission_id: string;
  title: string;
  kind: "practice" | "exam";
  due_at: string | null;
  status: StudentWorkStatus;
  submitted_at: string | null;
  is_late: boolean;
  question_count: number | null;
  score: number | null;
}

export interface StudentQuestion {
  exercise_id: string;
  number: number;
  label?: string;
  question_type?: QuestionType;
  question: string;
  hints: string[];
  options?: Partial<Record<OptionLabel, string>>;
}

export type StudentAnswers = Record<string, string>;

export interface StudentSubmission {
  submission_id: string;
  kind: "practice" | "exam";
  title: string;
  instructions: string | null;
  due_at: string | null;
  has_exam_file: boolean;
  status: StudentWorkStatus;
  mode: "online" | "paper" | null;
  has_file: boolean;
  submitted_at: string | null;
  is_late: boolean;
  answers: StudentAnswers;
  questions: StudentQuestion[];
  /** Đúng/sai các câu trắc nghiệm, có ngay sau khi nộp online và chỉ tới khi thầy cô công bố. */
  preliminary?: StudentPreliminaryResult;
  /** Chỉ có sau khi thầy cô công bố. */
  result?: StudentResult;
}

export interface StudentPreliminaryResult {
  correct: number;
  total: number;
  questions: { exercise_id: string; correctness: Correctness }[];
}

export interface PaperSubmissionResult {
  submission_id: string;
  status: StudentWorkStatus;
  mode: "paper";
  has_file: boolean;
  submitted_at: string;
  is_late: boolean;
}

export interface StudentQuestionResult {
  exercise_id: string;
  correctness: Correctness;
  feedback: string;
  correct_answer?: string;
  solution?: string;
  number?: number;
  label?: string;
  question?: string;
  options?: Partial<Record<OptionLabel, string>> | null;
}

export interface StudentResult {
  score: number | null;
  teacher_comment: string | null;
  published_at: string | null;
  questions: StudentQuestionResult[];
}

export type AbilityProposalStatus = "pending" | "accepted" | "dismissed";

export interface AbilityProposalEvidence {
  exercise_id: string;
  label: string;
}

export interface AbilityProposalChange {
  dimension_code: string;
  dimension_name: string;
  current_score: number | null;
  proposed_score: number | null;
  live_score: number | null;
  accepted_score?: number | null;
  reason: string;
  evidence: AbilityProposalEvidence[];
}

export interface AbilityProposalItem {
  id: string;
  status: AbilityProposalStatus;
  created_at: string;
  decided_at: string | null;
  decided_by_name: string | null;
  summary: string | null;
  submission_id: string;
  assignment_title: string | null;
  is_stale: boolean;
  changes: AbilityProposalChange[];
}

export interface AbilityDimensionRef {
  code: string;
  name: string;
}

export type AbilityHistorySource = "initial" | "teacher" | "proposal";

export interface AbilityHistoryItem {
  id: number;
  created_at: string;
  source: AbilityHistorySource;
  scores: Record<string, number>;
  total_score: number | null;
  changed_by_name: string | null;
  submission_title: string | null;
}

export interface AbilityHistoryResponse {
  dimensions: AbilityDimensionRef[];
  items: AbilityHistoryItem[];
}

export interface StudentAbilityPoint {
  created_at: string;
  scores: Record<string, number>;
}

export interface StudentProgressResult {
  submission_id: string;
  title: string;
  kind: "practice" | "exam";
  published_at: string;
  score: number;
}

export interface StudentProgressResponse {
  dimensions: AbilityDimensionRef[];
  ability: StudentAbilityPoint[];
  results: StudentProgressResult[];
}

export interface ClassroomOverview {
  classroom: { id: string; name: string; grade_level: number };
  days: number;
  student_count: number;
  assignment_count: number;
  submissions: { assigned: number; submitted: number; on_time: number; late: number; overdue_missing: number };
  waiting_review: number;
  failed: number;
  pending_proposals: number;
  /** Đề luyện mới nhất của mỗi em, chưa được duyệt. */
  draft_reviews: { id: string; full_name: string; created_at: string }[];
  score_by_assignment: {
    assignment_id: string;
    title: string;
    kind: "practice" | "exam";
    created_at: string;
    published_count: number;
    average: number;
  }[];
  common_errors: { error_type: string; count: number; student_count: number }[];
  attention: {
    profile_id: string | null;
    student_id: string;
    full_name: string;
    reasons: { code: "missing" | "low" | "drop"; text: string }[];
  }[];
}
