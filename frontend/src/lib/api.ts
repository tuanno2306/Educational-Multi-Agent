import type {
  Classroom,
  DifferentiationBand,
  DocumentItem,
  ExamRecord,
  HealthStatus,
  ProfileHistoryItem,
  QuestionItem,
  SimulationRunDetail,
  SimulationRunSummary,
  StudentSimulatorContext,
} from "./types";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8001";

export const BAND_META: Record<
  DifferentiationBand,
  { label: string; short: string; badgeClass: string; dotClass: string; range: string }
> = {
  can_ho_tro: {
    label: "Cần hỗ trợ nền tảng",
    short: "Cần hỗ trợ",
    badgeClass: "bg-rose-50 text-rose-700 border-rose-200",
    dotClass: "bg-rose-500",
    range: "5–15 đ",
  },
  dat_chuan: {
    label: "Đạt chuẩn cơ bản",
    short: "Đạt chuẩn",
    badgeClass: "bg-amber-50 text-amber-700 border-amber-200",
    dotClass: "bg-amber-500",
    range: "16–30 đ",
  },
  kha: {
    label: "Vận dụng (Khá)",
    short: "Khá",
    badgeClass: "bg-blue-50 text-blue-700 border-blue-200",
    dotClass: "bg-blue-500",
    range: "31–40 đ",
  },
  gioi: {
    label: "Vận dụng cao (Giỏi)",
    short: "Giỏi",
    badgeClass: "bg-emerald-50 text-emerald-700 border-emerald-200",
    dotClass: "bg-emerald-500",
    range: "41–50 đ",
  },
};

export const GDPT_DIMENSIONS = [
  { code: "mathematical_thinking_reasoning", short: "Tư duy & Lập luận", name: "Tư duy và lập luận toán học" },
  { code: "mathematical_modeling", short: "Mô hình hóa", name: "Mô hình hóa toán học" },
  { code: "mathematical_problem_solving", short: "Giải quyết VĐ", name: "Giải quyết vấn đề toán học" },
  { code: "mathematical_communication", short: "Giao tiếp Toán", name: "Giao tiếp toán học" },
  { code: "mathematical_tools_usage", short: "Sử dụng công cụ", name: "Sử dụng công cụ, phương tiện học toán" },
] as const;

