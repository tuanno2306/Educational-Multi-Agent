"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { AlertCircle, Check, LoaderCircle, Plus, RefreshCw, X } from "lucide-react";
import { api } from "@/lib/api";
import type { AdminUserItem, Classroom } from "@/lib/types";

const TEACHER_PAGE_SIZE = 200;

async function fetchAllTeachers(signal?: AbortSignal): Promise<AdminUserItem[]> {
  const all: AdminUserItem[] = [];
  let offset = 0;
  while (true) {
    const res = await api.listAdminUsers(
      { role: "teacher", limit: TEACHER_PAGE_SIZE, offset },
      signal
    );
    all.push(...res.items);
    offset += res.items.length;
    if (offset >= res.total || res.items.length === 0) break;
  }
  return all;
}

export default function AdminClassroomsPage() {
  const [classrooms, setClassrooms] = useState<Classroom[]>([]);
  const [teachers, setTeachers] = useState<AdminUserItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [onlyUnassigned, setOnlyUnassigned] = useState(false);
  const [reloadTick, setReloadTick] = useState(0);

  const [pendingTeacher, setPendingTeacher] = useState<Record<string, string>>({});
  const [savingRow, setSavingRow] = useState<Record<string, boolean>>({});
  const [savedRow, setSavedRow] = useState<Record<string, boolean>>({});
  const [rowError, setRowError] = useState<Record<string, string>>({});

  // Create classroom dialog
  const [showCreate, setShowCreate] = useState(false);
  const [newName, setNewName] = useState("");
  const [newGrade, setNewGrade] = useState(5);
  const [newYear, setNewYear] = useState("2025-2026");
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState("");
  const [toast, setToast] = useState("");

  const notify = (msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast(""), 3500);
  };

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    Promise.all([api.listClassrooms(controller.signal), fetchAllTeachers(controller.signal)])
      .then(([clsRes, teacherList]) => {
        if (controller.signal.aborted) return;
        setClassrooms(clsRes.items);
        setTeachers(teacherList);
      })
      .catch((e: unknown) => {
        if (controller.signal.aborted) return;
        setError(e instanceof Error ? e.message : "Không thể tải danh sách lớp học.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [reloadTick]);

  const activeTeachers = useMemo(
    () =>
      teachers
        .filter((t) => t.is_active)
        .sort((a, b) => a.full_name.localeCompare(b.full_name, "vi")),
    [teachers]
  );

  const unassignedCount = useMemo(
    () => classrooms.filter((c) => !c.teacher_id).length,
    [classrooms]
  );

  const visibleClassrooms = useMemo(
    () => (onlyUnassigned ? classrooms.filter((c) => !c.teacher_id) : classrooms),
    [classrooms, onlyUnassigned]
  );

  async function handleAssignChange(classroom: Classroom, nextValue: string) {
    const classroomId = classroom.id;
    const nextTeacherId = nextValue || null;

    setPendingTeacher((prev) => ({ ...prev, [classroomId]: nextValue }));
    setSavingRow((prev) => ({ ...prev, [classroomId]: true }));
    setSavedRow((prev) => ({ ...prev, [classroomId]: false }));
    setRowError((prev) => {
      const next = { ...prev };
      delete next[classroomId];
      return next;
    });

    try {
      const updated = await api.assignClassroomTeacher(classroomId, nextTeacherId);
      setClassrooms((prev) => prev.map((row) => (row.id === updated.id ? updated : row)));
      setPendingTeacher((prev) => {
        const next = { ...prev };
        delete next[classroomId];
        return next;
      });
      setSavedRow((prev) => ({ ...prev, [classroomId]: true }));
      window.setTimeout(() => {
        setSavedRow((prev) => ({ ...prev, [classroomId]: false }));
      }, 2000);
    } catch (e: unknown) {
      // Lỗi thì xóa pending để <select> trở về giá trị teacher_id cũ
      setPendingTeacher((prev) => {
        const next = { ...prev };
        delete next[classroomId];
        return next;
      });
      setRowError((prev) => ({
        ...prev,
        [classroomId]: e instanceof Error ? e.message : "Không thể phân công giáo viên.",
      }));
    } finally {
      setSavingRow((prev) => ({ ...prev, [classroomId]: false }));
    }
  }

  function openCreateDialog() {
    setNewName("");
    setNewGrade(5);
    setNewYear("2025-2026");
    setCreateError("");
    setShowCreate(true);
  }

  async function handleCreateClassroom(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = newName.trim();
    if (!trimmed) return;
    setCreateError("");
    setCreating(true);
    try {
      const created = await api.createClassroom({
        name: trimmed,
        grade_level: Number(newGrade),
        academic_year: newYear.trim() || "2025-2026",
      });
      setClassrooms((prev) => [
        { ...created, teacher_id: null, teacher_name: null, student_count: 0 },
        ...prev,
      ]);
      setShowCreate(false);
      notify(`Đã tạo lớp ${created.name}`);
    } catch (e: unknown) {
      setCreateError(e instanceof Error ? e.message : "Không thể tạo lớp học.");
    } finally {
      setCreating(false);
    }
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6 px-5 py-6 lg:px-8">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 pb-5">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-900">
            Lớp học & phân công giáo viên
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            Quản lý danh sách lớp toàn trường và phân công giáo viên phụ trách từng lớp.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setReloadTick((n) => n + 1)}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50 transition"
          >
            <RefreshCw className="h-4 w-4" />
            Làm mới
          </button>
          <button
            type="button"
            onClick={openCreateDialog}
            className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3.5 py-2 text-sm font-medium text-white shadow-sm hover:bg-blue-700 transition"
          >
            <Plus className="h-4 w-4" />
            Tạo lớp mới
          </button>
        </div>
      </div>

      {toast && (
        <div
          role="status"
          className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-sm text-emerald-800"
        >
          {toast}
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
        >
          <span className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0" />
            {error}
          </span>
          <button
            type="button"
            onClick={() => setReloadTick((n) => n + 1)}
            className="rounded-md border border-rose-300 bg-white px-2.5 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50"
          >
            Thử lại
          </button>
        </div>
      )}

      {/* Filter bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <label className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-700 hover:bg-slate-50">
          <input
            type="checkbox"
            checked={onlyUnassigned}
            onChange={(e) => setOnlyUnassigned(e.target.checked)}
            className="accent-blue-600"
          />
          <span>Chưa có giáo viên</span>
          <span className="rounded-full bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-700 ring-1 ring-amber-200">
            {unassignedCount}
          </span>
        </label>

        <span className="text-xs text-slate-500">
          Tổng {visibleClassrooms.length} lớp · {activeTeachers.length} giáo viên đang hoạt động
        </span>
      </div>

      {/* Table */}
      <section className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50/70 text-xs font-semibold uppercase tracking-wider text-slate-500">
                <th className="px-4 py-3">Tên lớp</th>
                <th className="px-4 py-3">Khối</th>
                <th className="px-4 py-3">Năm học</th>
                <th className="px-4 py-3">Số học sinh</th>
                <th className="px-4 py-3 min-w-[260px]">Giáo viên phụ trách</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {loading ? (
                <tr>
                  <td colSpan={5} className="px-4 py-10 text-center text-sm text-slate-500">
                    <span className="inline-flex items-center gap-2">
                      <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
                      Đang tải danh sách lớp học…
                    </span>
                  </td>
                </tr>
              ) : visibleClassrooms.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-4 py-10 text-center text-sm text-slate-400">
                    {onlyUnassigned
                      ? "Tất cả các lớp đều đã được phân công giáo viên."
                      : "Chưa có lớp học nào. Bấm \"Tạo lớp mới\" để bắt đầu."}
                  </td>
                </tr>
              ) : (
                visibleClassrooms.map((cls) => {
                  const currentValue =
                    cls.id in pendingTeacher ? pendingTeacher[cls.id] : cls.teacher_id ?? "";
                  const isSaving = !!savingRow[cls.id];
                  const isSaved = !!savedRow[cls.id];
                  const errMsg = rowError[cls.id];
                  const assignedMissingFromActive =
                    !!cls.teacher_id &&
                    !activeTeachers.some((teacher) => teacher.id === cls.teacher_id);

                  return (
                    <tr key={cls.id} className="hover:bg-slate-50/60 transition">
                      <td className="px-4 py-3 font-medium text-slate-900">{cls.name}</td>
                      <td className="px-4 py-3 text-slate-700 whitespace-nowrap">
                        Lớp {cls.grade_level}
                      </td>
                      <td className="px-4 py-3 text-slate-600 whitespace-nowrap">
                        {cls.academic_year || "—"}
                      </td>
                      <td className="px-4 py-3 font-mono text-slate-700 tabular-nums">
                        {cls.student_count}
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-2">
                          <select
                            aria-label={`Giáo viên phụ trách ${cls.name}`}
                            disabled={isSaving}
                            value={currentValue}
                            onChange={(e) => handleAssignChange(cls, e.target.value)}
                            className={`w-full max-w-xs rounded-lg border bg-white px-2.5 py-1.5 text-sm text-slate-800 focus:border-blue-500 focus:outline-none disabled:opacity-60 ${
                              !currentValue
                                ? "border-amber-300 bg-amber-50/40"
                                : "border-slate-200"
                            }`}
                          >
                            <option value="">— Chưa có giáo viên —</option>
                            {assignedMissingFromActive && cls.teacher_id && (
                              <option value={cls.teacher_id} disabled>
                                {cls.teacher_name || "Giáo viên"} (đã khóa)
                              </option>
                            )}
                            {activeTeachers.map((teacher) => (
                              <option key={teacher.id} value={teacher.id}>
                                {teacher.full_name} (@{teacher.username})
                              </option>
                            ))}
                          </select>

                          {isSaving && (
                            <span className="inline-flex items-center gap-1 text-xs text-slate-500 whitespace-nowrap">
                              <LoaderCircle className="h-3.5 w-3.5 animate-spin text-blue-600" />
                              Đang lưu
                            </span>
                          )}
                          {!isSaving && isSaved && (
                            <span className="inline-flex items-center gap-1 text-xs text-emerald-700 whitespace-nowrap">
                              <Check className="h-3.5 w-3.5" />
                              Đã lưu
                            </span>
                          )}
                        </div>

                        {errMsg && (
                          <p role="alert" className="mt-1.5 text-xs text-rose-600">
                            {errMsg}
                          </p>
                        )}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>

      {showCreate && (
        <CreateClassroomDialog
          busy={creating}
          error={createError}
          name={newName}
          grade={newGrade}
          year={newYear}
          onNameChange={setNewName}
          onGradeChange={setNewGrade}
          onYearChange={setNewYear}
          onClose={() => setShowCreate(false)}
          onSubmit={handleCreateClassroom}
        />
      )}
    </div>
  );
}

function CreateClassroomDialog({
  busy,
  error,
  name,
  grade,
  year,
  onNameChange,
  onGradeChange,
  onYearChange,
  onClose,
  onSubmit,
}: {
  busy: boolean;
  error: string;
  name: string;
  grade: number;
  year: string;
  onNameChange: (value: string) => void;
  onGradeChange: (value: number) => void;
  onYearChange: (value: string) => void;
  onClose: () => void;
  onSubmit: (e: React.FormEvent) => void;
}) {
  const titleId = useId();
  const boxRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    const previousFocus = document.activeElement as HTMLElement | null;
    const frame = window.requestAnimationFrame(() => {
      const box = boxRef.current;
      if (!box) return;
      const target =
        box.querySelector<HTMLElement>(
          "input:not([disabled]), select:not([disabled]), textarea:not([disabled])"
        ) ?? box;
      target.focus();
    });
    return () => {
      window.cancelAnimationFrame(frame);
      previousFocus?.focus?.();
    };
  }, []);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) onCloseRef.current();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [busy]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/25 p-4 backdrop-blur-[1px]"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <div
        ref={boxRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className="w-full max-w-md rounded-2xl border border-slate-200 bg-white shadow-xl outline-none"
      >
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
          <h2 id={titleId} className="text-sm font-semibold text-slate-900">
            Tạo lớp học mới
          </h2>
          <button
            type="button"
            disabled={busy}
            aria-label="Đóng"
            onClick={onClose}
            className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600 disabled:opacity-40"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={onSubmit} className="space-y-3.5 p-5">
          {error && (
            <p
              role="alert"
              className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
            >
              {error}
            </p>
          )}
          <div>
            <label htmlFor="cls-name" className="mb-1 block text-xs font-medium text-slate-700">
              Tên lớp *
            </label>
            <input
              id="cls-name"
              type="text"
              required
              value={name}
              onChange={(e) => onNameChange(e.target.value)}
              placeholder="Ví dụ: Lớp 5A1 - Toán Tiểu học"
              className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm focus:border-blue-500 focus:outline-none"
            />
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label htmlFor="cls-grade" className="mb-1 block text-xs font-medium text-slate-700">
                Khối lớp (1–12)
              </label>
              <input
                id="cls-grade"
                type="number"
                min={1}
                max={12}
                required
                value={grade}
                onChange={(e) => onGradeChange(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-200 px-3 py-2 font-mono text-sm focus:border-blue-500 focus:outline-none"
              />
            </div>
            <div>
              <label htmlFor="cls-year" className="mb-1 block text-xs font-medium text-slate-700">
                Năm học
              </label>
              <input
                id="cls-year"
                type="text"
                value={year}
                onChange={(e) => onYearChange(e.target.value)}
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm focus:border-blue-500 focus:outline-none"
              />
            </div>
          </div>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              disabled={busy}
              onClick={onClose}
              className="rounded-lg border border-slate-200 px-3.5 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
            >
              Hủy
            </button>
            <button
              type="submit"
              disabled={busy}
              className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
            >
              {busy ? "Đang tạo..." : "Tạo lớp"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
