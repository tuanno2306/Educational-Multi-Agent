"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  BookOpen,
  FileText,
  FileUp,
  LoaderCircle,
  Send,
  Users,
  X,
} from "lucide-react";
import { api } from "@/lib/api";
import { canNavigate, registerNavigationGuard } from "@/lib/navigation-guard";
import type { AssignExamConfig, Classroom, DocumentItem, StudentProfile } from "@/lib/types";

const MAX_PDF_BYTES = 50 * 1024 * 1024;
const fieldClass =
  "mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100 disabled:opacity-60";
const panelClass = "space-y-4 rounded-2xl border border-slate-200 bg-white p-4 sm:p-5";

/** Giá trị cho <input type="datetime-local"> theo giờ của máy. */
function toLocalInput(date: Date): string {
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1).replace(".", ",")} MB`;
}

function validatePdfSelection(file: File, label: string): string | null {
  const isPdf = file.type === "application/pdf" || /\.pdf$/i.test(file.name);
  if (!isPdf) return `Tệp ${label} phải là tệp PDF.`;
  if (file.size === 0) return `Tệp ${label} bị rỗng.`;
  if (file.size > MAX_PDF_BYTES) return `Tệp ${label} vượt quá giới hạn 50 MB.`;
  return null;
}

function documentStatusReason(status: DocumentItem["index_status"]): string {
  if (status === "pending") return "Đang chờ xử lý";
  if (status === "indexing") return "Đang xử lý";
  if (status === "failed") return "Xử lý thất bại";
  if (status === "needs_reindex") return "Cần lập chỉ mục lại";
  return "Chưa xử lý";
}

function uniqueActiveStudents(items: StudentProfile[]): StudentProfile[] {
  const seen = new Set<string>();
  const result: StudentProfile[] = [];
  for (const item of items) {
    if (item.is_active === false || seen.has(item.student_id)) continue;
    seen.add(item.student_id);
    result.push(item);
  }
  return result;
}

export default function NewExamAssignmentPage() {
  const router = useRouter();
  const id = useId();
  const examInputRef = useRef<HTMLInputElement>(null);
  const answerKeyInputRef = useRef<HTMLInputElement>(null);
  const submittedRef = useRef(false);

  const [classrooms, setClassrooms] = useState<Classroom[]>([]);
  const [loadingInit, setLoadingInit] = useState(true);
  const [initError, setInitError] = useState("");
  const [classroomId, setClassroomId] = useState("");

  const [students, setStudents] = useState<StudentProfile[]>([]);
  const [loadingStudents, setLoadingStudents] = useState(false);
  const [studentsError, setStudentsError] = useState("");
  const [deselectedIds, setDeselectedIds] = useState<Set<string>>(() => new Set());

  const [title, setTitle] = useState("");
  const [due, setDue] = useState("");
  const [instructions, setInstructions] = useState("");

  const [examFile, setExamFile] = useState<File | null>(null);
  const [examFileError, setExamFileError] = useState("");
  const [answerKeyFile, setAnswerKeyFile] = useState<File | null>(null);
  const [answerKeyFileError, setAnswerKeyFileError] = useState("");

  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [selectedDocIds, setSelectedDocIds] = useState<Set<string>>(() => new Set());

  const [busy, setBusy] = useState(false);
  const [submitError, setSubmitError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setLoadingInit(true);
    setInitError("");
    Promise.all([
      api.listClassrooms(controller.signal),
      api.listDocuments(undefined, "materials", controller.signal),
    ])
      .then(([clsRes, docRes]) => {
        if (controller.signal.aborted) return;
        setClassrooms(clsRes.items);
        setDocuments(docRes.items);
        if (clsRes.items.length === 1) {
          setClassroomId(clsRes.items[0].id);
        }
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) {
          setInitError(e instanceof Error ? e.message : "Không tải được danh sách lớp và học liệu.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingInit(false);
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    setStudents([]);
    setDeselectedIds(new Set());
    setStudentsError("");
    if (!classroomId) {
      setLoadingStudents(false);
      return;
    }

    const controller = new AbortController();
    setLoadingStudents(true);
    api.listClassroomStudents(classroomId, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        setStudents(uniqueActiveStudents(res.items));
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) {
          setStudentsError(e instanceof Error ? e.message : "Không tải được danh sách học sinh.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingStudents(false);
      });
    return () => controller.abort();
  }, [classroomId]);

  const selectedStudents = useMemo(
    () => students.filter((student) => !deselectedIds.has(student.student_id)),
    [students, deselectedIds]
  );

  const dirty =
    busy ||
    Boolean(
      title.trim() ||
      instructions.trim() ||
      due ||
      examFile ||
      answerKeyFile ||
      selectedDocIds.size > 0 ||
      deselectedIds.size > 0
    );

  useEffect(() => {
    if (!dirty || submittedRef.current) return;
    const message = busy
      ? "Đang giao đề kiểm tra. Rời trang lúc này có thể làm gián đoạn quá trình gửi. Vẫn rời trang?"
      : "Nội dung giao đề đang nhập sẽ mất. Vẫn rời trang?";
    const removeGuard = registerNavigationGuard(async () => submittedRef.current || window.confirm(message));
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      if (submittedRef.current) return;
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => {
      removeGuard();
      window.removeEventListener("beforeunload", onBeforeUnload);
    };
  }, [dirty, busy]);

  function handleClassroomChange(nextId: string) {
    setSubmitError("");
    setClassroomId(nextId);
  }

  function toggleStudent(studentId: string) {
    setSubmitError("");
    setDeselectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(studentId)) next.delete(studentId);
      else next.add(studentId);
      return next;
    });
  }

  function selectAllStudents() {
    setSubmitError("");
    setDeselectedIds(new Set());
  }

  function clearAllStudents() {
    setSubmitError("");
    setDeselectedIds(new Set(students.map((student) => student.student_id)));
  }

  function toggleDocument(docId: string) {
    setSubmitError("");
    setSelectedDocIds((prev) => {
      const next = new Set(prev);
      if (next.has(docId)) next.delete(docId);
      else next.add(docId);
      return next;
    });
  }

  function handleExamFile(event: React.ChangeEvent<HTMLInputElement>) {
    const picked = event.currentTarget.files?.[0] ?? null;
    event.currentTarget.value = "";
    setSubmitError("");
    if (!picked) return;
    const err = validatePdfSelection(picked, "đề kiểm tra");
    if (err) {
      setExamFileError(err);
      return;
    }
    setExamFileError("");
    setExamFile(picked);
  }

  function handleAnswerKeyFile(event: React.ChangeEvent<HTMLInputElement>) {
    const picked = event.currentTarget.files?.[0] ?? null;
    event.currentTarget.value = "";
    setSubmitError("");
    if (!picked) return;
    const err = validatePdfSelection(picked, "đáp án");
    if (err) {
      setAnswerKeyFileError(err);
      return;
    }
    setAnswerKeyFileError("");
    setAnswerKeyFile(picked);
  }

  async function goBack(event: React.MouseEvent) {
    event.preventDefault();
    if (await canNavigate()) router.push("/assignments");
  }

  const noStudentsInClass = Boolean(classroomId && !loadingStudents && !studentsError && students.length === 0);
  const allUnchecked = Boolean(classroomId && !loadingStudents && students.length > 0 && selectedStudents.length === 0);

  const submitBlocker =
    !classroomId ? "Hãy chọn lớp học."
    : loadingStudents ? "Đang tải danh sách học sinh…"
    : studentsError ? "Chưa tải được danh sách học sinh."
    : noStudentsInClass ? "Lớp này chưa có học sinh đang theo học để giao đề."
    : allUnchecked ? "Hãy chọn ít nhất một học sinh để giao đề."
    : !title.trim() ? "Hãy nhập tiêu đề đề kiểm tra."
    : !examFile ? "Hãy chọn tệp PDF đề kiểm tra."
    : null;

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (busy || submitBlocker || !examFile) return;
    setSubmitError("");

    const examErr = validatePdfSelection(examFile, "đề kiểm tra");
    if (examErr) {
      setExamFileError(examErr);
      return;
    }
    if (answerKeyFile) {
      const keyErr = validatePdfSelection(answerKeyFile, "đáp án");
      if (keyErr) {
        setAnswerKeyFileError(keyErr);
        return;
      }
    }

    const dueDate = due ? new Date(due) : null;
    if (dueDate && !(dueDate.getTime() > Date.now())) {
      setSubmitError("Hạn nộp phải ở thời điểm trong tương lai.");
      return;
    }

    const config: AssignExamConfig = {
      classroom_id: classroomId,
      title: title.trim(),
      ...(instructions.trim() ? { instructions: instructions.trim() } : {}),
      ...(dueDate ? { due_at: dueDate.toISOString() } : {}),
      ...(deselectedIds.size > 0
        ? { student_ids: selectedStudents.map((student) => student.student_id) }
        : {}),
      ...(selectedDocIds.size > 0 ? { document_ids: Array.from(selectedDocIds) } : {}),
    };

    setBusy(true);
    try {
      const created = await api.assignExam(config, examFile, answerKeyFile);
      submittedRef.current = true;
      router.push(`/assignments/${created.id}`);
    } catch (e) {
      setSubmitError(e instanceof Error ? e.message : "Chưa giao được đề kiểm tra. Hãy thử lại.");
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto max-w-4xl space-y-6 px-4 py-6 sm:px-6 lg:px-8">
      <Link
        href="/assignments"
        onClick={goBack}
        className="inline-flex min-h-11 items-center gap-1.5 text-sm font-medium text-slate-600 hover:text-slate-900"
      >
        <ArrowLeft className="h-4 w-4" />Danh sách bài giao
      </Link>

      <header className="space-y-1 border-b border-slate-200 pb-5">
        <h1 className="text-xl font-semibold tracking-tight text-slate-900">Giao đề kiểm tra</h1>
        <p className="text-sm text-slate-500">
          Tải PDF đề kiểm tra để giao cho cả lớp hoặc một nhóm học sinh. Học sinh xem đề và nộp ảnh/PDF bài làm.
        </p>
      </header>

      {initError && (
        <div role="alert" className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          <AlertCircle aria-hidden className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{initError}</span>
        </div>
      )}

      <form onSubmit={handleSubmit} className="space-y-5">
        <section aria-labelledby={`${id}-sec-class`} className={panelClass}>
          <div className="flex items-center gap-2">
            <Users aria-hidden className="h-5 w-5 text-blue-600" />
            <h2 id={`${id}-sec-class`} className="font-semibold text-slate-900">1. Chọn lớp và học sinh</h2>
          </div>

          <div>
            <label htmlFor={`${id}-classroom`} className="block text-sm font-medium text-slate-800">
              Lớp học
            </label>
            <select
              id={`${id}-classroom`}
              value={classroomId}
              disabled={busy || loadingInit}
              onChange={(event) => handleClassroomChange(event.target.value)}
              className={`${fieldClass} min-h-11`}
            >
              <option value="">{loadingInit ? "Đang tải danh sách lớp…" : "Chọn lớp học"}</option>
              {classrooms.map((cls) => (
                <option key={cls.id} value={cls.id}>
                  {cls.name} · Lớp {cls.grade_level}
                </option>
              ))}
            </select>
          </div>

          {classroomId && (
            <div className="space-y-3">
              {loadingStudents ? (
                <p role="status" className="flex items-center gap-2 text-sm text-slate-500">
                  <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
                  Đang tải danh sách học sinh…
                </p>
              ) : studentsError ? (
                <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">
                  {studentsError}
                </p>
              ) : students.length === 0 ? (
                <p role="status" className="rounded-lg bg-amber-50 px-3 py-2.5 text-sm text-amber-800">
                  Lớp này chưa có học sinh đang theo học để giao đề.
                </p>
              ) : (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-sm font-medium text-slate-700">
                      Đã chọn <strong>{selectedStudents.length}/{students.length}</strong> học sinh
                      {deselectedIds.size === 0 && (
                        <span className="ml-1 font-normal text-slate-500">(cả lớp)</span>
                      )}
                    </p>
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        disabled={busy || deselectedIds.size === 0}
                        onClick={selectAllStudents}
                        className="min-h-11 rounded-lg border border-slate-200 px-3 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
                      >
                        Chọn cả lớp
                      </button>
                      <button
                        type="button"
                        disabled={busy || selectedStudents.length === 0}
                        onClick={clearAllStudents}
                        className="min-h-11 rounded-lg border border-slate-200 px-3 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
                      >
                        Bỏ chọn tất cả
                      </button>
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    {students.map((student) => {
                      const checked = !deselectedIds.has(student.student_id);
                      const checkboxId = `${id}-stu-${student.student_id}`;
                      return (
                        <label
                          key={student.student_id}
                          htmlFor={checkboxId}
                          className={`flex min-h-11 cursor-pointer items-center gap-3 rounded-xl border px-3 py-2 text-sm transition ${
                            checked ? "border-blue-300 bg-blue-50/70" : "border-slate-200 bg-white"
                          }`}
                        >
                          <input
                            id={checkboxId}
                            type="checkbox"
                            checked={checked}
                            disabled={busy}
                            onChange={() => toggleStudent(student.student_id)}
                            className="h-4 w-4 shrink-0 accent-blue-600"
                          />
                          <span className="min-w-0 flex-1">
                            <span className="block truncate font-medium text-slate-900">{student.full_name}</span>
                            {student.student_code && (
                              <span className="block truncate text-xs text-slate-500">{student.student_code}</span>
                            )}
                          </span>
                        </label>
                      );
                    })}
                  </div>

                  {allUnchecked && (
                    <p role="alert" className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800">
                      Chưa chọn học sinh nào. Hãy chọn ít nhất một học sinh để giao đề.
                    </p>
                  )}
                </>
              )}
            </div>
          )}
        </section>

        <section aria-labelledby={`${id}-sec-info`} className={panelClass}>
          <div className="flex items-center gap-2">
            <FileText aria-hidden className="h-5 w-5 text-blue-600" />
            <h2 id={`${id}-sec-info`} className="font-semibold text-slate-900">2. Thông tin đề kiểm tra</h2>
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor={`${id}-title`} className="block text-sm font-medium text-slate-800">
                Tiêu đề
              </label>
              <input
                id={`${id}-title`}
                type="text"
                required
                maxLength={200}
                value={title}
                disabled={busy}
                onChange={(event) => { setSubmitError(""); setTitle(event.target.value); }}
                placeholder="Ví dụ: Kiểm tra giữa học kỳ I"
                className={`${fieldClass} min-h-11`}
              />
            </div>

            <div>
              <label htmlFor={`${id}-due`} className="block text-sm font-medium text-slate-800">
                Hạn nộp (không bắt buộc)
              </label>
              <input
                id={`${id}-due`}
                type="datetime-local"
                value={due}
                min={toLocalInput(new Date())}
                disabled={busy}
                onChange={(event) => { setSubmitError(""); setDue(event.target.value); }}
                className={`${fieldClass} min-h-11`}
              />
            </div>
          </div>

          <div>
            <label htmlFor={`${id}-instructions`} className="block text-sm font-medium text-slate-800">
              Lời dặn (không bắt buộc)
            </label>
            <textarea
              id={`${id}-instructions`}
              rows={3}
              maxLength={2000}
              value={instructions}
              disabled={busy}
              onChange={(event) => { setSubmitError(""); setInstructions(event.target.value); }}
              placeholder="Ví dụ: Làm bài ra giấy, chụp rõ từng trang và nộp trước hạn."
              className={fieldClass}
            />
          </div>
        </section>

        <section aria-labelledby={`${id}-sec-files`} className={panelClass}>
          <div className="flex items-center gap-2">
            <FileUp aria-hidden className="h-5 w-5 text-blue-600" />
            <h2 id={`${id}-sec-files`} className="font-semibold text-slate-900">3. Tệp đề và đáp án (PDF)</h2>
          </div>

          <div className="space-y-2">
            <label htmlFor={`${id}-exam`} className="block text-sm font-medium text-slate-800">
              Tệp PDF đề kiểm tra (bắt buộc, tối đa 50 MB và 20 trang)
            </label>
            <input
              ref={examInputRef}
              id={`${id}-exam`}
              type="file"
              accept=".pdf,application/pdf"
              disabled={busy}
              onChange={handleExamFile}
              className="block w-full text-sm text-slate-700 file:mr-3 file:min-h-11 file:cursor-pointer file:rounded-lg file:border file:border-slate-300 file:bg-white file:px-4 file:text-sm file:font-medium file:text-slate-800 hover:file:bg-slate-50 disabled:opacity-60"
            />
            {examFile && (
              <div className="flex items-center justify-between gap-2 rounded-lg border border-blue-200 bg-blue-50/70 px-3 py-2 text-sm">
                <span className="min-w-0 flex-1 truncate font-medium text-slate-900" title={examFile.name}>
                  {examFile.name} <span className="font-normal text-slate-600">({formatSize(examFile.size)})</span>
                </span>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => { setExamFile(null); setExamFileError(""); }}
                  aria-label="Bỏ tệp đề kiểm tra"
                  className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-slate-600 hover:bg-white hover:text-rose-700 disabled:opacity-40"
                >
                  <X aria-hidden className="h-4 w-4" />
                </button>
              </div>
            )}
            {examFileError && (
              <p role="alert" className="text-sm text-rose-700">{examFileError}</p>
            )}
          </div>

          <div className="space-y-2 border-t border-slate-100 pt-4">
            <label htmlFor={`${id}-answer-key`} className="block text-sm font-medium text-slate-800">
              Tệp PDF đáp án (không bắt buộc)
            </label>
            <input
              ref={answerKeyInputRef}
              id={`${id}-answer-key`}
              type="file"
              accept=".pdf,application/pdf"
              disabled={busy}
              onChange={handleAnswerKeyFile}
              className="block w-full text-sm text-slate-700 file:mr-3 file:min-h-11 file:cursor-pointer file:rounded-lg file:border file:border-slate-300 file:bg-white file:px-4 file:text-sm file:font-medium file:text-slate-800 hover:file:bg-slate-50 disabled:opacity-60"
            />
            <p className="text-xs leading-5 text-slate-600">
              Học sinh không bao giờ thấy tệp này. Không có đáp án thì AI tự giải để đối chiếu, thầy cô nên kiểm tra kỹ hơn.
            </p>
            {answerKeyFile && (
              <div className="flex items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-sm">
                <span className="min-w-0 flex-1 truncate font-medium text-slate-900" title={answerKeyFile.name}>
                  {answerKeyFile.name} <span className="font-normal text-slate-600">({formatSize(answerKeyFile.size)})</span>
                </span>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => { setAnswerKeyFile(null); setAnswerKeyFileError(""); }}
                  aria-label="Bỏ tệp đáp án"
                  className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-slate-600 hover:bg-white hover:text-rose-700 disabled:opacity-40"
                >
                  <X aria-hidden className="h-4 w-4" />
                </button>
              </div>
            )}
            {answerKeyFileError && (
              <p role="alert" className="text-sm text-rose-700">{answerKeyFileError}</p>
            )}
          </div>
        </section>

        <section aria-labelledby={`${id}-sec-docs`} className={panelClass}>
          <div className="flex flex-wrap items-center gap-2">
            <BookOpen aria-hidden className="h-5 w-5 text-blue-600" />
            <h2 id={`${id}-sec-docs`} className="font-semibold text-slate-900">4. Học liệu tham khảo</h2>
            <span className="text-xs text-slate-500">Không bắt buộc</span>
          </div>

          {documents.length === 0 ? (
            <p className="text-sm text-slate-500">Chưa có học liệu nào trong kho.</p>
          ) : (
            <div className="space-y-2">
              {documents.map((doc) => {
                const ready = doc.index_status === "ready";
                const checked = ready && selectedDocIds.has(doc.id);
                const docCheckboxId = `${id}-doc-${doc.id}`;
                return (
                  <label
                    key={doc.id}
                    htmlFor={docCheckboxId}
                    className={`flex min-h-11 items-center gap-3 rounded-xl border px-3 py-2 text-sm ${
                      ready
                        ? checked
                          ? "cursor-pointer border-blue-300 bg-blue-50/70"
                          : "cursor-pointer border-slate-200 bg-white"
                        : "cursor-not-allowed border-slate-200 bg-slate-50 text-slate-400"
                    }`}
                  >
                    <input
                      id={docCheckboxId}
                      type="checkbox"
                      disabled={!ready || busy}
                      checked={checked}
                      onChange={() => toggleDocument(doc.id)}
                      className="h-4 w-4 shrink-0 accent-blue-600"
                    />
                    <span className="min-w-0 flex-1 break-words">
                      <span className={ready ? "font-medium text-slate-900" : ""}>{doc.title}</span>
                      <span className="ml-1.5 text-xs text-slate-500">
                        · Lớp {doc.grade_level}
                        {!ready && ` · ${documentStatusReason(doc.index_status)}`}
                      </span>
                    </span>
                  </label>
                );
              })}
            </div>
          )}
        </section>

        {submitError && (
          <div role="alert" className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
            <AlertCircle aria-hidden className="mt-0.5 h-4 w-4 shrink-0" />
            <span className="min-w-0 break-words">{submitError}</span>
          </div>
        )}

        <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          {submitBlocker && !busy ? (
            <p className="text-sm text-slate-600">{submitBlocker}</p>
          ) : (
            <span />
          )}
          <button
            type="submit"
            disabled={busy || submitBlocker !== null}
            className="inline-flex min-h-12 w-full items-center justify-center gap-2 rounded-xl bg-blue-600 px-6 text-base font-semibold text-white hover:bg-blue-700 disabled:opacity-50 sm:w-auto"
          >
            {busy ? <LoaderCircle className="h-5 w-5 animate-spin" /> : <Send className="h-4 w-4" />}
            {busy ? "Đang giao đề…" : "Giao đề kiểm tra"}
          </button>
        </div>
      </form>
    </div>
  );
}
