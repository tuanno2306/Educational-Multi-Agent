"use client";

import { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowDown,
  ArrowUp,
  Camera,
  FileText,
  FolderOpen,
  Lightbulb,
  LoaderCircle,
  Trash2,
} from "lucide-react";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ApiError, uploadStudentPaper, type PaperUploadHandle } from "@/lib/api";
import { registerNavigationGuard } from "@/lib/navigation-guard";

const MAX_FILES = 20;
const MAX_TOTAL_BYTES = 50 * 1024 * 1024;
const MAX_IMAGE_EDGE = 2200;
const JPEG_QUALITY = 0.85;
const DIRECT_IMAGE_MIMES = new Set(["image/jpeg", "image/jpg", "image/png", "image/webp"]);
const DIRECT_IMAGE_EXT = /\.(jpe?g|png|webp)$/i;

interface PaperItem {
  id: string;
  kind: "image" | "pdf";
  file: File;
  previewUrl: string | null;
}

type PreparedFileResult =
  | { ok: true; kind: "image" | "pdf"; file: File }
  | { ok: false; error: string };

interface PaperUploadProps {
  submissionId: string;
  onlineAnsweredCount: number;
  onClosed: () => void;
  onSubmitted: () => void;
}

function isPdfFile(file: File): boolean {
  return file.type === "application/pdf" || /\.pdf$/i.test(file.name);
}

function isDirectWebImage(file: File): boolean {
  if (file.type) return DIRECT_IMAGE_MIMES.has(file.type.toLowerCase());
  return DIRECT_IMAGE_EXT.test(file.name);
}

