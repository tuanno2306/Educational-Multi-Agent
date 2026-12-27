"use client";

import Link from "next/link";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { AlertCircle, AlertTriangle, ArrowUpRight, Check, LoaderCircle, Sparkles, X } from "lucide-react";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ApiError, api } from "@/lib/api";
import { formatDateTime, formatScore } from "@/lib/assignments";
import { parseScore } from "@/lib/grading";
import type { AbilityProposalChange, AbilityProposalItem } from "@/lib/types";

function parseAbilityScore(raw: string): number | null {
  const value = parseScore(raw);
  return value !== null && value >= 1 && value <= 10 ? value : null;
}

function formatScoreOrDash(value: number | null): string {
  return value === null ? "—" : formatScore(value);
}

function initialDrafts(changes: AbilityProposalChange[]): {
  selected: Record<string, boolean>;
  inputs: Record<string, string>;
} {
  const selected: Record<string, boolean> = {};
  const inputs: Record<string, string> = {};
  for (const change of changes) {
    selected[change.dimension_code] = true;
    inputs[change.dimension_code] =
      change.proposed_score !== null ? formatScore(change.proposed_score) : "";
  }
  return { selected, inputs };
}

interface AbilityProposalsProps {
  profileId: string;
  onProfileUpdated: () => void;
}

export function AbilityProposals({ profileId, onProfileUpdated }: AbilityProposalsProps) {
  const [proposals, setProposals] = useState<AbilityProposalItem[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [tick, setTick] = useState(0);

  const reload = useCallback(() => {
    setTick((n) => n + 1);
  }, []);

  useEffect(() => {
    setProposals([]);
    setLoaded(false);
    setLoadError(null);
    setStatusMessage(null);
  }, [profileId]);

  useEffect(() => {
    const controller = new AbortController();
    setLoadError(null);
    api
      .listProfileAbilityProposals(profileId, "pending", controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) {
          setProposals(res.items);
          setLoaded(true);
        }
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) {
          setLoadError(e instanceof Error ? e.message : "Không thể tải đề xuất cập nhật năng lực.");
          setLoaded(true);
        }
      });
    return () => controller.abort();
  }, [profileId, tick]);

  const handleResolved = useCallback(
    (proposalId: string, action: "accepted" | "dismissed") => {
      setProposals((prev) => prev.filter((item) => item.id !== proposalId));
      if (action === "accepted") {
        setStatusMessage("Đã áp dụng đề xuất và cập nhật điểm năng lực.");
        onProfileUpdated();
        reload(); // các đề xuất còn lại có thể vừa lệch với điểm mới
      } else {
        setStatusMessage("Đã bỏ qua đề xuất.");
      }
    },
    [onProfileUpdated, reload]
  );

  const handleConflict = useCallback(
    (message: string) => {
      setStatusMessage(null);
      setLoadError(message);
      onProfileUpdated();
      reload();
    },
    [onProfileUpdated, reload]
  );

  if (!loaded) return null;

  if (proposals.length === 0) {
    if (!statusMessage && !loadError) return null;
    return (
      <div className="space-y-2">
        {statusMessage && (
          <p
            role="status"
            className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800"
          >
            {statusMessage}
          </p>
        )}
        {loadError && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
          >
            <span className="flex items-center gap-2">
              <AlertCircle aria-hidden className="h-4 w-4 shrink-0" />
              {loadError}
            </span>
            <button
              type="button"
              onClick={reload}
              className="min-h-9 rounded-lg border border-rose-300 bg-white px-3 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50"
            >
              Thử lại
            </button>
          </div>
        )}
      </div>
    );
  }

  return (
    <section
      aria-labelledby="ability-proposals-heading"
      className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5"
    >
      <div className="mb-4 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <Sparkles aria-hidden className="h-5 w-5 text-blue-600" />
          <h2 id="ability-proposals-heading" className="text-base font-semibold text-slate-900">
            Đề xuất cập nhật năng lực ({proposals.length})
          </h2>
        </div>
        <p className="text-sm text-slate-600">
          AI chỉ đề xuất. Điểm chỉ thay đổi khi thầy cô bấm Áp dụng.
        </p>
      </div>

      {statusMessage && (
        <p
          role="status"
          className="mb-4 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-sm text-emerald-800"
        >
          {statusMessage}
        </p>
      )}
      {loadError && (
        <div
          role="alert"
          className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-2.5 text-sm text-rose-700"
        >
          <span>{loadError}</span>
          <button
            type="button"
            onClick={reload}
            className="min-h-9 rounded-lg border border-rose-300 bg-white px-3 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50"
          >
            Tải lại
          </button>
        </div>
      )}

      <div className="space-y-4">
        {proposals.map((proposal) => (
          <ProposalCard
            key={`${proposal.id}:${proposal.created_at}:${proposal.is_stale}`}
            proposal={proposal}
            onResolved={handleResolved}
            onConflict={handleConflict}
          />
        ))}
      </div>
    </section>
  );
}

