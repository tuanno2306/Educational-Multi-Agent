"use client";

import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AlertTriangle, Check, Copy, Printer } from "lucide-react";

export interface TemporaryPasswordEntry {
  full_name: string;
  username: string;
  temporary_password: string;
}

interface TemporaryPasswordsProps {
  title: string;
  subtitle?: string;
  entries: TemporaryPasswordEntry[];
  onClose: () => void;
}

function formatClipboardText(entries: TemporaryPasswordEntry[]): string {
  if (entries.length === 1) {
    const item = entries[0];
    return `Họ tên: ${item.full_name}\nTên đăng nhập: ${item.username}\nMật khẩu tạm: ${item.temporary_password}`;
  }
  const header = "Họ tên\tTên đăng nhập\tMật khẩu tạm";
  const rows = entries.map(
    (item) => `${item.full_name}\t${item.username}\t${item.temporary_password}`
  );
  return [header, ...rows].join("\n");
}

export function TemporaryPasswords({
  title,
  subtitle,
  entries,
  onClose,
}: TemporaryPasswordsProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState("");
  const [mounted, setMounted] = useState(false);

  useEffect(() => {
    setMounted(true);
    const previousFocus = document.activeElement as HTMLElement | null;
    const frame = window.requestAnimationFrame(() => {
      dialogRef.current?.focus();
    });
    return () => {
      window.cancelAnimationFrame(frame);
      previousFocus?.focus?.();
    };
  }, []);

  useEffect(() => {
    if (entries.length === 0) return;
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => {
      window.removeEventListener("beforeunload", handleBeforeUnload);
    };
  }, [entries.length]);

  async function handleCopy() {
    setCopyError("");
    try {
      await navigator.clipboard.writeText(formatClipboardText(entries));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2500);
    } catch {
      setCopyError("Không thể sao chép tự động. Hãy bôi đen để chép hoặc dùng nút In.");
    }
  }

  function handlePrint() {
    window.print();
  }

  if (!mounted || entries.length === 0) return null;

  const content = (
    <div
      data-temp-passwords-dialog="true"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4 backdrop-blur-[1px] print:static print:inset-auto print:block print:bg-white print:p-0"
    >
      <style>{`@media print { body > :not([data-temp-passwords-dialog]) { display: none !important; } }`}</style>

      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className="flex max-h-[90vh] w-full max-w-2xl flex-col rounded-2xl border border-slate-200 bg-white shadow-xl outline-none print:block print:max-h-none print:max-w-none print:rounded-none print:border-0 print:shadow-none"
      >
        {/* Header (ẩn khi in) */}
        <div className="border-b border-slate-200 px-5 py-4 print:hidden">
          <h2 id={titleId} className="text-base font-semibold text-slate-900">
            {title}
          </h2>
          {subtitle && <p className="mt-0.5 text-xs text-slate-500">{subtitle}</p>}
        </div>

        {/* Cảnh báo mật khẩu chỉ hiện một lần (ẩn khi in) */}
        <div className="px-5 pt-4 print:hidden">
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-3 text-xs text-amber-900"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
            <div className="space-y-0.5">
              <p className="font-semibold">Mật khẩu chỉ hiện một lần</p>
              <p className="text-amber-800">
                Hệ thống không lưu mật khẩu gốc và không thể xem lại sau khi đóng hộp thoại này.
                Hãy sao chép hoặc in trước khi bấm &ldquo;Tôi đã lưu&rdquo;.
              </p>
            </div>
          </div>
          {copyError && (
            <p role="alert" className="mt-2 text-xs text-rose-600">
              {copyError}
            </p>
          )}
        </div>

        {/* Danh sách phiếu tài khoản (phần duy nhất xuất hiện khi in) */}
        <div className="flex-1 overflow-y-auto px-5 py-4 print:overflow-visible print:p-0">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 print:grid-cols-2 print:gap-4">
            {entries.map((item) => (
              <div
                key={item.username}
                className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 print:break-inside-avoid print:rounded-lg print:border-2 print:border-dashed print:border-slate-400 print:bg-white print:p-5"
              >
                {subtitle && (
                  <p className="text-[11px] font-medium uppercase tracking-wide text-slate-400 print:text-slate-500">
                    {subtitle}
                  </p>
                )}
                <p className="mt-0.5 text-sm font-semibold text-slate-900 print:text-base">
                  {item.full_name}
                </p>
                <dl className="mt-2.5 space-y-1.5 text-xs print:mt-3 print:space-y-2 print:text-sm">
                  <div className="flex items-baseline justify-between gap-2">
                    <dt className="text-slate-500">Tên đăng nhập:</dt>
                    <dd className="font-mono font-semibold text-slate-900 select-all">
                      {item.username}
                    </dd>
                  </div>
                  <div className="flex items-baseline justify-between gap-2">
                    <dt className="text-slate-500">Mật khẩu tạm:</dt>
                    <dd className="rounded bg-white px-2 py-0.5 font-mono font-semibold tracking-wider text-blue-700 ring-1 ring-slate-200 select-all print:bg-transparent print:px-0 print:text-slate-900 print:ring-0">
                      {item.temporary_password}
                    </dd>
                  </div>
                </dl>
                <p className="mt-2.5 hidden text-[11px] text-slate-500 print:block">
                  Đổi mật khẩu ngay sau lần đăng nhập đầu tiên.
                </p>
              </div>
            ))}
          </div>
        </div>

        {/* Footer actions (ẩn khi in) */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 px-5 py-3.5 print:hidden">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleCopy}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 transition"
            >
              {copied ? (
                <>
                  <Check className="h-3.5 w-3.5 text-emerald-600" />
                  Đã sao chép
                </>
              ) : (
                <>
                  <Copy className="h-3.5 w-3.5" />
                  Sao chép
                </>
              )}
            </button>
            <button
              type="button"
              onClick={handlePrint}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 transition"
            >
              <Printer className="h-3.5 w-3.5" />
              In
            </button>
          </div>

          <button
            type="button"
            onClick={onClose}
            className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-700 transition"
          >
            Tôi đã lưu
          </button>
        </div>
      </div>
    </div>
  );

  return createPortal(content, document.body);
}
