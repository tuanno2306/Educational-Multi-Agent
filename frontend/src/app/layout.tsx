import type { Metadata } from "next";
import "katex/dist/katex.min.css";
import "./globals.css";
import { AuthGate } from "@/components/AuthGate";
import { AuthProvider } from "@/components/AuthProvider";

export const metadata: Metadata = {
  title: "EduAgent Studio — Hỗ trợ giảng dạy phân hóa (GDPT 2018)",
  description:
    "Hệ thống Multi-Agent hỗ trợ giáo viên thiết kế hoạt động giảng dạy phân hóa môn Toán phổ thông lớp 1–12",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="vi">
      <body className="font-sans bg-white text-slate-900">
        <AuthProvider>
          <AuthGate>{children}</AuthGate>
        </AuthProvider>
      </body>
    </html>
  );
}
