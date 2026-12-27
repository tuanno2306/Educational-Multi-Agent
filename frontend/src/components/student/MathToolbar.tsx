"use client";

const symbols: { text: string; name: string; label?: string }[] = [
  { text: "/", name: "Dấu phân số", label: "a/b" },
  { text: "²", name: "Mũ hai", label: "x²" },
  { text: "³", name: "Mũ ba", label: "x³" },
  { text: "√", name: "Căn bậc hai" },
  { text: "×", name: "Dấu nhân" },
  { text: "÷", name: "Dấu chia" },
  { text: "≤", name: "Nhỏ hơn hoặc bằng" },
  { text: "≥", name: "Lớn hơn hoặc bằng" },
  { text: "°", name: "Độ" },
  { text: "π", name: "Số pi" },
  { text: "cm²", name: "Xăng-ti-mét vuông" },
  { text: "m²", name: "Mét vuông" },
];

/** Chèn ký tự thường, không phải LaTeX, để học sinh thấy đúng những gì mình viết. */
export function MathToolbar({ questionNumber, onInsert }: { questionNumber: number; onInsert: (text: string) => void }) {
  return (
    <div role="group" aria-label={`Ký hiệu toán cho câu ${questionNumber}`} className="flex flex-wrap gap-1.5">
      {symbols.map(({ text, name, label }) => (
        <button
          key={text}
          type="button"
          aria-label={name}
          title={name}
          // Giữ con trỏ trong ô đang gõ, nhờ vậy bàn phím điện thoại không bị đóng.
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => onInsert(text)}
          className="min-h-11 min-w-11 rounded-lg border border-slate-200 bg-slate-50 px-2 text-base text-slate-800 hover:bg-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
        >
          {label ?? text}
        </button>
      ))}
    </div>
  );
}
