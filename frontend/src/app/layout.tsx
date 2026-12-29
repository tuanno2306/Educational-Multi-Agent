import type { Metadata } from "next";
import { Be_Vietnam_Pro, Patrick_Hand } from "next/font/google";
import "katex/dist/katex.min.css";
import "./globals.css";
import { AuthGate } from "@/components/AuthGate";
import { AuthProvider } from "@/components/AuthProvider";

const sans = Be_Vietnam_Pro({
  subsets: ["latin", "vietnamese"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-sans",
});
const hand = Patrick_Hand({ subsets: ["latin", "vietnamese"], weight: "400", variable: "--font-hand" });

export const metadata: Metadata = {
  title: "EduAgent Studio — Hỗ trợ giảng dạy phân hóa (GDPT 2018)",
  description:
    "Hệ thống Multi-Agent hỗ trợ giáo viên thiết kế hoạt động giảng dạy phân hóa môn Toán phổ thông lớp 1–12",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="vi" className={`${sans.variable} ${hand.variable}`}>
      <body className="font-sans bg-slate-50 text-slate-900">
        <AuthProvider>
          <AuthGate>{children}</AuthGate>
        </AuthProvider>
      </body>
    </html>
  );
}
