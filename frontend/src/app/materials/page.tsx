"use client";

import { useCallback, useEffect, useState } from "react";
import {
  BookOpen,
  FileText,
  Image as ImageIcon,
  Plus,
  Trash2,
  Upload,
} from "lucide-react";
import { MathMarkdown } from "@/components/MathMarkdown";
import { api, fileProxyUrl, GDPT_DIMENSIONS } from "@/lib/api";
import type { DocumentItem, QuestionItem } from "@/lib/types";

export default function MaterialsPage() {
  const [tab, setTab] = useState<"questions" | "documents">("questions");
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [questions, setQuestions] = useState<QuestionItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  // Document form
  const [docTitle, setDocTitle] = useState("");
  const [docType, setDocType] = useState("syllabus");
  const [docGrade, setDocGrade] = useState(8);
  const [docTopic, setDocTopic] = useState("");
  const [docText, setDocText] = useState("");
  const [docStoragePath, setDocStoragePath] = useState<string | null>(null);
  const [uploadingDoc, setUploadingDoc] = useState(false);

  // Question form
  const [qDocId, setQDocId] = useState<string>("");
  const [qGrade, setQGrade] = useState(8);
  const [qTopic, setQTopic] = useState("");
  const [qType, setQType] = useState("essay");
  const [qDifficulty, setQDifficulty] = useState(5);
  const [qContent, setQContent] = useState("");
  const [qRefAnswer, setQRefAnswer] = useState("");
  const [qDims, setQDims] = useState<string[]>(["mathematical_problem_solving"]);
  const [qImageKey, setQImageKey] = useState<string | null>(null);
  const [uploadingImg, setUploadingImg] = useState(false);

  const notify = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast(null), 3500);
  };

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [docsRes, qRes] = await Promise.all([api.listDocuments(), api.listQuestions()]);
      setDocuments(docsRes.items);
      setQuestions(qRes.items);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không thể tải học liệu và đề bài");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handleUploadDocFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploadingDoc(true);
    setError(null);
    try {
      const uploaded = await api.uploadFile(file, "documents");
      setDocStoragePath(uploaded.object_key);
      if (!docTitle) setDocTitle(file.name.replace(/\.[^.]+$/, ""));
      if (uploaded.extracted_text) setDocText(uploaded.extracted_text);
      notify("Đã tải tệp học liệu lên thành công");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tải tệp lên");
    } finally {
      setUploadingDoc(false);
    }
  };

  const handleCreateDocument = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!docTitle.trim()) return;
    setError(null);
    try {
      const created = await api.createDocument({
        title: docTitle.trim(),
        doc_type: docType,
        grade_level: docGrade,
        topic_name: docTopic.trim() || undefined,
        storage_path: docStoragePath,
        extracted_text: docText.trim() || null,
      });
      setDocuments((prev) => [created, ...prev]);
      setDocTitle("");
      setDocTopic("");
      setDocText("");
      setDocStoragePath(null);
      notify("Đã lưu đề cương / học liệu");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tạo học liệu");
    }
  };

  const handleUploadQuestionImage = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploadingImg(true);
    setError(null);
    try {
      const uploaded = await api.uploadFile(file, "questions");
      setQImageKey(uploaded.object_key);
      notify("Đã tải ảnh đề bài lên thành công");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tải ảnh lên");
    } finally {
      setUploadingImg(false);
    }
  };

  const handleCreateQuestion = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!qContent.trim()) return;
    setError(null);
    try {
      const created = await api.createQuestion({
        document_id: qDocId || null,
        grade_level: qGrade,
        topic_name: qTopic.trim() || undefined,
        question_type: qType,
        content: qContent.trim(),
        reference_answer: qRefAnswer.trim() || undefined,
        difficulty_level: qDifficulty,
        target_dimensions: qDims,
        image_object_key: qImageKey,
      });
      setQuestions((prev) => [created, ...prev]);
      setQContent("");
      setQRefAnswer("");
      setQImageKey(null);
      notify("Đã thêm câu hỏi vào ngân hàng đề");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tạo câu hỏi");
    }
  };

  const toggleDim = (code: string) => {
    setQDims((prev) =>
      prev.includes(code) ? prev.filter((c) => c !== code) : [...prev, code]
    );
  };

  return (
    <div className="mx-auto max-w-[1440px] px-6 py-6 space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 pb-5">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-900">
            Học liệu, Đề cương & Ngân hàng Đề bài
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            Quản lý đề cương bám sát chương trình và ngân hàng đề Toán (hỗ trợ công thức toán học và ảnh minh họa).
          </p>
        </div>

        <div className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-1 text-sm">
          <button
            type="button"
            onClick={() => setTab("questions")}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium transition ${
              tab === "questions"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-500 hover:text-slate-800"
            }`}
          >
            <FileText className="h-4 w-4" />
            Ngân hàng Đề bài ({questions.length})
          </button>
          <button
            type="button"
            onClick={() => setTab("documents")}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium transition ${
              tab === "documents"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-500 hover:text-slate-800"
            }`}
          >
            <BookOpen className="h-4 w-4" />
            Đề cương & Học liệu ({documents.length})
          </button>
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

      {tab === "questions" ? (
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-6 items-start">
          {/* Create Question Form */}
          <form
            onSubmit={handleCreateQuestion}
            className="xl:col-span-5 rounded-xl border border-slate-200 bg-white p-5 space-y-4"
          >
            <div className="flex items-center gap-2 border-b border-slate-100 pb-3">
              <Plus className="h-4 w-4 text-blue-600" />
              <h2 className="text-sm font-semibold text-slate-900">Tạo câu hỏi Toán mới</h2>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Khối lớp (1–12)</label>
                <input
                  type="number"
                  min={1}
                  max={12}
                  value={qGrade}
                  onChange={(e) => setQGrade(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-mono"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Độ khó (1–10)</label>
                <input
                  type="number"
                  min={1}
                  max={10}
                  value={qDifficulty}
                  onChange={(e) => setQDifficulty(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-mono"
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Chủ đề</label>
                <input
                  type="text"
                  value={qTopic}
                  onChange={(e) => setQTopic(e.target.value)}
                  placeholder="Phương trình bậc nhất"
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Dạng bài</label>
                <select
                  value={qType}
                  onChange={(e) => setQType(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs"
                >
                  <option value="essay">Tự luận</option>
                  <option value="word_problem">Bài toán thực tế / lời văn</option>
                  <option value="short_answer">Trả lời ngắn</option>
                  <option value="multiple_choice">Trắc nghiệm</option>
                </select>
              </div>
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Gắn với Đề cương / Học liệu
              </label>
              <select
                value={qDocId}
                onChange={(e) => setQDocId(e.target.value)}
                className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs"
              >
                <option value="">-- Không gắn --</option>
                {documents.map((d) => (
                  <option key={d.id} value={d.id}>
                    [Lớp {d.grade_level}] {d.title}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Nội dung đề bài (hỗ trợ LaTeX `$...$` và `$$...$$`) *
              </label>
              <textarea
                rows={4}
                required
                value={qContent}
                onChange={(e) => setQContent(e.target.value)}
                placeholder="Ví dụ: Giải phương trình $\frac{2x - 1}{3} - \frac{x + 2}{2} = 1$"
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-mono focus:border-blue-500 focus:outline-none"
              />
              {qContent.trim() && (
                <div className="mt-2 rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                  <div className="text-[11px] font-medium text-slate-400 mb-1">Xem trước LaTeX</div>
                  <MathMarkdown content={qContent} />
                </div>
              )}
            </div>

            {/* Upload question image */}
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Ảnh hình vẽ / đề bài minh họa (tùy chọn)
              </label>
              <div className="flex items-center gap-3">
                <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50">
                  <ImageIcon className="h-3.5 w-3.5 text-blue-600" />
                  {uploadingImg ? "Đang tải lên..." : "Chọn ảnh (PNG/JPG)"}
                  <input
                    type="file"
                    accept="image/*"
                    onChange={handleUploadQuestionImage}
                    className="hidden"
                  />
                </label>
                {qImageKey && (
                  <button
                    type="button"
                    onClick={() => setQImageKey(null)}
                    className="text-xs text-rose-600 hover:underline"
                  >
                    Gỡ ảnh
                  </button>
                )}
              </div>
              {qImageKey && (
                <img
                  src={fileProxyUrl(qImageKey) || ""}
                  alt="Ảnh đề bài"
                  className="mt-2 max-h-40 rounded-lg border border-slate-200 object-contain bg-slate-50"
                />
              )}
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1.5">
                Năng lực GDPT 2018 mục tiêu
              </label>
              <div className="flex flex-wrap gap-1.5">
                {GDPT_DIMENSIONS.map((d) => {
                  const active = qDims.includes(d.code);
                  return (
                    <button
                      key={d.code}
                      type="button"
                      onClick={() => toggleDim(d.code)}
                      className={`rounded-full border px-2.5 py-1 text-[11px] font-medium transition ${
                        active
                          ? "border-blue-300 bg-blue-50 text-blue-700"
                          : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                      }`}
                    >
                      {d.short}
                    </button>
                  );
                })}
              </div>
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Đáp án tham khảo (tùy chọn)
              </label>
              <textarea
                rows={2}
                value={qRefAnswer}
                onChange={(e) => setQRefAnswer(e.target.value)}
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs"
              />
            </div>

            <button
              type="submit"
              className="w-full rounded-lg bg-blue-600 px-4 py-2.5 text-xs font-medium text-white hover:bg-blue-700 transition"
            >
              Lưu câu hỏi
            </button>
          </form>

          {/* Question List */}
          <div className="xl:col-span-7 space-y-3">
            {loading ? (
              <div className="rounded-xl border border-slate-200 p-8 text-center text-sm text-slate-400">
                Đang tải ngân hàng câu hỏi...
              </div>
            ) : questions.length === 0 ? (
              <div className="rounded-xl border border-dashed border-slate-300 p-10 text-center text-sm text-slate-400">
                Chưa có câu hỏi nào. Hãy tạo câu hỏi đầu tiên ở biểu mẫu bên trái.
              </div>
            ) : (
              questions.map((q) => {
                const imgUrl = fileProxyUrl(q.metadata?.image_url || q.metadata?.image_object_key);
                return (
                  <article
                    key={q.id}
                    className="rounded-xl border border-slate-200 bg-white p-4 space-y-3"
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="flex flex-wrap items-center gap-1.5 text-xs">
                        <span className="rounded-md bg-slate-100 px-2 py-0.5 font-mono font-medium text-slate-700">
                          Lớp {q.grade_level}
                        </span>
                        {q.topic_name && (
                          <span className="rounded-md bg-blue-50 px-2 py-0.5 font-medium text-blue-700">
                            {q.topic_name}
                          </span>
                        )}
                        {q.difficulty_level && (
                          <span className="rounded-md border border-slate-200 px-2 py-0.5 font-mono text-slate-600">
                            Độ khó {q.difficulty_level}/10
                          </span>
                        )}
                        {q.document_title && (
                          <span className="text-slate-400">• {q.document_title}</span>
                        )}
                      </div>
                      <button
                        type="button"
                        onClick={async () => {
                          await api.deleteQuestion(q.id);
                          setQuestions((prev) => prev.filter((item) => item.id !== q.id));
                        }}
                        className="rounded p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                        title="Xóa câu hỏi"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>

                    <MathMarkdown content={q.content} />

                    {imgUrl && (
                      <img
                        src={imgUrl}
                        alt="Hình minh họa đề bài"
                        className="max-h-52 rounded-lg border border-slate-200 bg-slate-50 object-contain"
                      />
                    )}
                  </article>
                );
              })
            )}
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-6 items-start">
          {/* Create Document Form */}
          <form
            onSubmit={handleCreateDocument}
            className="xl:col-span-5 rounded-xl border border-slate-200 bg-white p-5 space-y-4"
          >
            <div className="flex items-center gap-2 border-b border-slate-100 pb-3">
              <Upload className="h-4 w-4 text-blue-600" />
              <h2 className="text-sm font-semibold text-slate-900">Thêm Đề cương / Học liệu</h2>
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Tải tệp PDF / TXT / Ảnh (tự động trích xuất nội dung PDF)
              </label>
              <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50">
                <Upload className="h-3.5 w-3.5 text-blue-600" />
                {uploadingDoc ? "Đang tải lên..." : "Chọn tệp học liệu"}
                <input
                  type="file"
                  accept=".pdf,.txt,.md,image/*"
                  onChange={handleUploadDocFile}
                  className="hidden"
                />
              </label>
              {docStoragePath && (
                <div className="mt-1 font-mono text-[11px] text-emerald-700">
                  Đã đính kèm tệp thành công
                </div>
              )}
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Tiêu đề *</label>
              <input
                type="text"
                required
                value={docTitle}
                onChange={(e) => setDocTitle(e.target.value)}
                placeholder="Ví dụ: Đề cương Chương Phương trình bậc nhất một ẩn - Toán 8"
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs"
              />
            </div>

            <div className="grid grid-cols-3 gap-2.5">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Loại</label>
                <select
                  value={docType}
                  onChange={(e) => setDocType(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-xs"
                >
                  <option value="syllabus">Đề cương</option>
                  <option value="textbook">Giáo trình/SGK</option>
                  <option value="lesson_plan">Kế hoạch bài dạy</option>
                  <option value="worksheet">Phiếu bài tập</option>
                  <option value="reference">Tham khảo</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Khối lớp</label>
                <input
                  type="number"
                  min={1}
                  max={12}
                  value={docGrade}
                  onChange={(e) => setDocGrade(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-2 text-xs font-mono"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Chủ đề</label>
                <input
                  type="text"
                  value={docTopic}
                  onChange={(e) => setDocTopic(e.target.value)}
                  placeholder="Đại số 8"
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-2 text-xs"
                />
              </div>
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Nội dung đề cương / Yêu cầu cần đạt (Simulator dùng để giới hạn phạm vi kiến thức)
              </label>
              <textarea
                rows={6}
                value={docText}
                onChange={(e) => setDocText(e.target.value)}
                placeholder="Dán nội dung đề cương hoặc tải PDF ở trên để tự trích xuất..."
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs focus:border-blue-500 focus:outline-none"
              />
            </div>

            <button
              type="submit"
              className="w-full rounded-lg bg-blue-600 px-4 py-2.5 text-xs font-medium text-white hover:bg-blue-700 transition"
            >
              Lưu học liệu
            </button>
          </form>

          {/* Document List */}
          <div className="xl:col-span-7 space-y-3">
            {documents.length === 0 ? (
              <div className="rounded-xl border border-dashed border-slate-300 p-10 text-center text-sm text-slate-400">
                Chưa có đề cương / học liệu nào.
              </div>
            ) : (
              documents.map((doc) => (
                <article
                  key={doc.id}
                  className="rounded-xl border border-slate-200 bg-white p-4 space-y-2"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <div className="flex items-center gap-2 text-xs">
                        <span className="rounded bg-slate-100 px-2 py-0.5 font-mono font-medium text-slate-700">
                          Lớp {doc.grade_level}
                        </span>
                        <span className="rounded bg-blue-50 px-2 py-0.5 text-blue-700 font-medium">
                          {doc.doc_type}
                        </span>
                        {doc.topic_name && (
                          <span className="text-slate-500">{doc.topic_name}</span>
                        )}
                      </div>
                      <h3 className="mt-1.5 text-sm font-semibold text-slate-900">{doc.title}</h3>
                    </div>
                    <button
                      type="button"
                      onClick={async () => {
                        await api.deleteDocument(doc.id);
                        setDocuments((prev) => prev.filter((item) => item.id !== doc.id));
                      }}
                      className="rounded p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                  {doc.extracted_text && (
                    <p className="text-xs leading-relaxed text-slate-600 whitespace-pre-line line-clamp-5">
                      {doc.extracted_text}
                    </p>
                  )}
                  {doc.storage_path && (
                    <a
                      href={fileProxyUrl(doc.storage_path) || "#"}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-block font-mono text-[11px] text-blue-600 hover:underline"
                    >
                      Xem tệp đính kèm
                    </a>
                  )}
                </article>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
}