function toJpegName(name: string): string {
  const base = name.replace(/\.[^/.]+$/, "");
  return `${base || "anh"}.jpg`;
}

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1).replace(".", ",")} MB`;
}

function canvasToJpegBlob(canvas: HTMLCanvasElement): Promise<Blob | null> {
  return new Promise((resolve) => {
    canvas.toBlob((blob) => resolve(blob), "image/jpeg", JPEG_QUALITY);
  });
}

async function prepareFile(file: File): Promise<PreparedFileResult> {
  if (file.size === 0) {
    return { ok: false, error: `Tệp ${file.name} bị rỗng.` };
  }
  if (isPdfFile(file)) {
    return { ok: true, kind: "pdf", file };
  }

  const directImage = isDirectWebImage(file);
  if (typeof createImageBitmap !== "function") {
    if (directImage) return { ok: true, kind: "image", file };
    return { ok: false, error: `Không đọc được ảnh ${file.name}. Hãy chụp lại hoặc chọn ảnh JPG.` };
  }

  let bitmap: ImageBitmap | null = null;
  let canvas: HTMLCanvasElement | null = null;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    const longest = Math.max(bitmap.width, bitmap.height);
    const scale = longest > MAX_IMAGE_EDGE ? MAX_IMAGE_EDGE / longest : 1;
    const width = Math.max(1, Math.round(bitmap.width * scale));
    const height = Math.max(1, Math.round(bitmap.height * scale));

    canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      if (directImage) return { ok: true, kind: "image", file };
      return { ok: false, error: `Không đọc được ảnh ${file.name}. Hãy chụp lại hoặc chọn ảnh JPG.` };
    }
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, width, height);
    ctx.drawImage(bitmap, 0, 0, width, height);
    bitmap.close();
    bitmap = null;

    const blob = await canvasToJpegBlob(canvas);
    canvas.width = 0;
    canvas.height = 0;
    canvas = null;

    if (!blob) {
      if (directImage) return { ok: true, kind: "image", file };
      return { ok: false, error: `Không đọc được ảnh ${file.name}. Hãy chụp lại hoặc chọn ảnh JPG.` };
    }

    const converted = new File([blob], toJpegName(file.name), {
      type: "image/jpeg",
      lastModified: file.lastModified,
    });
    const chosen = !directImage || converted.size < file.size ? converted : file;
    return { ok: true, kind: "image", file: chosen };
  } catch {
    if (directImage) return { ok: true, kind: "image", file };
    return { ok: false, error: `Không đọc được ảnh ${file.name}. Hãy chụp lại hoặc chọn ảnh JPG.` };
  } finally {
    bitmap?.close();
    if (canvas) {
      canvas.width = 0;
      canvas.height = 0;
    }
  }
}

export function PaperUpload({ submissionId, onlineAnsweredCount, onClosed, onSubmitted }: PaperUploadProps) {
  const [items, setItems] = useState<PaperItem[]>([]);
  const [preparingCount, setPreparingCount] = useState(0);
  const [prepErrors, setPrepErrors] = useState<string[]>([]);
  const [confirming, setConfirming] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [progress, setProgress] = useState(0);
  const [submitError, setSubmitError] = useState("");
  const [submitted, setSubmitted] = useState(false);

  const cameraInputRef = useRef<HTMLInputElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const mountedRef = useRef(true);
  const objectUrlsRef = useRef<Set<string>>(new Set());
  const prepChainRef = useRef<Promise<void>>(Promise.resolve());
  const itemsRef = useRef<PaperItem[]>([]);
  const uploadHandleRef = useRef<PaperUploadHandle | null>(null);
  const uploadingRef = useRef(false);
  const nextIdRef = useRef(1);

  function syncItems(next: PaperItem[]) {
    itemsRef.current = next;
    setItems(next);
  }

  useEffect(() => {
    mountedRef.current = true;
    const urls = objectUrlsRef.current;
    return () => {
      mountedRef.current = false;
      uploadHandleRef.current?.abort();
      uploadHandleRef.current = null;
      for (const url of urls) URL.revokeObjectURL(url);
      urls.clear();
    };
  }, []);

  const hasUnsentWork = !submitted && (items.length > 0 || preparingCount > 0 || uploading);

  useEffect(() => {
    if (!hasUnsentWork) return;
    const message = uploading
      ? "Bài đang được gửi lên. Rời trang sẽ hủy việc nộp bài. Em vẫn muốn rời trang?"
      : "Em có tệp bài làm chưa nộp. Rời trang sẽ mất danh sách đã chọn. Em vẫn muốn rời trang?";
    const removeGuard = registerNavigationGuard(async () => window.confirm(message));
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => {
      removeGuard();
      window.removeEventListener("beforeunload", onBeforeUnload);
    };
  }, [hasUnsentWork, uploading]);

  const totalBytes = items.reduce((sum, item) => sum + item.file.size, 0);
  const overSize = totalBytes > MAX_TOTAL_BYTES;
  const overCount = items.length > MAX_FILES;
  const preparing = preparingCount > 0;

  function enqueueFiles(selected: File[]) {
    if (selected.length === 0 || uploadingRef.current) return;
    setSubmitError("");
    setPrepErrors([]);
    setPreparingCount((count) => count + selected.length);

    prepChainRef.current = prepChainRef.current.then(async () => {
      let overflowReported = false;
      for (const rawFile of selected) {
        if (!mountedRef.current) return;
        if (itemsRef.current.length >= MAX_FILES) {
          if (!overflowReported) {
            overflowReported = true;
            setPrepErrors((prev) => [
              ...prev,
              `Chỉ được chọn tối đa ${MAX_FILES} tệp (tối đa ${MAX_FILES} trang). Các tệp vượt quá chưa được thêm.`,
            ]);
          }
          setPreparingCount((count) => Math.max(0, count - 1));
          continue;
        }

        const prepared = await prepareFile(rawFile);
        if (!mountedRef.current) return;

        if (!prepared.ok) {
          setPrepErrors((prev) => [...prev, prepared.error]);
          setPreparingCount((count) => Math.max(0, count - 1));
          continue;
        }

        if (itemsRef.current.length >= MAX_FILES) {
          if (!overflowReported) {
            overflowReported = true;
            setPrepErrors((prev) => [
              ...prev,
              `Chỉ được chọn tối đa ${MAX_FILES} tệp (tối đa ${MAX_FILES} trang). Các tệp vượt quá chưa được thêm.`,
            ]);
          }
          setPreparingCount((count) => Math.max(0, count - 1));
          continue;
        }

        const previewUrl = prepared.kind === "image" ? URL.createObjectURL(prepared.file) : null;
        if (!mountedRef.current) {
          if (previewUrl) URL.revokeObjectURL(previewUrl);
          return;
        }
        if (previewUrl) objectUrlsRef.current.add(previewUrl);

        const nextItem: PaperItem = {
          id: `paper-${nextIdRef.current++}`,
          kind: prepared.kind,
          file: prepared.file,
          previewUrl,
        };
        syncItems([...itemsRef.current, nextItem]);
        setPreparingCount((count) => Math.max(0, count - 1));
      }
    });
  }

  function handleInputChange(event: React.ChangeEvent<HTMLInputElement>) {
    const selected = Array.from(event.currentTarget.files ?? []);
    event.currentTarget.value = "";
    enqueueFiles(selected);
  }

  function moveItem(index: number, delta: -1 | 1) {
    if (uploading) return;
    setSubmitError("");
    const current = itemsRef.current;
    const target = index + delta;
    if (target < 0 || target >= current.length) return;
    const copy = [...current];
    [copy[index], copy[target]] = [copy[target], copy[index]];
    syncItems(copy);
  }

  function removeItem(id: string) {
    if (uploading) return;
    setSubmitError("");
    const current = itemsRef.current;
    const target = current.find((item) => item.id === id);
    if (!target) return;
    if (target.previewUrl) {
      URL.revokeObjectURL(target.previewUrl);
      objectUrlsRef.current.delete(target.previewUrl);
    }
    syncItems(current.filter((item) => item.id !== id));
  }

  function openConfirm() {
    if (uploadingRef.current || preparing || items.length === 0 || overSize || overCount) return;
    setSubmitError("");
    setConfirming(true);
  }

  async function handleConfirmSubmit() {
    if (uploadingRef.current || preparing || items.length === 0 || overSize || overCount) return;
    uploadingRef.current = true;
    setUploading(true);
    setProgress(0);
    setSubmitError("");

    const handle = uploadStudentPaper(
      submissionId,
      items.map((item) => item.file),
      (pct) => {
        if (mountedRef.current) setProgress(pct);
      }
    );
    uploadHandleRef.current = handle;

    try {
      await handle.promise;
      if (!mountedRef.current) return;
      uploadHandleRef.current = null;
      uploadingRef.current = false;
      setSubmitted(true);
      setConfirming(false);
      setUploading(false);
      window.scrollTo(0, 0);
      onSubmitted();
    } catch (e) {
      if (!mountedRef.current) return;
      uploadHandleRef.current = null;
      uploadingRef.current = false;
      setUploading(false);
      if (e instanceof ApiError && (e.status === 409 || e.status === 404)) {
        setSubmitted(true);
        setConfirming(false);
        onClosed();
        return;
      }
      setSubmitError(
        e instanceof ApiError
          ? e.message
          : "Chưa nộp được bài. Danh sách tệp vẫn còn nguyên, em thử lại nhé."
      );
    }
  }

  const canSubmit = !preparing && !uploading && items.length > 0 && !overSize && !overCount;

  return (
    <section aria-label="Nộp bài giấy" className="space-y-4">
      <div className="space-y-2 rounded-2xl border border-blue-100 bg-blue-50/70 p-4 text-sm text-slate-700">
        <p className="flex items-center gap-2 font-semibold text-slate-900">
          <Lightbulb aria-hidden className="h-4 w-4 shrink-0 text-blue-600" />
          Mẹo chụp bài rõ nét
        </p>
        <ul className="ml-5 list-disc space-y-1">
          <li>Chụp nơi đủ sáng, tránh bóng tay hoặc bóng điện thoại che chữ.</li>
          <li>Đặt điện thoại thẳng từ trên xuống, không chụp nghiêng.</li>
          <li>Chụp đủ 4 góc trang giấy và sắp xếp đúng thứ tự từng trang.</li>
        </ul>
      </div>

      <input
        ref={cameraInputRef}
        type="file"
        accept="image/*"
        capture="environment"
        onChange={handleInputChange}
        className="hidden"
      />
      <input
        ref={fileInputRef}
        type="file"
        accept="image/*,application/pdf"
        multiple
        onChange={handleInputChange}
        className="hidden"
      />

      <div className="grid grid-cols-2 gap-3">
        <button
          type="button"
          disabled={uploading || items.length >= MAX_FILES}
          onClick={() => cameraInputRef.current?.click()}
          className="inline-flex min-h-12 items-center justify-center gap-2 rounded-xl border border-blue-300 bg-blue-50 px-3 text-base font-semibold text-blue-800 hover:bg-blue-100 disabled:opacity-50"
        >
          <Camera aria-hidden className="h-5 w-5 shrink-0" />
          <span>Chụp ảnh</span>
        </button>
        <button
          type="button"
          disabled={uploading || items.length >= MAX_FILES}
          onClick={() => fileInputRef.current?.click()}
          className="inline-flex min-h-12 items-center justify-center gap-2 rounded-xl border border-slate-300 bg-white px-3 text-base font-semibold text-slate-800 hover:bg-slate-50 disabled:opacity-50"
        >
          <FolderOpen aria-hidden className="h-5 w-5 shrink-0" />
          <span>Chọn tệp</span>
        </button>
      </div>

      {preparing && (
        <p role="status" className="flex items-center gap-2 rounded-xl bg-slate-50 px-4 py-3 text-sm font-medium text-slate-700">
          <LoaderCircle aria-hidden className="h-5 w-5 shrink-0 animate-spin text-blue-600" />
          Đang chuẩn bị ảnh…
        </p>
      )}

      {prepErrors.length > 0 && (
        <div role="alert" className="space-y-1 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {prepErrors.map((msg, idx) => (
            <p key={idx} className="flex items-start gap-2">
              <AlertCircle aria-hidden className="mt-0.5 h-4 w-4 shrink-0" />
              <span className="min-w-0 break-words">{msg}</span>
            </p>
          ))}
        </div>
      )}

      {overCount && (
        <p role="alert" className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          Chỉ được nộp tối đa {MAX_FILES} tệp (20 trang). Em hãy xóa bớt tệp trước khi nộp.
        </p>
      )}
      {overSize && (
        <p role="alert" className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          Tổng dung lượng hiện tại là {formatFileSize(totalBytes)}, vượt quá giới hạn 50 MB. Em hãy xóa bớt tệp trước khi nộp.
        </p>
      )}
      {submitError && !confirming && (
        <p role="alert" className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {submitError}
        </p>
      )}

      <div className="space-y-3 rounded-2xl border border-slate-200 bg-white p-4">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-base font-semibold text-slate-900">
            Danh sách tệp ({items.length}/{MAX_FILES})
          </h2>
          <p className={`text-sm ${overSize ? "font-semibold text-rose-700" : "text-slate-600"}`}>
            Tổng: {formatFileSize(totalBytes)} / 50 MB
          </p>
        </div>

        {items.length === 0 ? (
          <p className="rounded-xl bg-slate-50 px-4 py-6 text-center text-sm text-slate-600">
            Chưa có ảnh hoặc tệp PDF nào. Em bấm “Chụp ảnh” hoặc “Chọn tệp” ở trên nhé.
          </p>
        ) : (
          <ol className="space-y-3">
            {items.map((item, index) => (
              <li
                key={item.id}
                className="flex items-start gap-3 rounded-xl border border-slate-200 bg-slate-50/50 p-3"
              >
                {item.kind === "image" && item.previewUrl ? (
                  <img
                    src={item.previewUrl}
                    alt={`Xem trước trang ${index + 1}: ${item.file.name}`}
                    className="h-24 w-20 shrink-0 rounded-lg border border-slate-200 bg-white object-cover"
                  />
                ) : (
                  <div className="flex h-24 w-20 shrink-0 flex-col items-center justify-center gap-1 rounded-lg border border-slate-200 bg-white text-rose-600">
                    <FileText aria-hidden className="h-7 w-7" />
                    <span className="text-xs font-semibold">PDF</span>
                  </div>
                )}

                <div className="min-w-0 flex-1 space-y-2">
                  <div className="space-y-0.5">
                    <p className="text-sm font-semibold text-slate-900">Trang {index + 1}</p>
                    <p className="truncate text-sm text-slate-700" title={item.file.name}>
                      {item.file.name}
                    </p>
                    <p className="text-xs text-slate-500">{formatFileSize(item.file.size)}</p>
                  </div>

                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      disabled={uploading || index === 0}
                      onClick={() => moveItem(index, -1)}
                      aria-label={`Đưa trang ${index + 1} lên`}
                      className="inline-flex h-11 w-11 items-center justify-center rounded-lg border border-slate-300 bg-white text-slate-700 hover:bg-slate-100 disabled:opacity-40"
                    >
                      <ArrowUp aria-hidden className="h-5 w-5" />
                    </button>
                    <button
                      type="button"
                      disabled={uploading || index === items.length - 1}
                      onClick={() => moveItem(index, 1)}
                      aria-label={`Đưa trang ${index + 1} xuống`}
                      className="inline-flex h-11 w-11 items-center justify-center rounded-lg border border-slate-300 bg-white text-slate-700 hover:bg-slate-100 disabled:opacity-40"
                    >
                      <ArrowDown aria-hidden className="h-5 w-5" />
                    </button>
                    <button
                      type="button"
                      disabled={uploading}
                      onClick={() => removeItem(item.id)}
                      aria-label={`Xóa trang ${index + 1}`}
                      className="inline-flex h-11 w-11 items-center justify-center rounded-lg border border-rose-200 bg-white text-rose-700 hover:bg-rose-50 disabled:opacity-40"
                    >
                      <Trash2 aria-hidden className="h-5 w-5" />
                    </button>
                  </div>
                </div>
              </li>
            ))}
          </ol>
        )}
      </div>

      {uploading && (
        <div className="space-y-1.5 rounded-xl border border-blue-200 bg-blue-50 px-4 py-3">
          <div className="flex items-center justify-between text-sm font-medium text-blue-900">
            <span>{progress < 100 ? "Đang gửi bài…" : "Đang hoàn tất bài nộp…"}</span>
            <span>{progress}%</span>
          </div>
          <div
            role="progressbar"
            aria-label="Tiến độ gửi bài"
            aria-valuenow={progress}
            aria-valuemin={0}
            aria-valuemax={100}
            className="h-2.5 w-full overflow-hidden rounded-full bg-blue-200"
          >
            <div
              className="h-full rounded-full bg-blue-600 transition-[width] duration-150"
              style={{ width: `${progress}%` }}
            />
          </div>
        </div>
      )}

      <button
        type="button"
        disabled={!canSubmit}
        onClick={openConfirm}
        className="min-h-14 w-full rounded-2xl bg-blue-600 px-6 text-lg font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
      >
        {uploading ? `Đang gửi… ${progress}%` : preparing ? "Đang chuẩn bị ảnh…" : "Nộp bài"}
      </button>

      {confirming && (
        <ConfirmDialog
          title="Nộp bài giấy?"
          confirmLabel="Nộp bài"
          busyLabel="Đang nộp…"
          cancelLabel="Xem lại"
          busy={uploading}
          error={submitError}
          onConfirm={handleConfirmSubmit}
          onCancel={() => setConfirming(false)}
        >
          <p>
            Em sắp nộp <strong>{items.length} tệp</strong> ({formatFileSize(totalBytes)}) theo đúng thứ tự trang đã chọn.
          </p>
          {onlineAnsweredCount > 0 && (
            <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900">
              Phần em đã gõ trên máy sẽ không được chấm.
            </p>
          )}
          <p>Nộp rồi thì không sửa được nữa.</p>
          {uploading && (
            <div className="space-y-1 pt-1">
              <div className="flex items-center justify-between text-sm font-medium text-slate-700">
                <span>{progress < 100 ? "Đang gửi bài…" : "Đang hoàn tất…"}</span>
                <span>{progress}%</span>
              </div>
              <div
                role="progressbar"
                aria-label="Tiến độ gửi bài"
                aria-valuenow={progress}
                aria-valuemin={0}
                aria-valuemax={100}
                className="h-2 w-full overflow-hidden rounded-full bg-slate-200"
              >
                <div
                  className="h-full rounded-full bg-blue-600 transition-[width] duration-150"
                  style={{ width: `${progress}%` }}
                />
              </div>
            </div>
          )}
        </ConfirmDialog>
      )}
    </section>
  );
}
