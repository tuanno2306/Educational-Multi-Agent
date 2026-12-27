"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api, ApiError } from "./api";
import { registerNavigationGuard } from "./navigation-guard";
import type { StudentAnswers } from "./types";

const TYPING_PAUSE_MS = 1500;
const RETRY_DELAYS_MS = [3000, 6000, 12000, 30000];
const LEAVE_TIMEOUT_MS = 5000;
/** Trình duyệt từ chối request `keepalive` có body lớn hơn 64 KB. */
const KEEPALIVE_MAX_CHARS = 15000;

export type DraftStatus =
  | { kind: "idle" | "pending" | "saving" }
  | { kind: "saved"; at: number }
  | { kind: "retrying" }
  | { kind: "blocked"; message: string };

export interface LocalDraft {
  answers: StudentAnswers;
  at: number;
}

const draftKey = (userId: string, submissionId: string) => `eduagent:draft:${userId}:${submissionId}`;

/** Bản nháp còn trong máy nghĩa là lần lưu gần nhất chưa tới được máy chủ. */
export function readLocalDraft(userId: string, submissionId: string, validIds: string[]): LocalDraft | null {
  try {
    const raw = JSON.parse(localStorage.getItem(draftKey(userId, submissionId)) ?? "null");
    if (!raw || typeof raw.at !== "number" || typeof raw.answers !== "object" || raw.answers === null) return null;
    const answers: StudentAnswers = {};
    for (const id of validIds) if (typeof raw.answers[id] === "string") answers[id] = raw.answers[id];
    return { answers, at: raw.at };
  } catch {
    return null;
  }
}

export function clearLocalDraft(userId: string, submissionId: string) {
  try {
    localStorage.removeItem(draftKey(userId, submissionId));
  } catch {
    // Trình duyệt chặn lưu trữ: không có gì để xóa.
  }
}

/** Lưu nháp TUẦN TỰ: mỗi lúc chỉ có một request, nên bản cũ không thể ghi đè bản mới. */
class DraftSaver {
  private revision = 0;
  private savedRevision = 0;
  private inFlight: Promise<void> | null = null;
  private timer: number | undefined;
  private attempt = 0;
  private closed = false;
  private submitting = false;
  private mounted = false;
  onStatus: (status: DraftStatus) => void = () => undefined;
  onClosed: () => void = () => undefined;

  constructor(private submissionId: string, private userId: string, public answers: StudentAnswers) {}

  get dirty() {
    return !this.closed && this.revision !== this.savedRevision;
  }

  mount() {
    this.mounted = true;
    if (this.dirty) this.schedule(0);
  }

  unmount() {
    this.mounted = false;
    window.clearTimeout(this.timer);
    if (!this.submitting) void this.flush(true);
  }

  change(answers: StudentAnswers) {
    this.answers = answers;
    this.revision += 1;
    try {
      localStorage.setItem(draftKey(this.userId, this.submissionId), JSON.stringify({ answers, at: Date.now() }));
    } catch {
      // Hết chỗ hoặc bị chặn: vẫn còn bản đang gửi lên máy chủ.
    }
    this.report({ kind: "pending" });
    this.schedule(TYPING_PAUSE_MS);
  }

  /** Lưu ngay mọi thay đổi; trả về true khi máy chủ đã có bản mới nhất. */
  async flush(leaving = false): Promise<boolean> {
    window.clearTimeout(this.timer);
    while (this.inFlight) await this.inFlight;
    if (this.dirty && !this.submitting) {
      this.inFlight = this.send(leaving).finally(() => { this.inFlight = null; });
      await this.inFlight;
    }
    return !this.dirty;
  }

  /** Dừng tự lưu và chờ request đang chạy xong, để không có bản nháp nào đến sau lúc nộp. */
  async beginSubmit() {
    this.submitting = true;
    window.clearTimeout(this.timer);
    while (this.inFlight) await this.inFlight;
  }

  submitFailed() {
    this.submitting = false;
    if (this.dirty) this.schedule(0);
  }

  close() {
    this.closed = true;
    window.clearTimeout(this.timer);
    clearLocalDraft(this.userId, this.submissionId);
  }

  private report(status: DraftStatus) {
    if (this.mounted) this.onStatus(status);
  }