function ProposalCard({
  proposal,
  onResolved,
  onConflict,
}: {
  proposal: AbilityProposalItem;
  onResolved: (proposalId: string, action: "accepted" | "dismissed") => void;
  onConflict: (message: string) => void;
}) {
  const idPrefix = useId();
  const initial = initialDrafts(proposal.changes);
  const [selected, setSelected] = useState<Record<string, boolean>>(initial.selected);
  const [inputs, setInputs] = useState<Record<string, string>>(initial.inputs);
  const [busy, setBusy] = useState<"accept" | "dismiss" | null>(null);
  const [error, setError] = useState("");
  const [confirmDismiss, setConfirmDismiss] = useState(false);
  const [dismissError, setDismissError] = useState("");
  const inFlight = useRef(false);

  const selectedChanges = proposal.changes.filter((c) => selected[c.dimension_code]);
  const parsedScores: Record<string, number> = {};
  let hasInvalid = false;
  for (const change of selectedChanges) {
    const parsed = parseAbilityScore(inputs[change.dimension_code] ?? "");
    if (parsed === null) {
      hasInvalid = true;
    } else {
      parsedScores[change.dimension_code] = parsed;
    }
  }
  const canApply = selectedChanges.length > 0 && !hasInvalid && busy === null;

  async function apply() {
    if (inFlight.current || !canApply) return;
    inFlight.current = true;
    setBusy("accept");
    setError("");
    try {
      await api.acceptAbilityProposal(proposal.id, parsedScores);
      onResolved(proposal.id, "accepted");
    } catch (e) {
      const msg = e instanceof Error ? e.message : "Chưa áp dụng được đề xuất.";
      if (e instanceof ApiError && e.status === 409) {
        onConflict(msg);
      } else {
        setError(msg);
      }
    } finally {
      inFlight.current = false;
      setBusy(null);
    }
  }

  async function dismiss() {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy("dismiss");
    setDismissError("");
    try {
      await api.dismissAbilityProposal(proposal.id);
      setConfirmDismiss(false);
      onResolved(proposal.id, "dismissed");
    } catch (e) {
      const msg = e instanceof Error ? e.message : "Chưa bỏ qua được đề xuất.";
      if (e instanceof ApiError && e.status === 409) {
        setConfirmDismiss(false);
        onConflict(msg);
      } else {
        setDismissError(msg);
      }
    } finally {
      inFlight.current = false;
      setBusy(null);
    }
  }

  return (
    <article className="space-y-4 rounded-xl border border-slate-200 bg-slate-50/50 p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 space-y-0.5">
          <Link
            href={`/assignments/submissions/${proposal.submission_id}`}
            className="inline-flex items-center gap-1 break-words text-sm font-semibold text-blue-700 hover:underline"
          >
            {proposal.assignment_title || "Bài làm đã nộp"}
            <ArrowUpRight aria-hidden className="h-3.5 w-3.5 shrink-0" />
          </Link>
          <p className="text-xs text-slate-500">{formatDateTime(proposal.created_at)}</p>
        </div>
      </div>

      {proposal.is_stale && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900"
        >
          <AlertTriangle aria-hidden className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
          <span>Điểm đã thay đổi sau khi có đề xuất này. Hãy kiểm tra lại điểm hiện tại trước khi áp dụng.</span>
        </div>
      )}

      {proposal.summary && (
        <p className="whitespace-pre-wrap break-words text-sm leading-6 text-slate-700">
          {proposal.summary}
        </p>
      )}

      <div className="space-y-3">
        {proposal.changes.map((change) => {
          const code = change.dimension_code;
          const checked = !!selected[code];
          const rawValue = inputs[code] ?? "";
          const invalid = checked && parseAbilityScore(rawValue) === null;
          const inputId = `${idPrefix}-${code}-score`;
          const hintId = `${idPrefix}-${code}-hint`;
          const checkboxId = `${idPrefix}-${code}-check`;

          return (
            <div
              key={code}
              className={`space-y-2.5 rounded-xl border p-3.5 transition ${
                checked ? "border-slate-200 bg-white" : "border-slate-200/70 bg-slate-100/60 opacity-75"
              }`}
            >
              <div className="flex flex-wrap items-start justify-between gap-3">
                <label htmlFor={checkboxId} className="flex min-w-0 flex-1 cursor-pointer items-start gap-2.5">
                  <input
                    id={checkboxId}
                    type="checkbox"
                    checked={checked}
                    disabled={busy !== null}
                    onChange={(event) => {
                      setError("");
                      setSelected((prev) => ({ ...prev, [code]: event.target.checked }));
                    }}
                    className="mt-0.5 h-4 w-4 shrink-0 rounded border-slate-300 text-blue-600 focus:ring-blue-500"
                  />
                  <span className="min-w-0 space-y-1">
                    <span className="block break-words text-sm font-semibold text-slate-900">
                      {change.dimension_name}
                    </span>
                    <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-slate-600">
                      <span>
                        {proposal.is_stale ? "Lúc đề xuất: " : "Điểm hiện tại: "}
                        <strong className="font-mono text-slate-900">
                          {formatScoreOrDash(change.current_score)}
                        </strong>
                      </span>
                      {proposal.is_stale && (
                        <span className="text-amber-800">
                          · Điểm hiện tại:{" "}
                          <strong className="font-mono">{formatScoreOrDash(change.live_score)}</strong>
                        </span>
                      )}
                      <span>
                        → Đề xuất:{" "}
                        <strong className="font-mono text-blue-700">
                          {formatScoreOrDash(change.proposed_score)}
                        </strong>
                      </span>
                    </span>
                  </span>
                </label>

                <div className="w-full space-y-1 sm:w-auto">
                  <label htmlFor={inputId} className="block text-xs font-medium text-slate-600">
                    Điểm áp dụng cho {change.dimension_name}
                  </label>
                  <div className="flex items-center gap-1.5">
                    <input
                      id={inputId}
                      inputMode="decimal"
                      autoComplete="off"
                      disabled={!checked || busy !== null}
                      value={rawValue}
                      aria-invalid={invalid}
                      aria-describedby={invalid ? hintId : undefined}
                      onChange={(event) => {
                        setError("");
                        setInputs((prev) => ({ ...prev, [code]: event.target.value }));
                      }}
                      className={`min-h-11 w-24 rounded-lg border px-3 py-2 font-mono text-sm font-semibold tabular-nums focus:outline-none focus:ring-2 focus:ring-blue-100 disabled:bg-slate-100 disabled:text-slate-500 ${
                        invalid ? "border-rose-400" : "border-slate-300 focus:border-blue-500"
                      }`}
                    />
                    <span className="text-xs text-slate-500">/10</span>
                  </div>
                  {invalid && (
                    <p id={hintId} className="text-xs text-rose-700">
                      Nhập số từ 1 đến 10 (tối đa 2 chữ số thập phân).
                    </p>
                  )}
                </div>
              </div>

              <p className="whitespace-pre-wrap break-words text-sm text-slate-700">{change.reason}</p>

              {change.evidence.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-xs text-slate-600">
                  <span className="font-medium text-slate-500">Căn cứ:</span>
                  {change.evidence.map((ev) => (
                    <Link
                      key={ev.exercise_id}
                      href={`/assignments/submissions/${proposal.submission_id}`}
                      className="rounded-md border border-slate-200 bg-slate-50 px-2 py-0.5 font-medium text-slate-700 hover:border-blue-300 hover:text-blue-700"
                    >
                      {ev.label}
                    </Link>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>

      {error && (
        <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2.5 pt-1">
        <button
          type="button"
          disabled={!canApply}
          onClick={apply}
          className="inline-flex min-h-11 items-center justify-center gap-1.5 rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
        >
          {busy === "accept" ? (
            <LoaderCircle aria-hidden className="h-4 w-4 animate-spin" />
          ) : (
            <Check aria-hidden className="h-4 w-4" />
          )}
          {busy === "accept" ? "Đang áp dụng…" : "Áp dụng"}
        </button>

        <button
          type="button"
          disabled={busy !== null}
          onClick={() => {
            setDismissError("");
            setConfirmDismiss(true);
          }}
          className="inline-flex min-h-11 items-center justify-center gap-1.5 rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
        >
          <X aria-hidden className="h-4 w-4" />
          Bỏ qua
        </button>

        {selectedChanges.length === 0 && (
          <span className="text-xs text-slate-500">Chọn ít nhất một năng lực để áp dụng.</span>
        )}
      </div>

      {confirmDismiss && (
        <ConfirmDialog
          title="Bỏ qua đề xuất này?"
          confirmLabel="Bỏ qua"
          busyLabel="Đang bỏ qua…"
          busy={busy === "dismiss"}
          error={dismissError}
          onConfirm={dismiss}
          onCancel={() => setConfirmDismiss(false)}
        >
          <p>Đề xuất này sẽ được đóng lại và điểm năng lực của học sinh sẽ không thay đổi.</p>
        </ConfirmDialog>
      )}
    </article>
  );
}
