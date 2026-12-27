"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  ArrowUpRight,
  ChevronDown,
  ChevronUp,
  ClipboardCheck,
  FileText,
  LoaderCircle,
  RefreshCw,
  TrendingUp,
} from "lucide-react";
import { AbilityProposals } from "@/components/AbilityProposals";
import { AbilityRadarChart } from "@/components/AbilityRadarChart";
import { AbilityTrend, type AbilityTrendExtraColumn } from "@/components/AbilityTrend";
import { AssessmentRunCard } from "@/components/AssessmentRunCard";
import { api, BAND_META, GDPT_DIMENSIONS } from "@/lib/api";
import type {
  AbilityHistoryItem,
  AbilityHistoryResponse,
  AssessmentHistoryItem,
  AssessmentRunResult,
  PracticeReviewHistoryItem,
  StudentProfile,
} from "@/lib/types";

function abilitySourceLabel(item: AbilityHistoryItem): string {
  if (item.source === "initial") return "Ban đầu";
  if (item.source === "teacher") return "Thầy cô sửa";
  return item.submission_title ? `Duyệt đề xuất (${item.submission_title})` : "Duyệt đề xuất";
}

const HISTORY_EXTRA_COLUMNS: AbilityTrendExtraColumn<AbilityHistoryItem>[] = [
  { header: "Nguồn", render: (item) => abilitySourceLabel(item) },
  { header: "Người sửa", render: (item) => item.changed_by_name || "—" },
];

function formatDateTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat("vi-VN", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

export default function StudentProfilePage() {
  const { profileId } = useParams<{ profileId: string }>();

  const [profile, setProfile] = useState<StudentProfile | null>(null);
  const [profileLoading, setProfileLoading] = useState(true);
  const [profileError, setProfileError] = useState<string | null>(null);
  const [profileTick, setProfileTick] = useState(0);

  const [abilityHistory, setAbilityHistory] = useState<AbilityHistoryResponse | null>(null);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [historyTick, setHistoryTick] = useState(0);

  const [assessments, setAssessments] = useState<AssessmentHistoryItem[]>([]);
  const [assessmentsLoading, setAssessmentsLoading] = useState(true);
  const [assessmentsError, setAssessmentsError] = useState<string | null>(null);
  const [assessmentsTick, setAssessmentsTick] = useState(0);

  const [reviews, setReviews] = useState<PracticeReviewHistoryItem[]>([]);
  const [reviewsLoading, setReviewsLoading] = useState(true);
  const [reviewsError, setReviewsError] = useState<string | null>(null);
  const [reviewsTick, setReviewsTick] = useState(0);

  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [details, setDetails] = useState<Record<string, AssessmentRunResult>>({});
  const [detailLoading, setDetailLoading] = useState<Record<string, boolean>>({});
  const [detailErrors, setDetailErrors] = useState<Record<string, string>>({});
  const detailControllers = useRef<Map<string, AbortController>>(new Map());
  const refreshController = useRef<AbortController | null>(null);

  const refreshProfile = useCallback(() => {
    refreshController.current?.abort();
    const controller = new AbortController();
    refreshController.current = controller;
    api
      .getProfile(profileId, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setProfile(data);
      })
      .catch(() => {
        // Giữ dữ liệu hiện có nếu tải lại nền bị lỗi mạng tạm thời.
      });
    api
      .getProfileAbilityHistory(profileId, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) {
          setAbilityHistory(data);
          setHistoryError(null);
        }
      })
      .catch(() => {
        // Giữ dữ liệu hiện có nếu tải lại nền bị lỗi mạng tạm thời.
      });
  }, [profileId]);

  useEffect(() => () => refreshController.current?.abort(), [profileId]);

  useEffect(() => {
    const controller = new AbortController();
    setHistoryLoading(true);
    setHistoryError(null);
    api
      .getProfileAbilityHistory(profileId, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setAbilityHistory(data);
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) {
          setHistoryError(
            e instanceof Error ? e.message : "Không thể tải lịch sử thay đổi năng lực."
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setHistoryLoading(false);
      });
    return () => controller.abort();
  }, [profileId, historyTick]);

  useEffect(() => {
    const controller = new AbortController();
    setProfileLoading(true);
    setProfileError(null);
    api
      .getProfile(profileId, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setProfile(data);
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) {
          setProfileError(e instanceof Error ? e.message : "Không thể tải hồ sơ học sinh.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setProfileLoading(false);
      });
    return () => controller.abort();
  }, [profileId, profileTick]);

  useEffect(() => {
    const controller = new AbortController();
    setAssessmentsLoading(true);
    setAssessmentsError(null);
    api
      .listProfileAssessments(profileId, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setAssessments(res.items);
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) {
          setAssessmentsError(
            e instanceof Error ? e.message : "Không thể tải danh sách bài đã chấm."
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setAssessmentsLoading(false);
      });
    return () => controller.abort();
  }, [profileId, assessmentsTick]);

  useEffect(() => {
    const controller = new AbortController();
    setReviewsLoading(true);
    setReviewsError(null);
    api
      .listProfilePracticeReviews(profileId, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setReviews(res.items);
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) {
          setReviewsError(e instanceof Error ? e.message : "Không thể tải danh sách đề luyện.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setReviewsLoading(false);
      });
    return () => controller.abort();
  }, [profileId, reviewsTick]);

  useEffect(() => {
    const controllers = detailControllers.current;
    setExpandedIds({});
    setDetails({});
    setDetailLoading({});
    setDetailErrors({});
    return () => {
      controllers.forEach((ctrl) => ctrl.abort());
      controllers.clear();
    };
  }, [profileId]);

  const loadAssessmentDetail = (resultId: string) => {
    const prev = detailControllers.current.get(resultId);
    if (prev) prev.abort();
    const controller = new AbortController();
    detailControllers.current.set(resultId, controller);

    setDetailLoading((state) => ({ ...state, [resultId]: true }));
    setDetailErrors((state) => {
      const next = { ...state };
      delete next[resultId];
      return next;
    });

    api
      .getAssessmentResult(resultId, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) {
          setDetails((state) => ({ ...state, [resultId]: data }));
        }
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) {
          setDetailErrors((state) => ({
            ...state,
            [resultId]: e instanceof Error ? e.message : "Không thể tải chi tiết bài chấm.",
          }));
        }
      })
      .finally(() => {
        if (detailControllers.current.get(resultId) === controller) {
          detailControllers.current.delete(resultId);
        }
        if (!controller.signal.aborted) {
          setDetailLoading((state) => ({ ...state, [resultId]: false }));
        }
      });
  };

  const toggleAssessment = (resultId: string) => {
    const nextOpen = !expandedIds[resultId];
    setExpandedIds((state) => ({ ...state, [resultId]: nextOpen }));
    if (nextOpen && !details[resultId] && !detailLoading[resultId]) {
      loadAssessmentDetail(resultId);
    }
  };

  const band = profile?.differentiation_band ? BAND_META[profile.differentiation_band] : null;

  return (
    <div className="mx-auto max-w-6xl space-y-6 px-5 py-6 lg:px-8">
      {/* Header */}
      <div className="space-y-3 border-b border-slate-200 pb-5">
        <Link
          href="/"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-500 hover:text-blue-600 transition"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          Quay lại Lớp học
        </Link>

        {profileLoading ? (
          <div className="flex items-center gap-2 text-sm text-slate-500">
            <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
            Đang tải thông tin học sinh…
          </div>
        ) : profileError ? (
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h1 className="text-xl font-semibold tracking-tight text-slate-900">Hồ sơ học sinh</h1>
            <button
              type="button"
              onClick={() => setProfileTick((n) => n + 1)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Thử lại
            </button>
          </div>
        ) : profile ? (
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div>
              <div className="flex flex-wrap items-center gap-2.5">
                <h1 className="text-2xl font-bold tracking-tight text-slate-900">
                  {profile.full_name}
                </h1>
                {profile.student_code && (
                  <span className="rounded-md border border-slate-200 bg-slate-50 px-2 py-0.5 font-mono text-xs text-slate-600">
                    {profile.student_code}
                  </span>
                )}
              </div>
              <p className="mt-1 text-sm text-slate-500">
                {profile.classroom_name
                  ? `${profile.classroom_name} · Lớp ${profile.grade_level}`
                  : `Lớp ${profile.grade_level}`}
                {profile.current_total_score !== null && (
                  <span className="ml-2 font-mono text-slate-700">
                    · {Number(profile.current_total_score).toFixed(1)}/50 điểm năng lực
                  </span>
                )}
              </p>
            </div>

            {band && (
              <span
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium ${band.badgeClass}`}
              >
                <span className={`h-1.5 w-1.5 rounded-full ${band.dotClass}`} />
                {band.label}
              </span>
            )}
          </div>
        ) : null}
      </div>

      {/* Section 1: Năng lực & Ghi chú (read-only) */}
      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-semibold text-slate-900">Năng lực toán học</h2>
          <Link href="/" className="text-xs font-medium text-blue-600 hover:underline">
            Hiệu chỉnh điểm và ghi chú tại trang Lớp học
          </Link>
        </div>

        {profileLoading ? (
          <div className="flex items-center gap-2 py-8 text-sm text-slate-500">
            <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
            Đang tải hồ sơ năng lực…
          </div>
        ) : profileError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700"
          >
            <span className="flex items-center gap-2">
              <AlertCircle className="h-4 w-4 shrink-0" />
              {profileError}
            </span>
            <button
              type="button"
              onClick={() => setProfileTick((n) => n + 1)}
              className="rounded-lg border border-rose-300 bg-white px-3 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50"
            >
              Thử lại
            </button>
          </div>
        ) : profile ? (
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-12 items-start">
            <div className="lg:col-span-5 rounded-xl border border-slate-200/80 bg-slate-50/40 p-4">
              <AbilityRadarChart abilities={profile.abilities} size={265} />
            </div>

            <div className="lg:col-span-7 space-y-4">
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {GDPT_DIMENSIONS.map((dim) => {
                  const item = profile.abilities.find((a) => a.dimension_code === dim.code);
                  const score = item ? Number(item.score) : null;
                  return (
                    <div
                      key={dim.code}
                      className="rounded-xl border border-slate-200/80 bg-slate-50/50 px-3.5 py-2.5"
                    >
                      <div className="flex items-center justify-between gap-2 text-xs">
                        <span className="font-medium text-slate-700">{dim.short}</span>
                        <span className="font-mono font-semibold text-blue-700">
                          {score !== null ? `${score.toFixed(1)}/10` : "—"}
                        </span>
                      </div>
                      {item?.level_label && (
                        <p className="mt-1 text-[11px] text-slate-500">{item.level_label}</p>
                      )}
                    </div>
                  );
                })}
              </div>

              <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-4">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Ghi chú hồ sơ
                </h3>
                {profile.plain_text_profile?.trim() ? (
                  <p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-slate-700">
                    {profile.plain_text_profile}
                  </p>
                ) : (
                  <p className="mt-2 text-sm text-slate-400">
                    Chưa có ghi chú hồ sơ. Giáo viên có thể thêm nhận xét ở trang Lớp học.
                  </p>
                )}
              </div>
            </div>
          </div>
        ) : (
          <p className="py-6 text-sm text-slate-500">
            Không tìm thấy hồ sơ học sinh. Quay lại{" "}
            <Link href="/" className="text-blue-600 hover:underline">
              trang Lớp học
            </Link>{" "}
            để chọn học sinh khác.
          </p>
        )}
      </section>

      {/* Section 1.5: Đề xuất cập nhật năng lực */}
      <AbilityProposals profileId={profileId} onProfileUpdated={refreshProfile} />

      {/* Section 1.6: Thay đổi năng lực */}
      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <TrendingUp aria-hidden className="h-5 w-5 text-blue-600" />
            <h2 className="text-base font-semibold text-slate-900">Thay đổi năng lực</h2>
          </div>
        </div>

        {historyLoading ? (
          <div className="flex items-center gap-2 py-6 text-sm text-slate-500">
            <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
            Đang tải lịch sử thay đổi năng lực…
          </div>
        ) : historyError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700"
          >
            <span className="flex items-center gap-2">
              <AlertCircle className="h-4 w-4 shrink-0" />
              {historyError}
            </span>
            <button
              type="button"
              onClick={() => setHistoryTick((n) => n + 1)}
              className="rounded-lg border border-rose-300 bg-white px-3 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50"
            >
              Thử lại
            </button>
          </div>
        ) : abilityHistory ? (
          <AbilityTrend
            dimensions={abilityHistory.dimensions}
            items={abilityHistory.items}
            extraColumns={HISTORY_EXTRA_COLUMNS}
            emptyMessage="Chưa có mốc lịch sử điểm năng lực nào được ghi nhận."
          />
        ) : null}
      </section>

      {/* Section 2: Bài đã chấm */}
      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <ClipboardCheck className="h-5 w-5 text-blue-600" />
            <h2 className="text-base font-semibold text-slate-900">
              Bài đã chấm{!assessmentsLoading && !assessmentsError ? ` (${assessments.length})` : ""}
            </h2>
          </div>
          <Link
            href="/assessment"
            className="inline-flex items-center gap-1 text-xs font-medium text-blue-600 hover:underline"
          >
            Chấm bài mới
            <ArrowUpRight className="h-3.5 w-3.5" />
          </Link>
        </div>

        {assessmentsLoading ? (
          <div className="flex items-center gap-2 py-6 text-sm text-slate-500">
            <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
            Đang tải danh sách bài đã chấm…
          </div>
        ) : assessmentsError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700"
          >
            <span className="flex items-center gap-2">
              <AlertCircle className="h-4 w-4 shrink-0" />
              {assessmentsError}
            </span>
            <button
              type="button"
              onClick={() => setAssessmentsTick((n) => n + 1)}
              className="rounded-lg border border-rose-300 bg-white px-3 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50"
            >
              Thử lại
            </button>
          </div>
        ) : assessments.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50/50 p-6 text-center">
            <p className="text-sm font-medium text-slate-700">Chưa có bài đã chấm nào.</p>
            <p className="mt-1 text-xs text-slate-500">
              Hãy mở trang Đánh giá bài làm để tải đề và bài làm của học sinh này.
            </p>
            <Link
              href="/assessment"
              className="mt-3 inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-blue-700 transition"
            >
              Mở Đánh giá bài làm
              <ArrowUpRight className="h-3.5 w-3.5" />
            </Link>
          </div>
        ) : (
          <div className="space-y-3">
            {assessments.map((item) => {
              const isOpen = !!expandedIds[item.id];
              const detail = details[item.id];
              const isLoadingDetail = !!detailLoading[item.id];
              const detailError = detailErrors[item.id];
              const counts = item.correctness_counts;

              return (
                <div
                  key={item.id}
                  className="overflow-hidden rounded-xl border border-slate-200 bg-slate-50/40"
                >
                  <button
                    type="button"
                    aria-expanded={isOpen}
                    onClick={() => toggleAssessment(item.id)}
                    className="flex w-full flex-wrap items-center justify-between gap-3 px-4 py-3.5 text-left hover:bg-slate-50 transition"
                  >
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-semibold text-slate-900">
                          {formatDateTime(item.created_at)}
                        </span>
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${
                            item.source === "submission"
                              ? "border-indigo-200 bg-indigo-50 text-indigo-700"
                              : "border-slate-200 bg-white text-slate-600"
                          }`}
                        >
                          {item.source === "submission"
                            ? "Từ bài đã giao"
                            : "Từ bài tải lên"}
                        </span>
                        <span className="rounded-full border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-600">
                          {item.grading_mode === "answer_key"
                            ? "Chấm theo đáp án"
                            : "Tự chấm"}
                        </span>
                        {item.has_plan && (
                          <span className="rounded-full border border-blue-200 bg-blue-50 px-2 py-0.5 text-[11px] font-medium text-blue-700">
                            Có kế hoạch luyện tập
                          </span>
                        )}
                        {item.error && (
                          <span className="rounded-full border border-rose-200 bg-rose-50 px-2 py-0.5 text-[11px] font-medium text-rose-700">
                            Có lỗi
                          </span>
                        )}
                      </div>

                      {item.error ? (
                        <p className="text-xs text-rose-600 line-clamp-1">{item.error}</p>
                      ) : (
                        <div className="flex flex-wrap items-center gap-2 text-xs">
                          <span className="font-medium text-slate-600">
                            {item.question_count} câu:
                          </span>
                          <span className="rounded-md bg-emerald-50 px-2 py-0.5 font-medium text-emerald-700">
                            Đúng {counts.correct}
                          </span>
                          <span className="rounded-md bg-amber-50 px-2 py-0.5 font-medium text-amber-700">
                            Một phần {counts.partially_correct}
                          </span>
                          <span className="rounded-md bg-rose-50 px-2 py-0.5 font-medium text-rose-700">
                            Sai {counts.incorrect}
                          </span>
                          <span className="rounded-md bg-slate-100 px-2 py-0.5 font-medium text-slate-600">
                            Chưa rõ {counts.unknown}
                          </span>
                        </div>
                      )}
                    </div>

                    <span className="inline-flex items-center gap-1 text-xs font-medium text-blue-600">
                      {isOpen ? "Thu gọn" : "Xem chi tiết"}
                      {isOpen ? (
                        <ChevronUp className="h-4 w-4" />
                      ) : (
                        <ChevronDown className="h-4 w-4" />
                      )}
                    </span>
                  </button>

                  {isOpen && (
                    <div className="border-t border-slate-200 bg-white p-4">
                      {isLoadingDetail ? (
                        <div className="flex items-center gap-2 py-4 text-sm text-slate-500">
                          <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
                          Đang tải chi tiết bài chấm…
                        </div>
                      ) : detailError ? (
                        <div
                          role="alert"
                          className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700"
                        >
                          <span className="flex items-center gap-2">
                            <AlertCircle className="h-4 w-4 shrink-0" />
                            {detailError}
                          </span>
                          <button
                            type="button"
                            onClick={() => loadAssessmentDetail(item.id)}
                            className="rounded-lg border border-rose-300 bg-white px-3 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50"
                          >
                            Thử lại
                          </button>
                        </div>
                      ) : detail ? (
                        <AssessmentRunCard
                          result={detail}
                          fallbackGradeLevel={profile?.grade_level}
                          showStudentName={false}
                          className="space-y-3"
                        />
                      ) : null}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Section 3: Đề luyện */}
      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <FileText className="h-5 w-5 text-blue-600" />
            <h2 className="text-base font-semibold text-slate-900">
              Đề luyện{!reviewsLoading && !reviewsError ? ` (${reviews.length})` : ""}
            </h2>
          </div>
          <button
            type="button"
            onClick={() => setReviewsTick((n) => n + 1)}
            className="inline-flex items-center gap-1 text-xs text-slate-500 hover:text-slate-800"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Làm mới
          </button>
        </div>

        {reviewsLoading ? (
          <div className="flex items-center gap-2 py-6 text-sm text-slate-500">
            <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
            Đang tải danh sách đề luyện…
          </div>
        ) : reviewsError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700"
          >
            <span className="flex items-center gap-2">
              <AlertCircle className="h-4 w-4 shrink-0" />
              {reviewsError}
            </span>
            <button
              type="button"
              onClick={() => setReviewsTick((n) => n + 1)}
              className="rounded-lg border border-rose-300 bg-white px-3 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50"
            >
              Thử lại
            </button>
          </div>
        ) : reviews.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50/50 p-6 text-center">
            <p className="text-sm font-medium text-slate-700">Chưa có đề luyện nào.</p>
            <p className="mt-1 text-xs text-slate-500">
              Mở một bài đã chấm có kế hoạch luyện tập ở trên để sinh đề luyện cá nhân hóa cho học
              sinh.
            </p>
          </div>
        ) : (
          <div className="divide-y divide-slate-100 rounded-xl border border-slate-200 overflow-hidden">
            {reviews.map((review) => {
              const approved = review.status === "approved";
              return (
                <div
                  key={review.id}
                  className="flex flex-wrap items-center justify-between gap-3 bg-white px-4 py-3.5 hover:bg-slate-50/70 transition"
                >
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold text-slate-900">
                        {formatDateTime(review.created_at)}
                      </span>
                      <span
                        className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${
                          approved
                            ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                            : "border-amber-200 bg-amber-50 text-amber-700"
                        }`}
                      >
                        {approved ? "Đã duyệt" : "Bản nháp"}
                      </span>
                    </div>
                    <p className="text-xs text-slate-500">
                      {review.question_count} câu · {review.version_count} phiên bản
                    </p>
                  </div>

                  <Link
                    href={`/practice-review/${review.id}`}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-blue-700 hover:border-blue-300 hover:bg-blue-50 transition"
                  >
                    Mở đề luyện
                    <ArrowUpRight className="h-3.5 w-3.5" />
                  </Link>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
