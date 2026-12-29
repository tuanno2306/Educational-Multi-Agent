import type {
  AbilityHistoryResponse,
  AbilityProposalItem,
  AbilityProposalStatus,
  AdminOverview,
  AdminUsageResponse,
  AdminUserItem,
  AdminUserListResponse,
  AdminUserWithPassword,
  AssessmentHistoryItem,
  AssessmentRunResult,
  AssignExamConfig,
  AssignmentDetail,
  AssignmentListItem,
  AuthUser,
  BulkStudentAccountsResult,
  Classroom,
  ClassroomOverview,
  DifferentiationBand,
  DocumentItem,
  DocumentLibrary,
  ExamQuestion,
  GeneratorInput,
  GeneratorResult,
  HealthStatus,
  PaperSubmissionResult,
  PracticeConfig,
  PracticeReview,
  PracticeReviewHistoryItem,
  PublishAllResult,
  Role,
  StudentAccountCredential,
  StudentAnswers,
  StudentAssignmentItem,
  StudentProfile,
  StudentProgressResponse,
  StudentSubmission,
  SubmissionDetail,
  SubmissionReviewInput,
  UsageWindowDays,
} from "./types";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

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
    badgeClass: "bg-ink-50 text-ink-700 border-ink-200",
    dotClass: "bg-ink-500",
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

export function studentSubmissionFileUrl(submissionId: string): string {
  return `${API_BASE}/api/student/submissions/${encodeURIComponent(submissionId)}/file`;
}

export function studentSubmissionExamUrl(submissionId: string): string {
  return `${API_BASE}/api/student/submissions/${encodeURIComponent(submissionId)}/exam`;
}

export function assignmentSubmissionFileUrl(submissionId: string): string {
  return `${API_BASE}/api/assignments/submissions/${encodeURIComponent(submissionId)}/file`;
}

export function assignmentExamFileUrl(assignmentId: string): string {
  return `${API_BASE}/api/assignments/${encodeURIComponent(assignmentId)}/exam`;
}

export function assignmentAnswerKeyFileUrl(assignmentId: string): string {
  return `${API_BASE}/api/assignments/${encodeURIComponent(assignmentId)}/answer-key`;
}

export interface PaperUploadHandle {
  promise: Promise<PaperSubmissionResult>;
  abort: () => void;
}

export function uploadStudentPaper(
  submissionId: string,
  files: File[],
  onProgress?: (percent: number) => void
): PaperUploadHandle {
  const xhr = new XMLHttpRequest();
  let aborted = false;

  const promise = new Promise<PaperSubmissionResult>((resolve, reject) => {
    const form = new FormData();
    for (const file of files) {
      form.append("files", file, file.name);
    }

    xhr.open("POST", `${API_BASE}/api/student/submissions/${encodeURIComponent(submissionId)}/paper`);
    xhr.withCredentials = true;
    xhr.timeout = 120_000;

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress?.(Math.min(100, Math.round((event.loaded / event.total) * 100)));
      }
    };

    xhr.onload = () => {
      if (xhr.status === 401 && typeof window !== "undefined") {
        window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText) as PaperSubmissionResult);
        } catch {
          reject(new ApiError("Phản hồi từ máy chủ không hợp lệ.", xhr.status));
        }
        return;
      }
      let msg = `Lỗi API (${xhr.status})`;
      try {
        const err = JSON.parse(xhr.responseText);
        if (err?.detail) {
          msg = typeof err.detail === "string" ? err.detail : JSON.stringify(err.detail);
        }
      } catch {
        // giữ thông báo mặc định
      }
      reject(new ApiError(msg, xhr.status));
    };

    xhr.onerror = () => {
      reject(
        new ApiError(
          "Chưa nộp được vì mất kết nối mạng. Danh sách tệp vẫn còn nguyên, em thử lại nhé.",
          0
        )
      );
    };

    xhr.ontimeout = () => {
      reject(
        new ApiError(
          "Tải bài lên quá lâu. Em kiểm tra kết nối mạng rồi thử lại nhé.",
          0
        )
      );
    };

    xhr.onabort = () => {
      if (aborted) reject(new ApiError("Đã hủy gửi bài.", 0));
    };

    xhr.send(form);
  });

  return {
    promise,
    abort: () => {
      aborted = true;
      xhr.abort();
    },
  };
}