  private schedule(delay: number) {
    window.clearTimeout(this.timer);
    if (!this.mounted || this.closed || this.submitting) return;
    this.timer = window.setTimeout(() => void this.flush(), delay);
  }

  private async send(leaving: boolean) {
    const { answers, revision } = this;
    this.report({ kind: "saving" });
    try {
      const keepalive = leaving && JSON.stringify(answers).length < KEEPALIVE_MAX_CHARS;
      await api.saveStudentAnswers(this.submissionId, answers, { keepalive });
    } catch (e) {
      this.handleError(e);
      return;
    }
    this.attempt = 0;
    this.savedRevision = revision;
    if (this.dirty) {
      this.report({ kind: "pending" });
      this.schedule(TYPING_PAUSE_MS);
    } else {
      clearLocalDraft(this.userId, this.submissionId);
      this.report({ kind: "saved", at: Date.now() });
    }
  }

  private handleError(error: unknown) {
    const status = error instanceof ApiError ? error.status : 0;
    if (status === 409 || status === 404) {
      // Đã nộp ở máy khác hoặc bài bị thu hồi: gửi lại cũng vô ích.
      this.closed = true;
      if (this.mounted) this.onClosed();
    } else if (status >= 400 && status < 500 && status !== 408 && status !== 429) {
      this.report({ kind: "blocked", message: error instanceof Error ? error.message : "" });
    } else {
      this.report({ kind: "retrying" });
      this.schedule(RETRY_DELAYS_MS[Math.min(this.attempt++, RETRY_DELAYS_MS.length - 1)]);
    }
  }
}

interface UseDraftOptions {
  submissionId: string;
  userId: string;
  savedAnswers: StudentAnswers;
  /** Bản trong máy mà học sinh chọn dùng tiếp; sẽ được gửi lên ngay. */
  restored: StudentAnswers | null;
  onClosed: () => void;
}

export function useDraft({ submissionId, userId, savedAnswers, restored, onClosed }: UseDraftOptions) {
  // Mỗi lần mở bài dựng lại component bằng `key`, nên chỉ cần tạo bộ lưu một lần.
  const [saver] = useState(() => new DraftSaver(submissionId, userId, savedAnswers));
  const [answers, setAnswers] = useState(restored ?? savedAnswers);
  const [status, setStatus] = useState<DraftStatus>({ kind: "idle" });

  useEffect(() => {
    saver.onStatus = setStatus;
    saver.onClosed = onClosed;
  }, [saver, onClosed]);

  useEffect(() => {
    if (restored && saver.answers !== restored) saver.change(restored);
    saver.mount();
    const onOnline = () => void saver.flush();
    const onVisibility = () => { if (document.visibilityState === "hidden") void saver.flush(true); };
    const onBeforeUnload = (event: BeforeUnloadEvent) => { 
      if (!saver.dirty) return;
      event.preventDefault();
      event.returnValue = ""; // Trình duyệt cũ chỉ hỏi lại khi có giá trị này.
    };
    window.addEventListener("online", onOnline);
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("beforeunload", onBeforeUnload);
    const unregister = registerNavigationGuard(async () => {
      if (!saver.dirty) return true;
      const timeout = new Promise<boolean>((resolve) => window.setTimeout(() => resolve(false), LEAVE_TIMEOUT_MS));
      return (await Promise.race([saver.flush(), timeout]))
        || window.confirm("Bài của em chưa lưu được lên hệ thống, chỉ mới lưu trên máy này. Em vẫn muốn rời trang?");
    });
    return () => {
      unregister();
      window.removeEventListener("online", onOnline);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("beforeunload", onBeforeUnload);
      saver.unmount();
    };
  }, [saver, restored]);

  const setAnswer = useCallback((exerciseId: string, value: string) => {
    const next = { ...saver.answers, [exerciseId]: value };
    saver.change(next);
    setAnswers(next);
  }, [saver]);

  const submit = useCallback(async () => {
    await saver.beginSubmit();
    try {
      const result = await api.submitStudentAnswers(submissionId, saver.answers);
      saver.close();
      return result;
    } catch (e) {
      saver.submitFailed();
      throw e;
    }
  }, [saver, submissionId]);

  return useMemo(
    () => ({ answers, status, setAnswer, submit, saveNow: () => void saver.flush() }),
    [answers, status, setAnswer, submit, saver]
  );
}
