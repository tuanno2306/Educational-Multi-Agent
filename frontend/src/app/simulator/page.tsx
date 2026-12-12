"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Brain,
  ChevronDown,
  ChevronRight,
  Clock,
  Cpu,
  History,
  Image as ImageIcon,
  Play,
  Square,
  Users,
} from "lucide-react";
import { MathMarkdown } from "@/components/MathMarkdown";
import { api, BAND_META, fileProxyUrl, GDPT_DIMENSIONS, streamSimulation } from "@/lib/api";
import type {
  Classroom,
  DocumentItem,
  QuestionItem,
  SimulationRunDetail,
  SimulationRunSummary,
  StudentSimulatorContext,
} from "@/lib/types";

interface LiveStudentOutput {
  profile: StudentSimulatorContext;
  status: "queued" | "running" | "done" | "error";
  thinking: string;
  answer: string;
  latencyMs?: number;
  error?: string;
  showThinking: boolean;
}

export default function SimulatorStudioPage() {
  const [tab, setTab] = useState<"studio" | "history">("studio");

  const [classrooms, setClassrooms] = useState<Classroom[]>([]);
  const [selectedClassId, setSelectedClassId] = useState("");
  const [students, setStudents] = useState<StudentSimulatorContext[]>([]);
  const [selectedProfileIds, setSelectedProfileIds] = useState<string[]>([]);

  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [questions, setQuestions] = useState<QuestionItem[]>([]);
  const [selectedDocId, setSelectedDocId] = useState("");
  const [questionMode, setQuestionMode] = useState<"bank" | "ad_hoc">("bank");
  const [selectedQuestionId, setSelectedQuestionId] = useState("");

  // Ad-hoc question + MinIO image
  const [adHocContent, setAdHocContent] = useState("");
  const [adHocTopic, setAdHocTopic] = useState("");
  const [adHocImageKey, setAdHocImageKey] = useState<string | null>(null);
  const [uploadingImg, setUploadingImg] = useState(false);

  // Model params
  const [enableThinking, setEnableThinking] = useState(true);
  const [temperature, setTemperature] = useState(0.5);
  const [maxTokens, setMaxTokens] = useState(6144);
  const [seed, setSeed] = useState(42);

  // Live streaming state
  const [running, setRunning] = useState(false);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [outputs, setOutputs] = useState<Record<string, LiveStudentOutput>>({});
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  // History tab
  const [runs, setRuns] = useState<SimulationRunSummary[]>([]);
  const [selectedRunDetail, setSelectedRunDetail] = useState<SimulationRunDetail | null>(null);

  const loadBootstrap = useCallback(async () => {
    try {
      const [clsRes, docRes, qRes] = await Promise.all([
        api.listClassrooms(),
        api.listDocuments(),
        api.listQuestions(),
      ]);
      setClassrooms(clsRes.items);
      setDocuments(docRes.items);
      setQuestions(qRes.items);
      if (clsRes.items.length > 0) setSelectedClassId(clsRes.items[0].id);
      if (docRes.items.length > 0) setSelectedDocId(docRes.items[0].id);
      if (qRes.items.length > 0) setSelectedQuestionId(qRes.items[0].id);
      else setQuestionMode("ad_hoc");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không thể tải dữ liệu khởi tạo");
    }
  }, []);

  useEffect(() => {
    loadBootstrap();
  }, [loadBootstrap]);

  useEffect(() => {
    if (!selectedClassId) return;
    api
      .listClassroomStudents(selectedClassId)
      .then((res) => {
        setStudents(res.items);
        // Mặc định chọn sẵn 2 học sinh tương phản (yếu nhất & giỏi nhất) hoặc tất cả <= 4
        if (res.items.length >= 2) {
          setSelectedProfileIds([
            res.items[0].student_profile_id,
            res.items[res.items.length - 1].student_profile_id,
          ]);
        } else {
          setSelectedProfileIds(res.items.map((s) => s.student_profile_id));
        }
      })
      .catch(() => {});
  }, [selectedClassId]);

  const loadRuns = useCallback(async () => {
    try {
      const res = await api.listSimulationRuns();
      setRuns(res.items);
      if (res.items.length > 0 && !selectedRunDetail) {
        const detail = await api.getSimulationRunDetail(res.items[0].id);
        setSelectedRunDetail(detail);
      }
    } catch {
      // ignore
    }
  }, [selectedRunDetail]);

  useEffect(() => {
    if (tab === "history") loadRuns();
  }, [tab, loadRuns]);

  const selectedQuestion = useMemo(
    () => questions.find((q) => q.id === selectedQuestionId) || null,
    [questions, selectedQuestionId]
  );

  const toggleStudent = (profileId: string) => {
    setSelectedProfileIds((prev) =>
      prev.includes(profileId) ? prev.filter((id) => id !== profileId) : [...prev, profileId]
    );
  };

  const selectRepresentative4 = () => {
    const picked: string[] = [];
    for (const band of ["can_ho_tro", "dat_chuan", "kha", "gioi"] as const) {
      const found = students.find((s) => s.differentiation_band === band);
      if (found) picked.push(found.student_profile_id);
    }
    setSelectedProfileIds(picked.length > 0 ? picked : students.map((s) => s.student_profile_id));
  };

  const handleUploadAdHocImage = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploadingImg(true);
    setError(null);
    try {
      const uploaded = await api.uploadFile(file, "questions");
      setAdHocImageKey(uploaded.object_key);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tải ảnh lên");
    } finally {
      setUploadingImg(false);
    }
  };

  const handleRunSimulation = async () => {
    if (selectedProfileIds.length === 0) {
      setError("Hãy chọn ít nhất 1 học sinh để mô phỏng");
      return;
    }
    if (questionMode === "bank" && !selectedQuestionId) {
      setError("Hãy chọn 1 câu hỏi trong ngân hàng hoặc chuyển sang Nhập nhanh");
      return;
    }
    if (questionMode === "ad_hoc" && !adHocContent.trim()) {
      setError("Hãy nhập nội dung đề bài trước khi chạy Simulator");
      return;
    }

    setError(null);
    setRunning(true);
    setActiveRunId(null);

    const chosenStudents = students.filter((s) =>
      selectedProfileIds.includes(s.student_profile_id)
    );
    const initialMap: Record<string, LiveStudentOutput> = {};
    chosenStudents.forEach((st) => {
      initialMap[st.student_profile_id] = {
        profile: st,
        status: "queued",
        thinking: "",
        answer: "",
        showThinking: enableThinking,
      };
    });
    setOutputs(initialMap);

    const controller = new AbortController();
    abortRef.current = controller;

    const activeClass = classrooms.find((c) => c.id === selectedClassId);

    try {
      await streamSimulation(
        {
          classroom_id: selectedClassId || null,
          document_id: selectedDocId || null,
          student_profile_ids: selectedProfileIds,
          question_id: questionMode === "bank" ? selectedQuestionId : null,
          ad_hoc_question_content: questionMode === "ad_hoc" ? adHocContent.trim() : null,
          ad_hoc_question_image_key: questionMode === "ad_hoc" ? adHocImageKey : null,
          ad_hoc_question_grade_level: activeClass?.grade_level || 8,
          ad_hoc_question_topic: adHocTopic.trim() || null,
          enable_thinking: enableThinking,
          temperature,
          max_completion_tokens: maxTokens,
          seed,
        },
        (evt) => {
          const type = String(evt.type || "");
          if (type === "run_created") {
            setActiveRunId(String(evt.run_id || ""));
          } else if (type === "student_start") {
            const id = String(evt.student_profile_id);
            setOutputs((prev) =>
              prev[id] ? { ...prev, [id]: { ...prev[id], status: "running" } } : prev
            );
          } else if (type === "thinking_delta") {
            const id = String(evt.student_profile_id);
            const delta = String(evt.delta || "");
            setOutputs((prev) =>
              prev[id]
                ? { ...prev, [id]: { ...prev[id], thinking: prev[id].thinking + delta } }
                : prev
            );
          } else if (type === "answer_delta") {
            const id = String(evt.student_profile_id);
            const delta = String(evt.delta || "");
            setOutputs((prev) =>
              prev[id]
                ? { ...prev, [id]: { ...prev[id], answer: prev[id].answer + delta } }
                : prev
            );
          } else if (type === "student_done") {
            const id = String(evt.student_profile_id);
            setOutputs((prev) =>
              prev[id]
                ? {
                    ...prev,
                    [id]: {
                      ...prev[id],
                      status: "done",
                      latencyMs: Number(evt.latency_ms || 0),
                      showThinking: false,
                    },
                  }
                : prev
            );
          } else if (type === "student_error") {
            const id = String(evt.student_profile_id);
            setOutputs((prev) =>
              prev[id]
                ? {
                    ...prev,
                    [id]: {
                      ...prev[id],
                      status: "error",
                      error: String(evt.error || "Lỗi không xác định"),
                    },
                  }
                : prev
            );
          }
        },
        controller.signal
      );
    } catch (e) {
      if ((e as Error).name !== "AbortError") {
        setError(e instanceof Error ? e.message : "Lỗi kết nối khi chạy mô phỏng");
      }
    } finally {
      setRunning(false);
      abortRef.current = null;
    }
  };

  const handleStop = () => {
    abortRef.current?.abort();
    setRunning(false);
  };

  const outputList = Object.values(outputs);

  return (
    <div className="mx-auto max-w-[1440px] px-6 py-6 space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 pb-5">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-900">
            Phòng Mô phỏng Học sinh
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            Mô phỏng trực tiếp cách từng học sinh giải đề Toán theo hồ sơ 5 năng lực GDPT 2018 & phạm vi đề cương, so sánh phân hóa cạnh nhau.
          </p>
        </div>

        <div className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-1 text-sm">
          <button
            type="button"
            onClick={() => setTab("studio")}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium transition ${
              tab === "studio"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-500 hover:text-slate-800"
            }`}
          >
            <Cpu className="h-4 w-4" />
            Phòng mô phỏng
          </button>
          <button
            type="button"
            onClick={() => setTab("history")}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium transition ${
              tab === "history"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-500 hover:text-slate-800"
            }`}
          >
            <History className="h-4 w-4" />
            Lịch sử phiên chạy
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-sm text-rose-700 flex items-center justify-between">
          <span>{error}</span>
          <button type="button" onClick={() => setError(null)} className="text-xs underline">
            Đóng
          </button>
        </div>
      )}

      {tab === "studio" ? (
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-6 items-start">
          {/* Control Panel (Left) */}
          <aside className="xl:col-span-4 rounded-xl border border-slate-200 bg-white p-5 space-y-5">
            {/* Step 1: Classroom & Students */}
            <div className="space-y-2.5">
              <div className="flex items-center justify-between">
                <label className="text-xs font-semibold uppercase tracking-wider text-slate-500 flex items-center gap-1.5">
                  <Users className="h-3.5 w-3.5" />
                  1. Chọn học sinh mô phỏng
                </label>
                <div className="flex items-center gap-2 text-[11px]">
                  <button
                    type="button"
                    onClick={selectRepresentative4}
                    className="text-blue-600 hover:underline font-medium"
                  >
                    4 đại diện
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      setSelectedProfileIds(students.map((s) => s.student_profile_id))
                    }
                    className="text-slate-500 hover:underline"
                  >
                    Tất cả
                  </button>
                </div>
              </div>

              <select
                value={selectedClassId}
                onChange={(e) => setSelectedClassId(e.target.value)}
                className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-800"
              >
                {classrooms.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name} (Lớp {c.grade_level})
                  </option>
                ))}
              </select>

              <div className="space-y-1.5 max-h-56 overflow-y-auto pr-1">
                {students.map((st) => {
                  const checked = selectedProfileIds.includes(st.student_profile_id);
                  const band = st.differentiation_band ? BAND_META[st.differentiation_band] : null;
                  return (
                    <label
                      key={st.student_profile_id}
                      className={`flex cursor-pointer items-center justify-between rounded-lg border px-3 py-2 text-xs transition ${
                        checked
                          ? "border-blue-300 bg-blue-50/50"
                          : "border-slate-200 bg-white hover:bg-slate-50"
                      }`}
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleStudent(st.student_profile_id)}
                          className="rounded accent-blue-600"
                        />
                        <div className="min-w-0">
                          <div className="font-medium text-slate-800 truncate">{st.full_name}</div>
                          <div className="font-mono text-[11px] text-slate-400">
                            {Number(st.current_total_score || 0).toFixed(1)}/50 • TB10:{" "}
                            {st.avg_last_10_exam_score !== null
                              ? Number(st.avg_last_10_exam_score).toFixed(1)
                              : "—"}
                          </div>
                        </div>
                      </div>
                      {band && (
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[10px] font-medium shrink-0 ${band.badgeClass}`}
                        >
                          {band.short}
                        </span>
                      )}
                    </label>
                  );
                })}
              </div>
            </div>

            {/* Step 2: Document & Question */}
            <div className="space-y-3 border-t border-slate-100 pt-4">
              <label className="block text-xs font-semibold uppercase tracking-wider text-slate-500">
                2. Đề cương & Đề bài
              </label>

              <div>
                <span className="block text-xs font-medium text-slate-700 mb-1">
                  Đề cương giới hạn kiến thức (tùy chọn)
                </span>
                <select
                  value={selectedDocId}
                  onChange={(e) => setSelectedDocId(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs"
                >
                  <option value="">-- Không giới hạn theo đề cương cụ thể --</option>
                  {documents.map((d) => (
                    <option key={d.id} value={d.id}>
                      [Lớp {d.grade_level}] {d.title}
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex rounded-lg border border-slate-200 bg-slate-50 p-0.5 text-xs">
                <button
                  type="button"
                  onClick={() => setQuestionMode("bank")}
                  className={`flex-1 rounded-md py-1.5 font-medium transition ${
                    questionMode === "bank" ? "bg-white text-slate-900 shadow-sm" : "text-slate-500"
                  }`}
                >
                  Chọn từ ngân hàng ({questions.length})
                </button>
                <button
                  type="button"
                  onClick={() => setQuestionMode("ad_hoc")}
                  className={`flex-1 rounded-md py-1.5 font-medium transition ${
                    questionMode === "ad_hoc"
                      ? "bg-white text-slate-900 shadow-sm"
                      : "text-slate-500"
                  }`}
                >
                  Nhập nhanh + Ảnh
                </button>
              </div>

              {questionMode === "bank" ? (
                <div className="space-y-2">
                  <select
                    value={selectedQuestionId}
                    onChange={(e) => setSelectedQuestionId(e.target.value)}
                    className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs"
                  >
                    <option value="">-- Chọn 1 câu hỏi --</option>
                    {questions.map((q) => (
                      <option key={q.id} value={q.id}>
                        [Lớp {q.grade_level} • ĐK {q.difficulty_level || "-"}/10]{" "}
                        {q.content.slice(0, 65)}
                      </option>
                    ))}
                  </select>
                  {selectedQuestion && (
                    <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 space-y-2">
                      <MathMarkdown content={selectedQuestion.content} className="text-xs" />
                      {(selectedQuestion.metadata?.image_url ||
                        selectedQuestion.metadata?.image_object_key) && (
                        <img
                          src={
                            fileProxyUrl(
                              selectedQuestion.metadata.image_url ||
                                selectedQuestion.metadata.image_object_key
                            ) || ""
                          }
                          alt="Ảnh câu hỏi"
                          className="max-h-36 rounded border border-slate-200 bg-white object-contain"
                        />
                      )}
                    </div>
                  )}
                </div>
              ) : (
                <div className="space-y-2">
                  <input
                    type="text"
                    value={adHocTopic}
                    onChange={(e) => setAdHocTopic(e.target.value)}
                    placeholder="Chủ đề (vd: Giải bài toán bằng cách lập phương trình)"
                    className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs"
                  />
                  <textarea
                    rows={4}
                    value={adHocContent}
                    onChange={(e) => setAdHocContent(e.target.value)}
                    placeholder="Nhập đề bài Toán (hỗ trợ LaTeX $...$)..."
                    className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-mono focus:border-blue-500 focus:outline-none"
                  />
                  <div className="flex items-center gap-2">
                    <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50">
                      <ImageIcon className="h-3.5 w-3.5 text-blue-600" />
                      {uploadingImg ? "Đang tải..." : "Đính kèm ảnh đề bài"}
                      <input
                        type="file"
                        accept="image/*"
                        onChange={handleUploadAdHocImage}
                        className="hidden"
                      />
                    </label>
                    {adHocImageKey && (
                      <button
                        type="button"
                        onClick={() => setAdHocImageKey(null)}
                        className="text-xs text-rose-600 hover:underline"
                      >
                        Xóa ảnh
                      </button>
                    )}
                  </div>
                  {adHocImageKey && (
                    <img
                      src={fileProxyUrl(adHocImageKey) || ""}
                      alt="Ảnh đính kèm"
                      className="max-h-32 rounded-lg border border-slate-200 object-contain"
                    />
                  )}
                </div>
              )}
            </div>

            {/* Step 3: Simulator Model Params */}
            <div className="space-y-3 border-t border-slate-100 pt-4">
              <label className="block text-xs font-semibold uppercase tracking-wider text-slate-500">
                3. Tùy chỉnh mô phỏng
              </label>

              <label className="flex items-center justify-between rounded-lg border border-slate-200 bg-slate-50/50 px-3 py-2 text-xs cursor-pointer">
                <span className="inline-flex items-center gap-1.5 font-medium text-slate-700">
                  <Brain className="h-3.5 w-3.5 text-blue-600" />
                  Hiển thị quá trình suy nghĩ nội tâm
                </span>
                <input
                  type="checkbox"
                  checked={enableThinking}
                  onChange={(e) => setEnableThinking(e.target.checked)}
                  className="rounded accent-blue-600"
                />
              </label>

              <div className="space-y-1">
                <div className="flex justify-between text-xs">
                  <span className="text-slate-600">Độ linh hoạt câu trả lời</span>
                  <span className="font-mono font-medium text-slate-900">
                    {temperature.toFixed(2)}
                  </span>
                </div>
                <input
                  type="range"
                  min={0.1}
                  max={1.0}
                  step={0.05}
                  value={temperature}
                  onChange={(e) => setTemperature(Number(e.target.value))}
                  className="w-full accent-blue-600"
                />
              </div>

              <div className="grid grid-cols-2 gap-2.5">
                <div>
                  <label className="block text-[11px] text-slate-500 mb-1">Độ dài tối đa</label>
                  <input
                    type="number"
                    min={512}
                    max={16384}
                    step={256}
                    value={maxTokens}
                    onChange={(e) => setMaxTokens(Number(e.target.value))}
                    className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] text-slate-500 mb-1">Mã lặp lại (Seed)</label>
                  <input
                    type="number"
                    value={seed}
                    onChange={(e) => setSeed(Number(e.target.value))}
                    className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
              </div>
            </div>

            {/* Action Button */}
            {running ? (
              <button
                type="button"
                onClick={handleStop}
                className="w-full inline-flex items-center justify-center gap-2 rounded-lg bg-rose-600 px-4 py-2.5 text-sm font-medium text-white hover:bg-rose-700 transition"
              >
                <Square className="h-4 w-4" />
                Dừng phiên mô phỏng
              </button>
            ) : (
              <button
                type="button"
                onClick={handleRunSimulation}
                className="w-full inline-flex items-center justify-center gap-2 rounded-lg bg-blue-600 px-4 py-2.5 text-sm font-medium text-white shadow-sm hover:bg-blue-700 transition"
              >
                <Play className="h-4 w-4" />
                Chạy mô phỏng ({selectedProfileIds.length} học sinh)
              </button>
            )}
          </aside>

          {/* Side-by-Side Comparison Results (Right) */}
          <section className="xl:col-span-8 space-y-4">
            {activeRunId && (
              <div className="flex items-center justify-between rounded-xl border border-slate-200 bg-slate-50/70 px-4 py-2.5 text-xs text-slate-600">
                <span>
                  Mã phiên mô phỏng:{" "}
                  <strong className="font-mono text-slate-900">{activeRunId.slice(0, 8)}</strong>
                </span>
                <span>
                  {running ? "Đang mô phỏng bài làm..." : "Đã lưu hoàn tất"}
                </span>
              </div>
            )}

            {outputList.length === 0 ? (
              <div className="rounded-2xl border border-dashed border-slate-300 bg-slate-50/40 px-8 py-20 text-center space-y-2">
                <Cpu className="mx-auto h-8 w-8 text-slate-300" />
                <h3 className="text-sm font-semibold text-slate-700">
                  Sẵn sàng mô phỏng bài làm phân hóa
                </h3>
                <p className="mx-auto max-w-md text-xs text-slate-500">
                  Chọn 2–4 học sinh thuộc các nhóm trình độ khác nhau bên trái, chọn câu hỏi Toán rồi bấm{" "}
                  <strong>Chạy Simulator</strong> để quan sát trực tiếp sự khác biệt trong tư duy và bài làm.
                </p>
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {outputList.map((item) => {
                  const st = item.profile;
                  const band = st.differentiation_band ? BAND_META[st.differentiation_band] : null;
                  return (
                    <article
                      key={st.student_profile_id}
                      className="rounded-xl border border-slate-200 bg-white overflow-hidden flex flex-col shadow-sm"
                    >
                      {/* Card Header */}
                      <div className="border-b border-slate-200 bg-slate-50/60 px-4 py-3 space-y-2">
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="flex items-center gap-2">
                              <h3 className="text-sm font-semibold text-slate-900 truncate">
                                {st.full_name}
                              </h3>
                              <span className="font-mono text-xs text-slate-400">
                                {Number(st.current_total_score || 0).toFixed(1)}/50
                              </span>
                            </div>
                            <div className="mt-0.5 flex items-center gap-2 text-[11px] text-slate-500">
                              <span>Lớp {st.grade_level}</span>
                              {item.latencyMs ? (
                                <span className="inline-flex items-center gap-1 font-mono">
                                  • <Clock className="h-3 w-3" /> {(item.latencyMs / 1000).toFixed(1)}s
                                </span>
                              ) : null}
                            </div>
                          </div>

                          <div className="flex items-center gap-1.5 shrink-0">
                            {band && (
                              <span
                                className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${band.badgeClass}`}
                              >
                                {band.short}
                              </span>
                            )}
                            <StatusPill status={item.status} />
                          </div>
                        </div>

                        {/* Compact 5 scores */}
                        <div className="flex flex-wrap gap-1">
                          {GDPT_DIMENSIONS.map((d) => {
                            const ab = st.abilities.find((a) => a.dimension_code === d.code);
                            return (
                              <span
                                key={d.code}
                                className="rounded border border-slate-200 bg-white px-1.5 py-0.5 text-[10px] text-slate-600 font-mono"
                                title={d.name}
                              >
                                {d.short.split(" ")[0]}: {ab ? Number(ab.score).toFixed(1) : "-"}
                              </span>
                            );
                          })}
                        </div>
                      </div>

                      {/* Card Body */}
                      <div className="p-4 space-y-3 flex-1">
                        {item.error && (
                          <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                            {item.error}
                          </div>
                        )}

                        {item.thinking && (
                          <div className="rounded-lg border border-slate-200 bg-slate-50/80 overflow-hidden">
                            <button
                              type="button"
                              onClick={() =>
                                setOutputs((prev) => ({
                                  ...prev,
                                  [st.student_profile_id]: {
                                    ...prev[st.student_profile_id],
                                    showThinking: !prev[st.student_profile_id].showThinking,
                                  },
                                }))
                              }
                              className="w-full flex items-center justify-between px-3 py-2 text-xs font-medium text-slate-600 hover:bg-slate-100/70"
                            >
                              <span className="inline-flex items-center gap-1.5">
                                <Brain className="h-3.5 w-3.5 text-slate-400" />
                                Quá trình suy nghĩ nội tâm ({item.thinking.length} ký tự)
                              </span>
                              {item.showThinking ? (
                                <ChevronDown className="h-3.5 w-3.5" />
                              ) : (
                                <ChevronRight className="h-3.5 w-3.5" />
                              )}
                            </button>
                            {item.showThinking && (
                              <div className="border-t border-slate-200 px-3 py-2.5 text-xs leading-relaxed text-slate-600 whitespace-pre-wrap max-h-56 overflow-y-auto font-mono">
                                {item.thinking}
                              </div>
                            )}
                          </div>
                        )}

                        <div>
                          <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 mb-1.5">
                            Bài làm học sinh
                          </div>
                          {item.answer ? (
                            <MathMarkdown content={item.answer} />
                          ) : item.status === "running" ? (
                            <div className="text-xs text-slate-400 animate-pulse">
                              Học sinh đang suy nghĩ và viết bài...
                            </div>
                          ) : item.status === "queued" ? (
                            <div className="text-xs text-slate-400">Đang chờ đến lượt...</div>
                          ) : null}
                        </div>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </section>
        </div>
      ) : (
        /* History Tab */
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-6 items-start">
          <div className="xl:col-span-4 rounded-xl border border-slate-200 bg-white overflow-hidden">
            <div className="border-b border-slate-200 bg-slate-50/60 px-4 py-3 text-sm font-semibold text-slate-900">
              Các phiên đã chạy ({runs.length})
            </div>
            <div className="divide-y divide-slate-100 max-h-[70vh] overflow-y-auto">
              {runs.length === 0 ? (
                <div className="p-8 text-center text-xs text-slate-400">
                  Chưa có phiên mô phỏng nào được lưu.
                </div>
              ) : (
                runs.map((r) => {
                  const active = selectedRunDetail?.id === r.id;
                  return (
                    <button
                      key={r.id}
                      type="button"
                      onClick={async () => {
                        const detail = await api.getSimulationRunDetail(r.id);
                        setSelectedRunDetail(detail);
                      }}
                      className={`w-full px-4 py-3 text-left transition ${
                        active ? "bg-blue-50/60" : "hover:bg-slate-50"
                      }`}
                    >
                      <div className="text-xs font-semibold text-slate-900 line-clamp-2">
                        {r.title || "Phiên mô phỏng"}
                      </div>
                      <div className="mt-1 flex items-center justify-between text-[11px] text-slate-500">
                        <span>{r.answer_count} bài làm</span>
                        <span>{new Date(r.created_at).toLocaleString("vi-VN")}</span>
                      </div>
                    </button>
                  );
                })
              )}
            </div>
          </div>

          <div className="xl:col-span-8 space-y-4">
            {!selectedRunDetail ? (
              <div className="rounded-xl border border-slate-200 p-10 text-center text-sm text-slate-400">
                Chọn 1 phiên bên trái để xem lại chi tiết bài làm đã lưu.
              </div>
            ) : (
              <>
                <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h2 className="text-sm font-semibold text-slate-900">
                      {selectedRunDetail.title}
                    </h2>
                    <span className="text-xs text-slate-500">
                      {new Date(selectedRunDetail.created_at).toLocaleString("vi-VN")}
                    </span>
                  </div>
                  {selectedRunDetail.answers[0] && (
                    <div className="rounded-lg border border-slate-200 bg-white p-3">
                      <div className="text-[11px] font-medium text-slate-400 mb-1">Đề bài</div>
                      <MathMarkdown content={selectedRunDetail.answers[0].question_content} />
                    </div>
                  )}
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {selectedRunDetail.answers.map((ans) => {
                    const snap = ans.profile_snapshot;
                    const band = snap?.differentiation_band
                      ? BAND_META[snap.differentiation_band]
                      : null;
                    return (
                      <article
                        key={ans.id}
                        className="rounded-xl border border-slate-200 bg-white p-4 space-y-3"
                      >
                        <div className="flex items-center justify-between border-b border-slate-100 pb-2">
                          <div>
                            <div className="text-sm font-semibold text-slate-900">
                              {snap?.full_name || "Học sinh"}
                            </div>
                            <div className="font-mono text-[11px] text-slate-400">
                              Snapshot: {Number(snap?.current_total_score || 0).toFixed(1)}/50
                              {ans.latency_ms ? ` • ${(ans.latency_ms / 1000).toFixed(1)}s` : ""}
                            </div>
                          </div>
                          {band && (
                            <span
                              className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${band.badgeClass}`}
                            >
                              {band.short}
                            </span>
                          )}
                        </div>

                        {ans.simulated_thought_process && (
                          <details className="rounded-lg border border-slate-200 bg-slate-50/70 text-xs">
                            <summary className="cursor-pointer px-3 py-2 font-medium text-slate-600">
                              Xem suy nghĩ nội tâm
                            </summary>
                            <div className="border-t border-slate-200 px-3 py-2 font-mono text-slate-600 whitespace-pre-wrap max-h-48 overflow-y-auto">
                              {ans.simulated_thought_process}
                            </div>
                          </details>
                        )}

                        <MathMarkdown content={ans.simulated_answer} />
                      </article>
                    );
                  })}
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function StatusPill({ status }: { status: LiveStudentOutput["status"] }) {
  if (status === "running") {
    return (
      <span className="rounded-full bg-blue-50 px-2 py-0.5 text-[10px] font-medium text-blue-700 animate-pulse">
        Đang làm bài
      </span>
    );
  }
  if (status === "done") {
    return (
      <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-700">
        Xong
      </span>
    );
  }
  if (status === "error") {
    return (
      <span className="rounded-full bg-rose-50 px-2 py-0.5 text-[10px] font-medium text-rose-700">
        Lỗi
      </span>
    );
  }
  return (
    <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-500">
      Chờ
    </span>
  );
}