export const UNAUTHORIZED_EVENT = "eduagent:unauthorized";

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export async function authFetch(path: string, init?: RequestInit): Promise<Response> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: "include",
    cache: "no-store",
  }).catch((error: unknown) => {
    // Trình duyệt báo mất mạng bằng tiếng Anh; vẫn giữ kiểu TypeError để nơi gọi phân biệt với ApiError.
    if (error instanceof TypeError) throw new TypeError("Không kết nối được máy chủ. Hãy kiểm tra mạng rồi thử lại.");
    throw error;
  });
  if (res.status === 401 && !path.startsWith("/api/auth/") && typeof window !== "undefined") {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
  return res;
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await authFetch(path, {
    ...init,
    headers: {
      ...(init?.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    let msg = `Lỗi API (${res.status})`;
    try {
      const err = await res.json();
      if (err?.detail) msg = typeof err.detail === "string" ? err.detail : JSON.stringify(err.detail);
    } catch {
      // ignore
    }
    throw new ApiError(msg, res.status);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

export const api = {
  login: (username: string, password: string) =>
    apiFetch<AuthUser>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),
  logout: () => apiFetch<void>("/api/auth/logout", { method: "POST" }),
  me: () => apiFetch<AuthUser>("/api/auth/me"),
  changePassword: (current_password: string, new_password: string) =>
    apiFetch<AuthUser>("/api/auth/password", {
      method: "POST",
      body: JSON.stringify({ current_password, new_password }),
    }),

  getHealth: (signal?: AbortSignal) => apiFetch<HealthStatus>("/api/health", { signal }),
  getAdminOverview: (signal?: AbortSignal) =>
    apiFetch<AdminOverview>("/api/admin/overview", { signal }),
  getAdminUsage: (days: UsageWindowDays = 30, signal?: AbortSignal) =>
    apiFetch<AdminUsageResponse>(`/api/admin/usage?days=${days}`, { signal }),

  listClassrooms: (signal?: AbortSignal) =>
    apiFetch<{ items: Classroom[] }>("/api/classrooms", { signal }),
  createClassroom: (body: { name: string; grade_level: number; academic_year?: string }) =>
    apiFetch<Classroom>("/api/classrooms", { method: "POST", body: JSON.stringify(body) }),

  assignClassroomTeacher: (classroomId: string, teacherId: string | null) =>
    apiFetch<Classroom>(`/api/admin/classrooms/${classroomId}`, {
      method: "PATCH",
      body: JSON.stringify({ teacher_id: teacherId }),
    }),

  getClassroomOverview: (classroomId: string, days: number, signal?: AbortSignal) =>
    apiFetch<ClassroomOverview>(`/api/classrooms/${classroomId}/overview?days=${days}`, { signal }),

  listClassroomStudents: (classroomId: string, signal?: AbortSignal) =>
    apiFetch<{ items: StudentProfile[] }>(`/api/classrooms/${classroomId}/students`, { signal }),

  createClassroomStudentAccounts: (classroomId: string) =>
    apiFetch<BulkStudentAccountsResult>(`/api/classrooms/${classroomId}/student-accounts`, {
      method: "POST",
    }),

  resetStudentPassword: (studentId: string) =>
    apiFetch<StudentAccountCredential>(`/api/students/${studentId}/reset-password`, {
      method: "POST",
    }),

  listAdminUsers: (
    params?: { role?: Role | ""; q?: string; limit?: number; offset?: number },
    signal?: AbortSignal
  ) => {
    const query = new URLSearchParams();
    if (params?.role) query.set("role", params.role);
    if (params?.q) query.set("q", params.q);
    if (params?.limit !== undefined) query.set("limit", String(params.limit));
    if (params?.offset !== undefined) query.set("offset", String(params.offset));
    const qs = query.toString();
    return apiFetch<AdminUserListResponse>(`/api/admin/users${qs ? `?${qs}` : ""}`, { signal });
  },

  createAdminUser: (body: { username: string; full_name: string; role: "teacher" | "admin" }) =>
    apiFetch<AdminUserWithPassword>("/api/admin/users", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  updateAdminUser: (userId: string, body: { full_name?: string; is_active?: boolean }) =>
    apiFetch<AdminUserItem>(`/api/admin/users/${userId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),

  resetAdminUserPassword: (userId: string) =>
    apiFetch<AdminUserWithPassword>(`/api/admin/users/${userId}/reset-password`, {
      method: "POST",
    }),

  getProfile: (profileId: string, signal?: AbortSignal) =>
    apiFetch<StudentProfile>(`/api/profiles/${profileId}`, { signal }),

  listProfileAssessments: (profileId: string, signal?: AbortSignal) =>
    apiFetch<{ items: AssessmentHistoryItem[] }>(`/api/profiles/${profileId}/assessments`, { signal }),

  getAssessmentResult: (resultId: string, signal?: AbortSignal) =>
    apiFetch<AssessmentRunResult>(`/api/assessments/${resultId}`, { signal }),

  listProfilePracticeReviews: (profileId: string, signal?: AbortSignal) =>
    apiFetch<{ items: PracticeReviewHistoryItem[] }>(`/api/profiles/${profileId}/practice-reviews`, { signal }),

  getProfileAbilityHistory: (profileId: string, signal?: AbortSignal) =>
    apiFetch<AbilityHistoryResponse>(`/api/profiles/${profileId}/ability-history`, { signal }),

  listProfileAbilityProposals: (
    profileId: string,
    status: AbilityProposalStatus | "all" = "pending",
    signal?: AbortSignal
  ) =>
    apiFetch<{ items: AbilityProposalItem[] }>(
      `/api/profiles/${profileId}/ability-proposals?status=${encodeURIComponent(status)}`,
      { signal }
    ),

  acceptAbilityProposal: (proposalId: string, scores: Record<string, number>) =>
    apiFetch<AbilityProposalItem>(`/api/ability-proposals/${proposalId}/accept`, {
      method: "POST",
      body: JSON.stringify({ scores }),
    }),

  dismissAbilityProposal: (proposalId: string) =>
    apiFetch<AbilityProposalItem>(`/api/ability-proposals/${proposalId}/dismiss`, {
      method: "POST",
    }),

  createStudent: (body: {
    classroom_id: string;
    student_code?: string;
    full_name: string;
    grade_level: number;
    input_mode: "plain_text" | "structured" | "hybrid";
    plain_text_profile?: string;
    initial_scores?: Record<string, number>;
  }) => apiFetch<StudentProfile>("/api/students", { method: "POST", body: JSON.stringify(body) }),

  teacherUpdateProfile: (
    profileId: string,
    body: {
      ability_scores?: Record<string, number>;
      plain_text_profile?: string;
      input_mode?: "plain_text" | "structured" | "hybrid";
    }
  ) =>
    apiFetch<StudentProfile>(`/api/profiles/${profileId}/teacher-update`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),

  listDocuments: (gradeLevel?: number, library: DocumentLibrary = "materials", signal?: AbortSignal) => {
    const query = new URLSearchParams({ library });
    if (gradeLevel) query.set("grade_level", String(gradeLevel));
    return apiFetch<{ items: DocumentItem[] }>(`/api/documents?${query}`, { signal });
  },
  generateExercises: (body: GeneratorInput, signal?: AbortSignal) =>
    apiFetch<GeneratorResult>("/api/generator/run", { method: "POST", body: JSON.stringify(body), signal }),
  createPracticeReview: (body: GeneratorInput, signal?: AbortSignal) =>
    apiFetch<{ paper: GeneratorResult; review: PracticeReview | null }>("/api/practice-reviews", {
      method: "POST", body: JSON.stringify(body), signal,
    }),
  getPracticeReview: (id: string, signal?: AbortSignal) =>
    apiFetch<PracticeReview>(`/api/practice-reviews/${id}`, { signal }),
  evaluatePracticeVersion: (id: string, version: string, signal?: AbortSignal) =>
    apiFetch<PracticeReview>(`/api/practice-reviews/${id}/versions/${version}/evaluate`, { method: "POST", signal }),
  proposePracticeRevision: (id: string, version: string, instruction: string, signal?: AbortSignal) =>
    apiFetch<PracticeReview>(`/api/practice-reviews/${id}/versions/${version}/proposal`, {
      method: "POST", body: JSON.stringify({ instruction }), signal,
    }),
  revisePracticeVersion: (id: string, version: string, proposalId: string, signal?: AbortSignal) =>
    apiFetch<PracticeReview>(`/api/practice-reviews/${id}/versions/${version}/revise`, {
      method: "POST", body: JSON.stringify({ proposal_id: proposalId }), signal,
    }),
  approvePracticeVersion: (id: string, version: string, signal?: AbortSignal) =>
    apiFetch<PracticeReview>(`/api/practice-reviews/${id}/versions/${version}/approve`, { method: "POST", signal }),

  assignPractice: (body: { review_id: string; title?: string; instructions?: string; due_at?: string }) =>
    apiFetch<AssignmentDetail>("/api/assignments/practice", { method: "POST", body: JSON.stringify(body) }),
  assignExam: (config: AssignExamConfig, exam: File, answerKey?: File | null) => {
    const form = new FormData();
    form.append("config", JSON.stringify(config));
    form.append("exam", exam);
    if (answerKey) form.append("answer_key", answerKey);
    return apiFetch<AssignmentDetail>("/api/assignments/exam", { method: "POST", body: form });
  },
  listAssignments: (classroomId?: string, signal?: AbortSignal) =>
    apiFetch<{ items: AssignmentListItem[] }>(
      `/api/assignments${classroomId ? `?classroom_id=${encodeURIComponent(classroomId)}` : ""}`,
      { signal }
    ),
  getAssignment: (id: string, signal?: AbortSignal) =>
    apiFetch<AssignmentDetail>(`/api/assignments/${id}`, { signal }),
  /** Xác nhận câu hỏi máy đọc từ đề, có thể kèm sửa. `regrade`: đồng ý chấm lại các bài đã chấm. */
  reviewExamQuestions: (id: string, body: { questions: ExamQuestion[]; regrade: boolean }) =>
    apiFetch<AssignmentDetail>(`/api/assignments/${id}/questions`, { method: "PUT", body: JSON.stringify(body) }),
  retryExamReading: (id: string) =>
    apiFetch<AssignmentDetail>(`/api/assignments/${id}/read-questions`, { method: "POST" }),
  revokeAssignment: (id: string) => apiFetch<void>(`/api/assignments/${id}`, { method: "DELETE" }),

  publishAssignment: (id: string) =>
    apiFetch<PublishAllResult>(`/api/assignments/${id}/publish`, { method: "POST" }),
  getSubmission: (id: string, signal?: AbortSignal) =>
    apiFetch<SubmissionDetail>(`/api/assignments/submissions/${id}`, { signal }),
  reviewSubmission: (id: string, body: SubmissionReviewInput) =>
    apiFetch<SubmissionDetail>(`/api/assignments/submissions/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  changeSubmission: (id: string, action: "publish" | "unpublish" | "regrade") =>
    apiFetch<SubmissionDetail>(`/api/assignments/submissions/${id}/${action}`, { method: "POST" }),
  createNextPlan: (id: string, practice_config: PracticeConfig, signal?: AbortSignal) =>
    apiFetch<AssessmentRunResult>(`/api/assignments/submissions/${id}/next-plan`, {
      method: "POST",
      body: JSON.stringify({ practice_config }),
      signal,
    }),
  proposeSubmissionAbilities: (id: string) =>
    apiFetch<{ queued: boolean }>(`/api/assignments/submissions/${id}/propose-abilities`, {
      method: "POST",
    }),

  listStudentAssignments: (signal?: AbortSignal) =>
    apiFetch<{ items: StudentAssignmentItem[] }>("/api/student/assignments", { signal }),
  getStudentProgress: (signal?: AbortSignal) =>
    apiFetch<StudentProgressResponse>("/api/student/progress", { signal }),
  getStudentSubmission: (id: string, signal?: AbortSignal) =>
    apiFetch<StudentSubmission>(`/api/student/submissions/${id}`, { signal }),
  saveStudentAnswers: (id: string, answers: StudentAnswers, init?: Pick<RequestInit, "keepalive" | "signal">) =>
    apiFetch<{ updated_at: string }>(`/api/student/submissions/${id}/answers`, {
      method: "PUT", body: JSON.stringify({ answers }), ...init,
    }),
  submitStudentAnswers: (id: string, answers: StudentAnswers) =>
    apiFetch<{ submitted_at: string; is_late: boolean }>(`/api/student/submissions/${id}/submit`, {
      method: "POST", body: JSON.stringify({ answers }),
    }),

  createDocument: (body: {
    title: string;
    doc_type: string;
    grade_level: number;
    topic_name?: string;
    storage_path?: string | null;
    extracted_text?: string | null;
    metadata?: Record<string, unknown>;
  }) => apiFetch<DocumentItem>("/api/documents", { method: "POST", body: JSON.stringify(body) }),
  deleteDocument: (id: string) =>
    apiFetch<{ deleted: boolean }>(`/api/documents/${id}`, { method: "DELETE" }),
  retryDocumentIndex: (id: string) =>
    apiFetch<{ status: string }>(`/api/documents/${id}/retry-index`, { method: "POST" }),

  uploadFile: async (file: File, folder: "documents" = "documents") => {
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
      file_info: { filename: string; kind: string; page_count?: number };
    }>("/api/files/upload", { method: "POST", body: form });
  },

};

