import { Check, Clock, X } from "lucide-react";
import { formatScore } from "@/lib/assignments";
import type { Correctness } from "@/lib/types";
import { questionAnchor } from "./QuestionCard";

/** Khung "Điểm / Lời phê" như trên tờ bài kiểm tra: để trống cho tới khi thầy cô trả bài. */
export function ScoreBox({ returned, score, comment }: { returned: boolean; score: number | null; comment: string | null }) {
  const text = score === null ? "" : formatScore(score);
  return (
    <section aria-label="Điểm và lời phê" className="grid grid-cols-[7.75rem_1fr] border-2 border-ink-600 bg-white">
      <div className="flex flex-col border-r-2 border-ink-600">
        <h2 className="border-b border-ink-600 p-2 text-center font-semibold text-ink-600">Điểm</h2>
        <div className="grid min-h-[7.5rem] flex-1 place-items-center p-2 text-center">
          {!returned ? <span className="text-sm text-slate-500">Chờ thầy cô chấm</span>
            : text ? <strong className={`font-hand font-normal leading-none text-pen ${text.length > 3 ? "text-5xl" : text.length > 1 ? "text-6xl" : "text-7xl"}`}>{text}</strong>
            : <span className="text-sm text-slate-500">Không có điểm</span>}
        </div>
      </div>
      <div className="flex min-w-0 flex-col">
        <h2 className="border-b border-ink-600 px-3 py-2 font-semibold text-ink-600">Lời phê của thầy cô</h2>
        <div className="flex flex-1 items-center p-3">
          {comment
            ? <p className="min-w-0 whitespace-pre-wrap break-words font-hand text-[1.375rem] leading-snug text-pen">{comment}</p>
            : <p className="text-sm text-slate-500">{returned ? "Thầy cô chưa ghi lời phê." : "Điểm và lời phê sẽ hiện ở đây khi thầy cô trả bài."}</p>}
        </div>
      </div>
    </section>
  );
}

const marks: Record<Correctness | "pending", { label: string; className: string; icon: React.ReactNode }> = {
  correct: { label: "đúng", className: "border border-emerald-300 bg-emerald-50 text-emerald-800", icon: <Check aria-hidden strokeWidth={3} className="h-4 w-4" /> },
  partially_correct: { label: "gần đúng", className: "border-2 border-slate-900 bg-white text-slate-900", icon: <span aria-hidden className="h-4 text-lg leading-4">~</span> },
  incorrect: { label: "cần xem lại", className: "border-2 border-slate-900 bg-white text-slate-900", icon: <X aria-hidden strokeWidth={3} className="h-4 w-4" /> },
  unknown: { label: "hỏi thêm thầy cô", className: "border border-dashed border-slate-400 bg-white text-slate-500", icon: <span aria-hidden className="h-4 leading-4">?</span> },
  pending: { label: "chờ thầy cô chấm", className: "border border-dashed border-slate-400 bg-white text-slate-500", icon: <Clock aria-hidden className="h-4 w-4" /> },
};

export interface MarkedQuestion {
  number: number;
  mark: Correctness | "pending";
}

export function MarkGroup({ title, questions, note }: { title: string; questions: MarkedQuestion[]; note?: string }) {
  if (questions.length === 0) return null;
  const count = (mark: MarkedQuestion["mark"]) => questions.filter((question) => question.mark === mark).length;
  const waiting = count("pending");
  const partial = count("partially_correct");
  return (
    <section aria-label={title} className="space-y-3.5 rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex items-baseline justify-between gap-3">
        <h2 className="text-lg font-semibold text-slate-900">{title}</h2>
        <strong className={`whitespace-nowrap text-lg font-semibold ${waiting === questions.length ? "text-slate-500" : "text-emerald-800"}`}>
          {waiting === questions.length ? "Chờ chấm" : `Đúng ${count("correct")}/${questions.length - waiting} câu`}
        </strong>
      </div>
      <div className="flex flex-wrap gap-2">
        {questions.map(({ number, mark }) => (
          <a key={number} href={`#${questionAnchor(number)}`} aria-label={`Câu ${number}, ${marks[mark].label}`}
            className={`flex h-[3.25rem] w-11 flex-col items-center justify-center rounded-lg font-semibold leading-tight focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ink-500 focus-visible:ring-offset-2 ${marks[mark].className}`}>
            {number}{marks[mark].icon}
          </a>
        ))}
      </div>
      {partial > 0 && <p className="text-sm text-slate-500">Có {partial} câu gần đúng.</p>}
      {waiting > 0 && waiting < questions.length && <p className="text-sm text-slate-500">Còn {waiting} câu chờ thầy cô chấm.</p>}
      {note && <p className="text-sm text-slate-500">{note}</p>}
    </section>
  );
}
