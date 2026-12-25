"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { PracticeReview as Review } from "@/lib/types";
import { PracticePaper } from "./PracticePaper";
import { ProcessingTimings } from "./ProcessingTimings";

type ReviewAction = (signal: AbortSignal) => Promise<void>;
const buttonClass = "rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium disabled:opacity-50";

export function PracticeReview({ initialReview, showLink = false }: { initialReview: Review; showLink?: boolean }) {
  const [review, setReview] = useState(initialReview);
  const [selectedId, setSelectedId] = useState(initialReview.versions.at(-1)!.version_id);
  const [instruction, setInstruction] = useState(initialReview.pending_proposal?.instruction ?? "");
  const [activity, setActivity] = useState("");
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);
  const current = review.versions.at(-1)!;
  const version = review.versions.find((item) => item.version_id === selectedId) ?? current;
  const isCurrent = version.version_id === current.version_id;
  const isOpen = !review.approved_version_id;
  const proposal = review.pending_proposal?.version_id === version.version_id
    && review.pending_proposal.instruction === instruction.trim() ? review.pending_proposal : null;
  const busy = Boolean(activity);

  const run = useCallback(async (label: string, action: ReviewAction) => {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setActivity(label);
    setError("");
    try {
      await action(controller.signal);
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Không xử lý được phiên duyệt.");
    } finally {
      if (request.current === controller) {
        request.current = null;
        if (!controller.signal.aborted) setActivity("");
      }
    }
  }, []);

  const evaluate = useCallback(async (id: string, versionId: string, signal: AbortSignal) => {
    const updated = await api.evaluatePracticeVersion(id, versionId, signal);
    if (!signal.aborted) setReview(updated);
  }, []);

  useEffect(() => {
    const draft = initialReview.versions.at(-1)!;
    const timer = window.setTimeout(() => {
      if (!draft.evaluation && !initialReview.approved_version_id) {
        void run("Đang đánh giá đề…", (signal) => evaluate(initialReview.review_id, draft.version_id, signal));
      }
    }, 0);
    return () => {
      window.clearTimeout(timer);
      request.current?.abort();
      request.current = null;
    };
  }, [initialReview, evaluate, run]);

  function propose() {
    if (!instruction.trim()) return;
    void run("Đang đề xuất phạm vi sửa…", async (signal) => {
      const updated = await api.proposePracticeRevision(review.review_id, version.version_id, instruction.trim(), signal);
      if (!signal.aborted) setReview(updated);
    });
  }

  function confirm() {
    if (!proposal?.targets.length) return;
    void run("Đang sinh lại các câu đã xác nhận…", async (signal) => {
      const updated = await api.revisePracticeVersion(review.review_id, version.version_id, proposal.proposal_id, signal);
      if (signal.aborted) return;
      const revised = updated.versions.at(-1)!;
      setReview(updated);
      setSelectedId(revised.version_id);
      setInstruction("");
      setActivity("Đang đánh giá bản đề mới…");
      await evaluate(updated.review_id, revised.version_id, signal);
    });
  }

  function approve() {
    void run("Đang lưu quyết định duyệt…", async (signal) => {
      const updated = await api.approvePracticeVersion(review.review_id, version.version_id, signal);
      if (!signal.aborted) setReview(updated);
    });
  }

  function reload() {
    void run("Đang tải phiên duyệt…", async (signal) => {
      const updated = await api.getPracticeReview(review.review_id, signal);
      if (signal.aborted) return;
      setReview(updated);
      setSelectedId(updated.versions.at(-1)!.version_id);
      setInstruction(updated.pending_proposal?.instruction ?? "");
    });
  }

  const questionNumbers = new Map(version.paper.sections
    .flatMap((section) => section.exercises)
    .map((exercise, index) => [exercise.exercise_id, index + 1]));

  return <section className="space-y-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <label className="flex items-center gap-2 text-sm font-medium">
        Phiên bản đề
        <select className="rounded-lg border border-slate-300 p-2" value={version.version_id} disabled={busy}
          onChange={(event) => setSelectedId(event.target.value)}>
          {review.versions.map((item, index) => <option key={item.version_id} value={item.version_id}>
            Bản {index + 1}{item.version_id === review.approved_version_id ? " · Đã duyệt" : ""}
          </option>)}
        </select>
      </label>
      {showLink && <Link className="text-sm font-medium text-blue-700 underline" href={`/practice-review/${review.review_id}`}>Mở phiên duyệt</Link>}
    </div>
    {activity && <p role="status" className="text-sm text-slate-600">{activity}</p>}
    {error && <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-rose-50 p-3 text-sm text-rose-700">
      <p role="alert">{error}</p>
      <button type="button" className={buttonClass} disabled={busy} onClick={reload}>Tải lại trạng thái</button>
    </div>}
    {version.revision && <p className="rounded-lg bg-slate-50 p-3 text-sm"><strong>Yêu cầu đã sửa</strong> {version.revision.instruction}</p>}
    <PracticePaper paper={version.paper} evaluation={version.evaluation} />
    <ProcessingTimings data={version.paper.processing_timings} title="Thời gian Generator theo batch" />
    <ProcessingTimings data={version.evaluation_timings} title="Thời gian Evaluator theo batch" />
    <ProcessingTimings data={version.revision?.processing_timings} title="Thời gian đề xuất sửa theo batch" />
    {isCurrent && isOpen && !version.evaluation && !busy &&
      <button type="button" className={buttonClass}
        onClick={() => void run("Đang đánh giá đề…", (signal) => evaluate(review.review_id, version.version_id, signal))}>
        Đánh giá đề
      </button>}
    {isCurrent && isOpen && version.evaluation && <section aria-label="Quyết định của giáo viên" className="space-y-3 rounded-xl border border-slate-200 p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h5 className="font-semibold">Duyệt đề luyện</h5>
        <button type="button" className="rounded-lg bg-blue-700 px-3 py-2 text-sm font-medium text-white disabled:opacity-50"
          disabled={busy} onClick={approve}>Duyệt bản đề này</button>
      </div>
      <label className="block text-sm font-medium">
        Yêu cầu sửa
        <textarea rows={3} maxLength={4000} value={instruction} disabled={busy}
          onChange={(event) => setInstruction(event.target.value)}
          className="mt-1 w-full rounded-lg border border-slate-300 p-2"
          placeholder="Ví dụ, sửa câu 3 vì thiếu dữ kiện." />
      </label>
      <button type="button" className={buttonClass} disabled={busy || !instruction.trim()} onClick={propose}>Đề xuất các câu cần sửa</button>
      {proposal && <div className="space-y-2 rounded-lg bg-blue-50 p-3 text-sm">
        <ProcessingTimings data={proposal.processing_timings} title="Thời gian xác định phạm vi sửa" />
        {proposal.clarification && <p>{proposal.clarification}</p>}
        {proposal.targets.length > 0 && <>
          <div>
            <p className="font-medium">Yêu cầu sẽ gửi cho Generator</p>
            <p className="whitespace-pre-wrap break-words">{proposal.instruction}</p>
          </div>
          <p className="font-medium">Câu được chọn</p>
          <ul className="list-disc space-y-1 pl-5">
            {proposal.targets.map((target) => <li key={target.exercise_id}>
              Câu {questionNumbers.get(target.exercise_id)}
            </li>)}
          </ul>
          <button type="button" className="rounded-lg bg-blue-700 px-3 py-2 text-white disabled:opacity-50"
            disabled={busy} onClick={confirm}>Xác nhận sinh lại các câu trên</button>
        </>}
      </div>}
    </section>}
    {review.approved_version_id === version.version_id && <p role="status" className="text-sm font-medium text-emerald-700">Giáo viên đã duyệt phiên bản này.</p>}
  </section>;
}
