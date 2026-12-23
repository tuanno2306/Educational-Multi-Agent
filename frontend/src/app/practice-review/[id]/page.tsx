"use client";

import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { PracticeReview } from "@/components/PracticeReview";
import { api } from "@/lib/api";
import type { PracticeReview as Review } from "@/lib/types";

export default function PracticeReviewPage() {
  const { id } = useParams<{ id: string }>();
  const [review, setReview] = useState<Review | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setReview(null);
    setError("");
    api.getPracticeReview(id, controller.signal).then((result) => {
      if (!controller.signal.aborted) setReview(result);
    }).catch((e: unknown) => {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Không tải được phiên duyệt đề.");
    });
    return () => controller.abort();
  }, [id]);

  return <main className="mx-auto max-w-5xl space-y-5 p-4 sm:p-6">
    <h1 className="text-2xl font-semibold">Phiên duyệt đề luyện</h1>
    {error ? <p role="alert" className="text-sm text-rose-700">{error}</p>
      : review ? <PracticeReview key={review.review_id} initialReview={review} />
        : <p role="status" className="text-sm text-slate-600">Đang tải phiên duyệt…</p>}
  </main>;
}