export function fileProxyUrl(pathOrUrl?: string | null): string | null {
  if (!pathOrUrl) return null;
  if (pathOrUrl.startsWith("http://") || pathOrUrl.startsWith("https://")) return pathOrUrl;
  if (pathOrUrl.startsWith("/api/files/")) return `${API_BASE}${pathOrUrl}`;
  return `${API_BASE}/api/files/${pathOrUrl}`;
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      ...(init?.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      ...(init?.headers || {}),
    },
    cache: "no-store",
  });
  if (!res.ok) {
    let msg = `Lỗi API (${res.status})`;
    try {
      const err = await res.json();
      if (err?.detail) msg = typeof err.detail === "string" ? err.detail : JSON.stringify(err.detail);
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

export const api = {
  getHealth: () => apiFetch<HealthStatus>("/api/health"),

  listClassrooms: () => apiFetch<{ items: Classroom[] }>("/api/classrooms"),
  createClassroom: (body: { name: string; grade_level: number; academic_year?: string }) =>
    apiFetch<Classroom>("/api/classrooms", { method: "POST", body: JSON.stringify(body) }),

  listClassroomStudents: (classroomId: string) =>
    apiFetch<{ items: StudentSimulatorContext[] }>(`/api/classrooms/${classroomId}/students`),

  createStudent: (body: {
    classroom_id: string;
    student_code?: string;
    full_name: string;
    grade_level: number;
    input_mode: "plain_text" | "structured" | "hybrid";
    plain_text_profile?: string;
    initial_scores?: Record<string, number>;
  }) => apiFetch<StudentSimulatorContext>("/api/students", { method: "POST", body: JSON.stringify(body) }),

  teacherUpdateProfile: (
    profileId: string,
    body: {
      ability_scores?: Record<string, number>;
      plain_text_profile?: string;
      input_mode?: "plain_text" | "structured" | "hybrid";
      note?: string;
    }
  ) =>
    apiFetch<StudentSimulatorContext>(`/api/profiles/${profileId}/teacher-update`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),

  getProfileHistory: (profileId: string) =>
    apiFetch<{ history: ProfileHistoryItem[]; exams: ExamRecord[] }>(`/api/profiles/${profileId}/history`),

  addExamRecord: (
    studentId: string,
    body: {
      exam_title: string;
      grade_level: number;
      topic_name?: string;
      overall_score: number;
      ability_scores?: Record<string, number>;
    }
  ) =>
    apiFetch<{ exam: ExamRecord; updated_profile: StudentSimulatorContext }>(`/api/students/${studentId}/exams`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  listDocuments: (gradeLevel?: number) =>
    apiFetch<{ items: DocumentItem[] }>(
      gradeLevel ? `/api/documents?grade_level=${gradeLevel}` : "/api/documents"
    ),
  createDocument: (body: {
    title: string;
    doc_type: string;
    grade_level: number;
    topic_name?: string;
    storage_path?: string | null;
    extracted_text?: string | null;
  }) => apiFetch<DocumentItem>("/api/documents", { method: "POST", body: JSON.stringify(body) }),
  deleteDocument: (id: string) =>
    apiFetch<{ deleted: boolean }>(`/api/documents/${id}`, { method: "DELETE" }),

  listQuestions: (gradeLevel?: number) =>
    apiFetch<{ items: QuestionItem[] }>(
      gradeLevel ? `/api/questions?grade_level=${gradeLevel}` : "/api/questions"
    ),
  createQuestion: (body: {
    document_id?: string | null;
    grade_level: number;
    topic_name?: string;
    question_type: string;
    content: string;
    reference_answer?: string;
    difficulty_level?: number;
    target_dimensions?: string[];
    image_object_key?: string | null;
  }) => apiFetch<QuestionItem>("/api/questions", { method: "POST", body: JSON.stringify(body) }),
  deleteQuestion: (id: string) =>
    apiFetch<{ deleted: boolean }>(`/api/questions/${id}`, { method: "DELETE" }),

  uploadFile: async (file: File, folder: "documents" | "questions" = "questions") => {
    const form = new FormData();
    form.append("file", file);
    form.append("folder", folder);
    return apiFetch<{
      bucket: string;
      object_key: string;
      content_type: string;
      size: number;
      url: string;
      filename: string;
      extracted_text: string | null;
    }>("/api/files/upload", { method: "POST", body: form });
  },

  listSimulationRuns: () => apiFetch<{ items: SimulationRunSummary[] }>("/api/simulator/runs"),
  getSimulationRunDetail: (runId: string) => apiFetch<SimulationRunDetail>(`/api/simulator/runs/${runId}`),
};

export interface StreamSimulationPayload {
  classroom_id?: string | null;
  document_id?: string | null;
  student_profile_ids: string[];
  question_id?: string | null;
  ad_hoc_question_content?: string | null;
  ad_hoc_question_image_key?: string | null;
  ad_hoc_question_grade_level?: number | null;
  ad_hoc_question_topic?: string | null;
  title?: string | null;
  enable_thinking: boolean;
  temperature: number;
  max_completion_tokens: number;
  seed: number;
}

export async function streamSimulation(
  payload: StreamSimulationPayload,
  onEvent: (event: Record<string, unknown>) => void,
  signal?: AbortSignal
): Promise<void> {
  const res = await fetch(`${API_BASE}/api/simulator/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal,
  });

  if (!res.ok || !res.body) {
    let msg = `Lỗi chạy Simulator (${res.status})`;
    try {
      const err = await res.json();
      if (err?.detail) msg = String(err.detail);
    } catch {
      // ignore
    }
    throw new Error(msg);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop() || "";
    for (const part of parts) {
      const line = part
        .split("\n")
        .find((l) => l.startsWith("data: "));
      if (!line) continue;
      const raw = line.slice(6).trim();
      if (!raw) continue;
      try {
        onEvent(JSON.parse(raw));
      } catch {
        // ignore malformed chunk
      }
    }
  }
}
