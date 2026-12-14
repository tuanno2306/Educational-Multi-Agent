"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { BookOpen, FileText, Trash2, Upload, X } from "lucide-react";
import { API_BASE, api, fileProxyUrl } from "@/lib/api";
import { registerNavigationGuard } from "@/lib/navigation-guard";
import type { DocumentItem } from "@/lib/types";

const inputClass = "w-full rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-800 outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-100";
const labelClass = "mb-1.5 block text-xs font-semibold text-slate-600";
const acceptedFiles = ".pdf,application/pdf";
const documentTypes: Record<string, string> = { syllabus: "Đề cương", textbook: "Sách giáo khoa", lesson_plan: "Kế hoạch bài dạy" };
type MaterialJob = { id: string; status: string; message: string; title: string };
const activeJob = (job: MaterialJob) => ["pending", "indexing", "cleanup_failed"].includes(job.status);

async function jobRequest(path: string, options?: RequestInit) {
  const response = await fetch(`${API_BASE}/api/material-jobs${path}`, options);
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Không xử lý được học liệu");
  return result;
}

export default function MaterialsPage() {
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [documentFile, setDocumentFile] = useState<File | null>(null);
  const [documentTitle, setDocumentTitle] = useState("");
  const [documentType, setDocumentType] = useState("textbook");
  const [documentGrade, setDocumentGrade] = useState(5);
  const [documentTopic, setDocumentTopic] = useState("");
  const [documentText, setDocumentText] = useState("");
  const [jobs, setJobs] = useState<MaterialJob[]>([]);
  const jobsRef = useRef<MaterialJob[]>([]);
  const startingJob = useRef<Promise<string> | null>(null);
  jobsRef.current = jobs;

  const load = useCallback(async () => {
    try { const result = await api.listDocuments(); setDocuments(result.items); }
    catch (e) { setError(e instanceof Error ? e.message : "Không tải được học liệu"); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!documents.some((doc) => doc.index_status === "pending" || doc.index_status === "indexing")) return;
    const timer = window.setInterval(load, 3000);
    return () => window.clearInterval(timer);
  }, [documents, load]);
  useEffect(() => {
    if (!jobs.some(activeJob)) return;
    const timer = window.setInterval(async () => {
      try {
        const updates = await Promise.all(jobs.filter(activeJob).map(async (job) => ({ ...job, ...(await jobRequest(`/${job.id}`)) })));
        setJobs((current) => current.map((job) => updates.find((update) => update.id === job.id) || job));
        if (updates.some((job) => job.status === "ready")) await load();
      } catch (e) { setError(e instanceof Error ? e.message : "Không tải được trạng thái xử lý"); }
    }, 3000);
    return () => window.clearInterval(timer);
  }, [jobs, load]);
  useEffect(() => {
    if (!saving && !jobs.some(activeJob)) return;
    const removeGuard = registerNavigationGuard(async () => {
      if (!window.confirm("Học liệu đang tải hoặc xử lý. Chuyển trang sẽ hủy và xóa học liệu chưa hoàn tất. Tiếp tục?")) return false;
      setNotice("Đang hủy và dọn dữ liệu tạm, vui lòng chờ…");
      try {
        const starting = startingJob.current;
        const startingId = starting ? await starting : null;
        const ids = new Set(jobsRef.current.filter(activeJob).map((job) => job.id));
        if (startingId) ids.add(startingId);
        await Promise.all([...ids].map((id) => jobRequest(`/${id}/cancel`, { method: "POST" })));
        for (const id of ids) {
          for (;;) {
            const status = await jobRequest(`/${id}`);
            if (status.status === "cleanup_failed") throw new Error(status.message);
            if (["cancelled", "failed", "ready"].includes(status.status)) break;
            await new Promise((resolve) => window.setTimeout(resolve, 1000));
          }
        }
        return true;
      } catch (e) { setError(e instanceof Error ? e.message : "Không thể hủy học liệu"); setNotice(""); return false; }
    });
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    const pageHide = () => { for (const job of jobsRef.current.filter(activeJob)) navigator.sendBeacon(`${API_BASE}/api/material-jobs/${job.id}/cancel`); };
    window.addEventListener("beforeunload", beforeUnload);
    window.addEventListener("pagehide", pageHide);
    return () => { removeGuard(); window.removeEventListener("beforeunload", beforeUnload); window.removeEventListener("pagehide", pageHide); };
  }, [saving, jobs]);

  async function saveDocument(event: React.FormEvent) {
    event.preventDefault();
    if (!documentFile) {
      setError("Chọn tệp PDF cho học liệu.");
      return;
    }
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const form = new FormData();
      form.append("file", documentFile);
      form.append("title", documentTitle.trim());
      form.append("doc_type", documentType);
      form.append("grade_level", String(documentGrade));
      form.append("topic_name", documentTopic.trim());
      form.append("extracted_text", documentText.trim());
      const promise = jobRequest("", { method: "POST", body: form }).then((result) => result.id as string);
      startingJob.current = promise;
      const id = await promise;
      setJobs((prev) => [...prev, { id, title: documentTitle.trim(), status: "pending", message: "Đang chờ xử lý" }]);
      setDocumentFile(null);
      setDocumentTitle("");
      setDocumentTopic("");
      setDocumentText("");
      setNotice("Đã nhận học liệu. Hệ thống đang xử lý để có thể sử dụng khi đánh giá.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không lưu được học liệu");
    } finally {
      startingJob.current = null;
      setSaving(false);
    }
  }

  async function removeDocument(id: string) {
    setError("");
    try { await api.deleteDocument(id); setDocuments((items) => items.filter((item) => item.id !== id)); }
    catch (e) { setError(e instanceof Error ? e.message : "Không xóa được học liệu"); await load(); }
  }

  async function retryDocument(id: string) {
    setError("");
    try { await api.retryDocumentIndex(id); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : "Không thể xử lý lại học liệu"); }
  }

  return (
    <div className="mx-auto max-w-[1440px] space-y-6 px-6 py-7">
      <header className="border-b border-slate-200 pb-6">
        <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Đề cương & Học liệu</h1>
        <p className="mt-1.5 text-sm text-slate-500">Quản lý học liệu dùng để đánh giá bài làm và hỗ trợ giảng dạy.</p>
      </header>
      {error && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">{error}</div>}
      {notice && <div role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-700">{notice}</div>}
      {jobs.filter((job) => job.status !== "ready" && job.status !== "cancelled").map((job) => <div key={job.id} role="status" className="rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-sm"><strong>{job.title}</strong><p className={job.status === "failed" || job.status === "cleanup_failed" ? "text-rose-700" : "text-slate-600"}>{job.message}</p></div>)}
        <div className="grid items-start gap-6 xl:grid-cols-12">
          <form
            onSubmit={saveDocument}
            className="space-y-5 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm xl:col-span-5"
          >
            <div>
              <h2 className="flex items-center gap-2 text-base font-semibold text-slate-900">
                <BookOpen className="h-4 w-4 text-blue-600" /> Thêm học liệu
              </h2>
              <p className="mt-1 text-xs text-slate-500">
                Tải PDF; hệ thống sẽ tự xử lý từng trang để tìm kiếm cả chữ và hình.
              </p>
            </div>
            <FilePicker
              file={documentFile}
              onChange={(file) => {
                setDocumentFile(file);
                if (file && !documentTitle.trim())
                  setDocumentTitle(file.name.replace(/\.[^.]+$/, ""));
              }}
            />
            <div>
              <label className={labelClass} htmlFor="document-title">
                Tên tài liệu
              </label>
              <input
                id="document-title"
                className={inputClass}
                required
                value={documentTitle}
                onChange={(e) => setDocumentTitle(e.target.value)}
                placeholder="Ví dụ: Toán 5 · Tập 1"
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className={labelClass} htmlFor="document-type">
                  Loại tài liệu
                </label>
                <select
                  id="document-type"
                  className={inputClass}
                  value={documentType}
                  onChange={(e) => setDocumentType(e.target.value)}
                >
                  {Object.entries(documentTypes).map(([value, name]) => (
                    <option key={value} value={value}>
                      {name}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className={labelClass} htmlFor="document-grade">
                  Khối lớp
                </label>
                <input
                  id="document-grade"
                  className={inputClass}
                  type="number"
                  min={1}
                  max={12}
                  required
                  value={documentGrade}
                  onChange={(e) => setDocumentGrade(Number(e.target.value))}
                />
              </div>
            </div>
            <div>
              <label className={labelClass} htmlFor="document-topic">
                Chủ đề{" "}
                <span className="font-normal text-slate-400">· tùy chọn</span>
              </label>
              <input
                id="document-topic"
                className={inputClass}
                value={documentTopic}
                onChange={(e) => setDocumentTopic(e.target.value)}
              />
            </div>
            <div>
              <label className={labelClass} htmlFor="document-text">
                Nội dung hoặc ghi chú{" "}
                <span className="font-normal text-slate-400">
                  · tùy chọn
                </span>
              </label>
              <textarea
                id="document-text"
                className={inputClass}
                rows={5}
                value={documentText}
                onChange={(e) => setDocumentText(e.target.value)}
                placeholder="Nhập nội dung hoặc ghi chú cho học liệu"
              />
            </div>
            <button
              disabled={saving}
              type="submit"
              className="w-full rounded-lg bg-blue-600 px-4 py-3 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
            >
              {saving ? "Đang tải lên..." : "Lưu và xử lý học liệu"}
            </button>
          </form>
          <section className="space-y-3 xl:col-span-7">
            <ListHeading title="Học liệu" count={documents.length} />
            <Empty
              loading={loading}
              count={documents.length}
              label="Chưa có học liệu nào."
            />
            {documents.map((doc) => (
              <article
                key={doc.id}
                className="space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm"
              >
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <div className="mb-2 flex flex-wrap gap-2 text-xs">
                      <Badge>Lớp {doc.grade_level}</Badge>
                      <Badge>
                        {documentTypes[doc.doc_type] || doc.doc_type}
                      </Badge>
                      {doc.topic_name && <Badge>{doc.topic_name}</Badge>}
                    </div>
                    <h3 className="font-semibold text-slate-900">
                      {doc.title}
                    </h3>
                  </div>
                  <button
                    type="button"
                    aria-label="Xóa học liệu"
                    onClick={() => removeDocument(doc.id)}
                    className="text-slate-400 hover:text-rose-600"
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>
                {doc.extracted_text && (
                  <p className="line-clamp-4 whitespace-pre-line text-sm text-slate-600">
                    {doc.extracted_text}
                  </p>
                )}
                <div className="rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-600" role="status">
                  {doc.index_status === "ready" ? `Sẵn sàng sử dụng · ${doc.chunk_count ?? 0} mục tìm kiếm` : doc.index_status === "failed" ? "Xử lý thất bại" : doc.index_status === "pending" ? "Đang chờ xử lý…" : doc.index_status === "indexing" ? "Đang xử lý học liệu…" : "Chưa được xử lý"}
                  {doc.index_error && <p className={`mt-1 whitespace-pre-line ${doc.index_status === "failed" ? "text-amber-700" : "text-slate-600"}`}>{doc.index_error}</p>}
                  {doc.index_status === "failed" && <button type="button" onClick={() => retryDocument(doc.id)} className="mt-2 font-medium text-blue-700 underline">Thử xử lý lại</button>}
                </div>
                {doc.storage_path && (
                  <Attachment path={doc.storage_path} name="Mở tệp học liệu" />
                )}
              </article>
            ))}
          </section>
        </div>
    </div>
  );
}

function FilePicker({
  file,
  onChange,
}: {
  file: File | null;
  onChange: (file: File | null) => void;
}) {
  const [preview, setPreview] = useState<string | null>(null);
  useEffect(() => {
    if (!file || !file.type.startsWith("image/")) {
      setPreview(null);
      return;
    }
    const url = URL.createObjectURL(file);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);
  return (
    <div>
      <span className={labelClass}>Tệp PDF *</span>
      {file ? (
        <div className="flex items-center justify-between gap-3 rounded-xl border border-blue-200 bg-blue-50/50 px-4 py-3">
          <span className="flex min-w-0 items-center gap-2 text-sm text-blue-800">
            <FileText className="h-4 w-4 shrink-0" />
            <span className="truncate">{file.name}</span>
          </span>
          <button
            type="button"
            aria-label="Bỏ tệp"
            onClick={() => onChange(null)}
          >
            <X className="h-4 w-4 text-slate-500" />
          </button>
        </div>
      ) : (
        <label className="flex cursor-pointer items-center gap-3 rounded-xl border border-dashed border-slate-300 bg-slate-50 px-4 py-4 hover:border-blue-400 hover:bg-blue-50/40">
          <span className="rounded-lg bg-white p-2 text-blue-600 shadow-sm">
            <Upload className="h-4 w-4" />
          </span>
          <span>
            <span className="block text-sm font-medium text-slate-700">
              Chọn tệp
            </span>
            <span className="text-xs text-slate-500">
              PDF · tối đa 50 MB
            </span>
          </span>
          <input
            type="file"
            accept={acceptedFiles}
            className="hidden"
            onChange={(e) => {
              onChange(e.target.files?.[0] || null);
              e.target.value = "";
            }}
          />
        </label>
      )}
      {preview && (
        <img src={preview} alt="Xem trước tệp ảnh" className="mt-3 max-h-52 rounded-lg border border-slate-200 object-contain" />
      )}
    </div>
  );
}

function Attachment({
  path,
  name,
  image = false,
}: {
  path: string;
  name: string;
  image?: boolean;
}) {
  const url = fileProxyUrl(path) || "#";
  return (
    <div className="space-y-2">
      {image && (
        <img
          src={url}
          alt={name}
          className="max-h-56 rounded-lg border border-slate-200 object-contain"
        />
      )}
      <a
        href={url}
        target="_blank"
        rel="noreferrer"
        className="inline-flex items-center gap-1.5 text-xs font-medium text-blue-700 hover:underline"
      >
        <FileText className="h-3.5 w-3.5" />
        {name}
      </a>
    </div>
  );
}
function Badge({ children }: { children: React.ReactNode }) {
  return (
    <span className="rounded-md bg-slate-100 px-2 py-1 font-medium text-slate-600">
      {children}
    </span>
  );
}
function ListHeading({ title, count }: { title: string; count: number }) {
  return (
    <div className="flex items-center justify-between px-1">
      <h2 className="text-sm font-semibold text-slate-800">{title}</h2>
      <span className="text-xs text-slate-400">{count} mục</span>
    </div>
  );
}
function Empty({
  loading,
  count,
  label,
}: {
  loading: boolean;
  count: number;
  label: string;
}) {
  return loading || !count ? (
    <div className="rounded-2xl border border-dashed border-slate-300 bg-white px-6 py-12 text-center text-sm text-slate-400">
      {loading ? "Đang tải..." : label}
    </div>
  ) : null;
}
