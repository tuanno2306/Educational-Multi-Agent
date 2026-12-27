"use client";

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  ArrowUpRight,
  BarChart3,
  KeyRound,
  Plus,
  RefreshCw,
  Save,
  UserCheck,
  UserPlus,
  X,
} from "lucide-react";
import { AbilityRadarChart } from "@/components/AbilityRadarChart";
import {
  TemporaryPasswords,
  type TemporaryPasswordEntry,
} from "@/components/TemporaryPasswords";
import { api, BAND_META, GDPT_DIMENSIONS } from "@/lib/api";
import { currentSchoolYear } from "@/lib/school-year";
import type {
  Classroom,
  DifferentiationBand,
  StudentProfile,
} from "@/lib/types";

export default function ClassroomsPage() {
  const [classrooms, setClassrooms] = useState<Classroom[]>([]);
  const [selectedClassId, setSelectedClassId] = useState<string>("");
  const [students, setStudents] = useState<StudentProfile[]>([]);
  const [bandFilter, setBandFilter] = useState<DifferentiationBand | "ALL">("ALL");
  const [selectedProfileId, setSelectedProfileId] = useState<string | null>(null);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  // Edit profile form
  const [editScores, setEditScores] = useState<Record<string, number>>({});
  const [editPlainText, setEditPlainText] = useState("");
  const [editInputMode, setEditInputMode] = useState<"plain_text" | "structured" | "hybrid">("hybrid");
  const [savingEdit, setSavingEdit] = useState(false);

  // Modals
  const [showNewClass, setShowNewClass] = useState(false);
  const [newClassName, setNewClassName] = useState("");
  const [newClassGrade, setNewClassGrade] = useState(5);
  const [newClassYear, setNewClassYear] = useState(() => currentSchoolYear());

  const [showNewStudent, setShowNewStudent] = useState(false);
  const [newStudentName, setNewStudentName] = useState("");
  const [newStudentCode, setNewStudentCode] = useState("");
  const [newStudentNote, setNewStudentNote] = useState("");

  // Student accounts
  const [issuingAccounts, setIssuingAccounts] = useState(false);
  const [confirmResetStudent, setConfirmResetStudent] = useState<StudentProfile | null>(null);
  const [resettingStudent, setResettingStudent] = useState(false);
  const [resetStudentError, setResetStudentError] = useState("");
  const [tempPasswords, setTempPasswords] = useState<{
    title: string;
    subtitle?: string;
    entries: TemporaryPasswordEntry[];
  } | null>(null);
  const selectedClassIdRef = useRef(selectedClassId);
  selectedClassIdRef.current = selectedClassId;

  const notify = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast(null), 3500);
  };

  const loadClassrooms = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.listClassrooms();
      setClassrooms(res.items);
      if (res.items.length > 0 && !selectedClassId) {
        // Từ trang tổng quan quay lại thì mở đúng lớp vừa xem.
        const wanted = new URLSearchParams(window.location.search).get("class");
        setSelectedClassId((res.items.find((c) => c.id === wanted) ?? res.items[0]).id);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không thể tải danh sách lớp học");
    } finally {
      setLoading(false);
    }
  }, [selectedClassId]);

  const loadStudents = useCallback(async (classId: string) => {
    if (!classId) return;
    try {
      const res = await api.listClassroomStudents(classId);
      if (selectedClassIdRef.current !== classId) return;
      setStudents(res.items);
      if (res.items.length > 0) {
        setSelectedProfileId((prev) =>
          prev && res.items.some((s) => s.student_profile_id === prev)
            ? prev
            : res.items[0].student_profile_id
        );
      } else {
        setSelectedProfileId(null);
      }
    } catch (e) {
      if (selectedClassIdRef.current !== classId) return;
      setError(e instanceof Error ? e.message : "Không thể tải danh sách học sinh");
    }
  }, []);

  useEffect(() => {
    loadClassrooms();
  }, [loadClassrooms]);

  useEffect(() => {
    if (selectedClassId) {
      loadStudents(selectedClassId);
    }
  }, [selectedClassId, loadStudents]);

  const selectedStudent = useMemo(
    () => students.find((s) => s.student_profile_id === selectedProfileId) || null,
    [students, selectedProfileId]
  );

  // Sync edit form whenever selected student changes
  useEffect(() => {
    if (!selectedStudent) return;
    const scoreMap: Record<string, number> = {};
    for (const dim of GDPT_DIMENSIONS) {
      const found = selectedStudent.abilities.find((a) => a.dimension_code === dim.code);
      scoreMap[dim.code] = found ? Number(found.score) : 5.0;
    }
    setEditScores(scoreMap);
    setEditPlainText(selectedStudent.plain_text_profile || "");
    setEditInputMode(selectedStudent.input_mode || "hybrid");
  }, [selectedStudent]);

  const filteredStudents = useMemo(() => {
    if (bandFilter === "ALL") return students;
    return students.filter((s) => s.differentiation_band === bandFilter);
  }, [students, bandFilter]);

  const activeClass = classrooms.find((c) => c.id === selectedClassId) || null;

  const bandCounts = useMemo(() => {
    const counts: Record<DifferentiationBand, number> = {
      can_ho_tro: 0,
      dat_chuan: 0,
      kha: 0,
      gioi: 0,
    };
    students.forEach((s) => {
      if (s.differentiation_band) counts[s.differentiation_band] += 1;
    });
    return counts;
  }, [students]);

  const handleSaveTeacherUpdate = async () => {
    if (!selectedStudent) return;
    setSavingEdit(true);
    setError(null);
    try {
      const updated = await api.teacherUpdateProfile(selectedStudent.student_profile_id, {
        ability_scores: editScores,
        plain_text_profile: editPlainText,
        input_mode: editInputMode,
      });
      setStudents((prev) =>
        prev.map((s) => (s.student_profile_id === updated.student_profile_id ? updated : s))
      );
        notify("Đã lưu cập nhật hồ sơ học sinh");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi lưu cập nhật");
    } finally {
      setSavingEdit(false);
    }
  };

  const handleCreateClassroom = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newClassName.trim()) return;
    try {
      const created = await api.createClassroom({
        name: newClassName.trim(),
        grade_level: Number(newClassGrade),
        academic_year: newClassYear.trim() || currentSchoolYear(),
      });
      setClassrooms((prev) => [{ ...created, student_count: 0 }, ...prev]);
      setSelectedClassId(created.id);
      setShowNewClass(false);
      setNewClassName("");
      notify(`Đã tạo lớp ${created.name}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi tạo lớp");
    }
  };

  const handleCreateStudent = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeClass || !newStudentName.trim()) return;
    try {
      const created = await api.createStudent({
        classroom_id: activeClass.id,
        student_code: newStudentCode.trim() || undefined,
        full_name: newStudentName.trim(),
        grade_level: activeClass.grade_level,
        input_mode: "hybrid",
        plain_text_profile: newStudentNote.trim() || undefined,
      });
      setStudents((prev) => [...prev, created]);
      setSelectedProfileId(created.student_profile_id);
      setShowNewStudent(false);
      setNewStudentName("");
      setNewStudentCode("");
      setNewStudentNote("");
      notify(`Đã thêm học sinh ${created.full_name}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi thêm học sinh");
    }
  };

  const handleIssueStudentAccounts = async () => {
    if (!activeClass || issuingAccounts) return;
    const targetClass = {
      id: activeClass.id,
      name: activeClass.name,
      grade_level: activeClass.grade_level,
    };
    setIssuingAccounts(true);
    setError(null);
    try {
      const res = await api.createClassroomStudentAccounts(targetClass.id);
      if (res.created.length > 0) {
        setTempPasswords({
          title: `Đã cấp ${res.created.length} tài khoản học sinh`,
          subtitle: `${targetClass.name} (Lớp ${targetClass.grade_level})`,
          entries: res.created.map((item) => ({
            full_name: item.full_name,
            username: item.username,
            temporary_password: item.temporary_password,
          })),
        });
        if (selectedClassIdRef.current === targetClass.id) {
          void loadStudents(targetClass.id);
        }
      } else {
        notify(
          res.skipped > 0
            ? `Cả ${res.skipped} học sinh trong lớp đều đã có tài khoản.`
            : "Lớp chưa có học sinh nào để cấp tài khoản."
        );
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể cấp tài khoản học sinh");
    } finally {
      setIssuingAccounts(false);
    }
  };

  const handleConfirmResetStudentPassword = async () => {
    if (!confirmResetStudent || resettingStudent) return;
    const targetStudentId = confirmResetStudent.student_id;
    const targetSubtitle = confirmResetStudent.classroom_name
      ? `${confirmResetStudent.classroom_name} (Lớp ${confirmResetStudent.grade_level})`
      : activeClass
      ? `${activeClass.name} (Lớp ${activeClass.grade_level})`
      : undefined;
    setResettingStudent(true);
    setResetStudentError("");
    try {
      const res = await api.resetStudentPassword(targetStudentId);
      setConfirmResetStudent(null);
      setTempPasswords({
        title: "Đã đặt lại mật khẩu học sinh",
        subtitle: targetSubtitle,
        entries: [
          {
            full_name: res.full_name,
            username: res.username,
            temporary_password: res.temporary_password,
          },
        ],
      });
    } catch (err) {
      setResetStudentError(
        err instanceof Error ? err.message : "Không thể đặt lại mật khẩu học sinh"
      );
    } finally {
      setResettingStudent(false);
    }
  };

  return (
    <div className="mx-auto max-w-[1440px] px-6 py-6 space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 pb-5">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-900">
            Lớp học & Hồ sơ năng lực phân hóa
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            Theo dõi và cập nhật 5 thành tố năng lực Toán học GDPT 2018 (thang 10).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            value={selectedClassId}
            onChange={(e) => setSelectedClassId(e.target.value)}
            className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-medium text-slate-800 shadow-sm focus:border-blue-500 focus:outline-none"
          >
            {classrooms.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name} (Lớp {c.grade_level})
              </option>
            ))}
          </select>

          {activeClass && (
            <Link
              href={`/classrooms/${activeClass.id}`}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 transition"
            >
              <BarChart3 className="h-4 w-4" />
              Tổng quan lớp
            </Link>
          )}

          <button
            type="button"
            onClick={() => setShowNewClass(true)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 transition"
          >
            <Plus className="h-4 w-4" />
            Tạo lớp
          </button>

          <button
            type="button"
            onClick={() => setShowNewStudent(true)}
            disabled={!activeClass}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50 transition"
          >
            <UserPlus className="h-4 w-4" />
            Thêm HS
          </button>

          <button
            type="button"
            onClick={handleIssueStudentAccounts}
            disabled={!activeClass || issuingAccounts}
            className="inline-flex items-center gap-1.5 rounded-lg border border-blue-200 bg-white px-3 py-2 text-sm font-medium text-blue-700 hover:bg-blue-50 disabled:opacity-50 transition"
          >
            <UserCheck className="h-4 w-4" />
            {issuingAccounts ? "Đang cấp tài khoản..." : "Cấp tài khoản học sinh"}
          </button>

          <Link
            href="/assessment"
            className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3.5 py-2 text-sm font-medium text-white shadow-sm hover:bg-blue-700 transition"
          >
            Mở Đánh giá bài làm
            <ArrowUpRight className="h-4 w-4" />
          </Link>
        </div>
      </div>

      {toast && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-sm text-emerald-800">
          {toast}
        </div>
      )}
      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-sm text-rose-700 flex items-center justify-between">
          <span>{error}</span>
          <button type="button" onClick={() => setError(null)} className="text-xs underline">
            Đóng
          </button>
        </div>
      )}

      {/* 4 Differentiation Tier Summary Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        {(Object.keys(BAND_META) as DifferentiationBand[]).map((code) => {
          const meta = BAND_META[code];
          const active = bandFilter === code;
          return (
            <button
              key={code}
              type="button"
              onClick={() => setBandFilter(active ? "ALL" : code)}
              className={`rounded-xl border p-4 text-left transition ${
                active
                  ? "border-blue-500 bg-blue-50/30 ring-1 ring-blue-500/20"
                  : "border-slate-200 bg-white hover:bg-slate-50/70"
              }`}
            >
              <div className="flex items-center justify-between">
                <span className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium ${meta.badgeClass}`}>
                  <span className={`h-1.5 w-1.5 rounded-full ${meta.dotClass}`} />
                  {meta.short}
                </span>
                <span className="font-mono text-xs text-slate-400">{meta.range}</span>
              </div>
              <div className="mt-3 flex items-baseline justify-between">
                <span className="text-2xl font-semibold tabular-nums text-slate-900">
                  {bandCounts[code]}
                </span>
                <span className="text-xs text-slate-500">học sinh</span>
              </div>
            </button>
          );
        })}
      </div>

      {/* Main Split: Left Student List + Right Detail Panel */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-6 items-start">
        {/* Student Table */}
        <section className="xl:col-span-7 rounded-xl border border-slate-200 bg-white overflow-hidden">
          <div className="flex items-center justify-between border-b border-slate-200 bg-slate-50/60 px-4 py-3">
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-semibold text-slate-900">
                Danh sách học sinh ({filteredStudents.length})
              </h2>
              {bandFilter !== "ALL" && (
                <button
                  type="button"
                  onClick={() => setBandFilter("ALL")}
                  className="text-xs text-blue-600 hover:underline"
                >
                  Xóa bộ lọc
                </button>
              )}
            </div>
            <button
              type="button"
              onClick={() => selectedClassId && loadStudents(selectedClassId)}
              className="inline-flex items-center gap-1 text-xs text-slate-500 hover:text-slate-800"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Làm mới
            </button>
          </div>

          {loading ? (
            <div className="p-8 text-center text-sm text-slate-400">Đang tải danh sách học sinh...</div>
          ) : filteredStudents.length === 0 ? (
            <div className="p-8 text-center text-sm text-slate-400">
              Chưa có học sinh nào trong nhóm lọc này.
            </div>
          ) : (
            <div className="divide-y divide-slate-100">
              {filteredStudents.map((st) => {
                const isSelected = st.student_profile_id === selectedProfileId;
                const band = st.differentiation_band ? BAND_META[st.differentiation_band] : null;
                const pendingCount = st.pending_proposals ?? 0;
                return (
                  <div
                    key={st.student_profile_id}
                    className={`px-4 py-3.5 transition ${
                      isSelected ? "bg-blue-50/50" : "hover:bg-slate-50/70"
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => setSelectedProfileId(st.student_profile_id)}
                      className="flex w-full flex-col gap-2 text-left"
                    >
                      <div className="flex items-center justify-between gap-3">
                        <div className="min-w-0 flex items-center gap-2.5">
                          <div
                            className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-xs font-semibold border ${
                              isSelected
                                ? "border-blue-300 bg-blue-600 text-white"
                                : "border-slate-200 bg-slate-50 text-slate-700"
                            }`}
                          >
                            {st.full_name.split(" ").slice(-1)[0]?.slice(0, 2).toUpperCase()}
                          </div>
                          <div className="min-w-0">
                            <div className="flex items-center gap-2">
                              <span className="font-medium text-sm text-slate-900 truncate">
                                {st.full_name}
                              </span>
                              {st.student_code && (
                                <span className="font-mono text-xs text-slate-400">
                                  {st.student_code}
                                </span>
                              )}
                            </div>
                            <div className="mt-0.5 flex items-center gap-1.5 text-[11px]">
                              {st.username ? (
                                <>
                                  <span className="font-mono text-slate-500">@{st.username}</span>
                                  {st.account_active === false && (
                                    <span className="rounded bg-rose-50 px-1.5 py-0.5 text-[10px] font-medium text-rose-700">
                                      Đã khóa
                                    </span>
                                  )}
                                </>
                              ) : (
                                <span className="text-slate-400">Chưa có tài khoản</span>
                              )}
                            </div>
                          </div>
                        </div>

                        <div className="text-right shrink-0 space-y-1">
                          <div className="font-mono text-sm font-semibold text-slate-900">
                            {st.current_total_score !== null
                              ? `${Number(st.current_total_score).toFixed(1)}`
                              : "—"}
                            <span className="text-xs font-normal text-slate-400">/50</span>
                          </div>
                          {band && (
                            <span
                              className={`inline-block rounded-full border px-2 py-0.5 text-[11px] font-medium ${band.badgeClass}`}
                            >
                              {band.short}
                            </span>
                          )}
                        </div>
                      </div>

                      {/* Mini 5-skill score bar */}
                      <div className="grid grid-cols-5 gap-1.5 pt-1">
                        {GDPT_DIMENSIONS.map((d) => {
                          const ab = st.abilities.find((a) => a.dimension_code === d.code);
                          const val = ab ? Number(ab.score) : 0;
                          return (
                            <div key={d.code} className="space-y-0.5">
                              <div className="flex items-center justify-between text-[10px] text-slate-400">
                                <span className="truncate">{d.short.split(" ")[0]}</span>
                                <span className="font-mono text-slate-600">{val.toFixed(1)}</span>
                              </div>
                              <div className="h-1.5 w-full rounded-full bg-slate-100 overflow-hidden">
                                <div
                                  className="h-full rounded-full bg-blue-500"
                                  style={{ width: `${Math.min(100, val * 10)}%` }}
                                />
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </button>

                    {pendingCount > 0 && (
                      <div className="mt-2 flex flex-wrap items-center">
                        <Link
                          href={`/students/${st.student_profile_id}`}
                          className="inline-flex min-h-8 items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2.5 py-0.5 text-xs font-medium text-amber-800 hover:bg-amber-100"
                        >
                          {pendingCount} đề xuất chờ duyệt
                          <ArrowUpRight aria-hidden className="h-3.5 w-3.5 shrink-0" />
                        </Link>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {/* Right Profile Detail & Action Panel */}
        <section className="xl:col-span-5 rounded-xl border border-slate-200 bg-white overflow-hidden">
          {!selectedStudent ? (
            <div className="p-10 text-center text-sm text-slate-400">
              Chọn một học sinh bên trái để xem hồ sơ năng lực chi tiết.
            </div>
          ) : (
            <div>
              {/* Profile Header */}
              <div className="border-b border-slate-200 bg-slate-50/60 px-5 py-4">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <h2 className="text-base font-semibold text-slate-900">
                        {selectedStudent.full_name}
                      </h2>
                      <span className="font-mono text-xs text-slate-400">
                        {selectedStudent.student_code}
                      </span>
                    </div>
                    <p className="mt-0.5 text-xs text-slate-500">
                      Lớp {selectedStudent.grade_level} •{" "}
                      {selectedStudent.input_mode === "hybrid"
                        ? "Hồ sơ kết hợp"
                        : selectedStudent.input_mode === "plain_text"
                        ? "Nhận xét tự do"
                        : "Theo thang điểm"}
                    </p>
                  </div>
                  {selectedStudent.differentiation_band && (
                    <span
                      className={`rounded-full border px-2.5 py-1 text-xs font-medium ${
                        BAND_META[selectedStudent.differentiation_band].badgeClass
                      }`}
                    >
                      {BAND_META[selectedStudent.differentiation_band].label}
                    </span>
                  )}
                </div>

                <div className="mt-3 flex flex-wrap items-center gap-2">
                  <Link
                    href={`/students/${selectedStudent.student_profile_id}`}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-blue-200 bg-white px-3 py-1.5 text-xs font-medium text-blue-700 hover:bg-blue-50 transition"
                  >
                    Xem hồ sơ
                    <ArrowUpRight className="h-3.5 w-3.5" />
                  </Link>
                  {selectedStudent.username ? (
                    <>
                      <span className="rounded-md border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-xs text-slate-600">
                        @{selectedStudent.username}
                      </span>
                      <button
                        type="button"
                        onClick={() => {
                          setResetStudentError("");
                          setConfirmResetStudent(selectedStudent);
                        }}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 transition"
                      >
                        <KeyRound className="h-3.5 w-3.5" />
                        Đặt lại mật khẩu
                      </button>
                    </>
                  ) : (
                    <span className="text-xs text-slate-400">Chưa có tài khoản đăng nhập</span>
                  )}
                </div>

                {/* Radar Chart */}
                <div className="mt-4 rounded-xl border border-slate-200/80 bg-white p-4">
                  <AbilityRadarChart abilities={selectedStudent.abilities} size={255} />
                </div>
              </div>

              {/* Tab Content */}
              <div className="p-5">
                  <div className="space-y-4">
                    <div className="space-y-3">
                      {GDPT_DIMENSIONS.map((dim) => {
                        const val = editScores[dim.code] ?? 5;
                        return (
                          <div key={dim.code} className="space-y-1">
                            <div className="flex items-center justify-between text-xs">
                              <span className="font-medium text-slate-700">{dim.name}</span>
                              <span className="font-mono font-semibold text-blue-700">
                                {val.toFixed(1)} / 10
                              </span>
                            </div>
                            <input
                              type="range"
                              min={1}
                              max={10}
                              step={0.5}
                              value={val}
                              onChange={(e) =>
                                setEditScores((prev) => ({
                                  ...prev,
                                  [dim.code]: Number(e.target.value),
                                }))
                              }
                              className="w-full accent-blue-600"
                            />
                          </div>
                        );
                      })}
                    </div>

                    <div className="grid grid-cols-1 gap-3 pt-2 border-t border-slate-100">
                      <div>
                        <label className="block text-xs font-medium text-slate-700 mb-1">
                          Chế độ hồ sơ năng lực
                        </label>
                        <select
                          value={editInputMode}
                          onChange={(e) =>
                            setEditInputMode(
                              e.target.value as "plain_text" | "structured" | "hybrid"
                            )
                          }
                          className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800"
                        >
                          <option value="hybrid">Kết hợp (5 điểm năng lực + Nhận xét GV)</option>
                          <option value="structured">Theo thang điểm 5 năng lực GDPT 2018</option>
                          <option value="plain_text">Ưu tiên nhận xét tự do của giáo viên</option>
                        </select>
                      </div>

                      <div>
                        <label className="block text-xs font-medium text-slate-700 mb-1">
                          Nhận xét của giáo viên
                        </label>
                        <textarea
                          rows={3}
                          value={editPlainText}
                          onChange={(e) => setEditPlainText(e.target.value)}
                          placeholder="Ví dụ: Học sinh tính nhẩm nhanh nhưng hay quên điều kiện xác định..."
                          className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                        />
                      </div>

                    </div>

                    <button
                      type="button"
                      onClick={handleSaveTeacherUpdate}
                      disabled={savingEdit}
                      className="w-full inline-flex items-center justify-center gap-2 rounded-lg bg-blue-600 px-4 py-2.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50 transition"
                    >
                      <Save className="h-3.5 w-3.5" />
                      {savingEdit ? "Đang lưu..." : "Lưu hiệu chỉnh hồ sơ"}
                    </button>
                  </div>
              </div>
            </div>
          )}
        </section>
      </div>

      {/* Modal: Tạo lớp mới */}
      {showNewClass && (
        <Modal title="Tạo lớp học mới" onClose={() => setShowNewClass(false)}>
          <form onSubmit={handleCreateClassroom} className="space-y-3">
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Tên lớp *</label>
              <input
                type="text"
                required
                value={newClassName}
                onChange={(e) => setNewClassName(e.target.value)}
                placeholder="Ví dụ: Lớp 5A1 - Toán Tiểu học"
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Khối lớp (1–12)</label>
                <input
                  type="number"
                  min={1}
                  max={12}
                  value={newClassGrade}
                  onChange={(e) => setNewClassGrade(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm font-mono"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Năm học</label>
                <input
                  type="text"
                  value={newClassYear}
                  onChange={(e) => setNewClassYear(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
                />
              </div>
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setShowNewClass(false)}
                className="rounded-lg border border-slate-200 px-3.5 py-2 text-xs font-medium text-slate-600"
              >
                Hủy
              </button>
              <button
                type="submit"
                className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-medium text-white hover:bg-blue-700"
              >
                Tạo lớp
              </button>
            </div>
          </form>
        </Modal>
      )}

      {/* Modal: Thêm học sinh */}
      {showNewStudent && activeClass && (
        <Modal
          title={`Thêm học sinh vào ${activeClass.name}`}
          onClose={() => setShowNewStudent(false)}
        >
          <form onSubmit={handleCreateStudent} className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Họ và tên *</label>
                <input
                  type="text"
                  required
                  value={newStudentName}
                  onChange={(e) => setNewStudentName(e.target.value)}
                  placeholder="Nguyễn Văn An"
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Mã học sinh</label>
                <input
                  type="text"
                  value={newStudentCode}
                  onChange={(e) => setNewStudentCode(e.target.value)}
                  placeholder="HS5A1-06"
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm font-mono"
                />
              </div>
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Nhận xét ban đầu của giáo viên
              </label>
              <textarea
                rows={3}
                value={newStudentNote}
                onChange={(e) => setNewStudentNote(e.target.value)}
                placeholder="Mô tả ngắn năng lực hiện tại (sau khi tạo có thể chỉnh 5 thanh trượt điểm 1–10)"
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
              />
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setShowNewStudent(false)}
                className="rounded-lg border border-slate-200 px-3.5 py-2 text-xs font-medium text-slate-600"
              >
                Hủy
              </button>
              <button
                type="submit"
                className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-medium text-white hover:bg-blue-700"
              >
                Thêm học sinh
              </button>
            </div>
          </form>
        </Modal>
      )}

      {/* Modal: Xác nhận đặt lại mật khẩu học sinh */}
      {confirmResetStudent && (
        <Modal
          title="Xác nhận đặt lại mật khẩu học sinh"
          busy={resettingStudent}
          onClose={() => setConfirmResetStudent(null)}
        >
          <div className="space-y-4">
            {resetStudentError && (
              <p
                role="alert"
                className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
              >
                {resetStudentError}
              </p>
            )}
            <p className="text-sm text-slate-700">
              Tạo mật khẩu tạm mới cho học sinh <strong>{confirmResetStudent.full_name}</strong> (
              <span className="font-mono">@{confirmResetStudent.username}</span>)? Phiên đăng nhập
              cũ của học sinh sẽ bị đăng xuất ngay.
            </p>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                disabled={resettingStudent}
                onClick={() => setConfirmResetStudent(null)}
                className="rounded-lg border border-slate-200 px-3.5 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
              >
                Hủy
              </button>
              <button
                type="button"
                disabled={resettingStudent}
                onClick={handleConfirmResetStudentPassword}
                className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
              >
                {resettingStudent ? "Đang tạo..." : "Đặt lại mật khẩu"}
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* Hộp thoại mật khẩu tạm (chỉ hiện một lần) */}
      {tempPasswords && (
        <TemporaryPasswords
          title={tempPasswords.title}
          subtitle={tempPasswords.subtitle}
          entries={tempPasswords.entries}
          onClose={() => setTempPasswords(null)}
        />
      )}
    </div>
  );
}

function Modal({
  title,
  busy = false,
  onClose,
  children,
}: {
  title: string;
  busy?: boolean;
  onClose: () => void;
  children: React.ReactNode;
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
        ) ??
        box.querySelector<HTMLElement>("[data-dialog-body] button:not([disabled])") ??
        box;
      target.focus();
    });
    return () => {
      window.cancelAnimationFrame(frame);
      previousFocus?.focus?.();
    };
  }, []);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) {
        onCloseRef.current();
      }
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
          <h3 id={titleId} className="text-sm font-semibold text-slate-900">
            {title}
          </h3>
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
        <div data-dialog-body className="p-5">{children}</div>
      </div>
    </div>
  );
}
