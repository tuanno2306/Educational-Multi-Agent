"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useState } from "react";
import { canNavigate } from "@/lib/navigation-guard";
import {
  BookOpen,
  CheckCircle2,
  ClipboardCheck,
  Cpu,
  Files,
  GraduationCap,
  Layers,
  Menu,
  Sparkles,
  Users,
  X,
} from "lucide-react";

const NAV_MAIN = [
  {
    href: "/",
    label: "Lớp học & Hồ sơ HS",
    desc: "5 năng lực GDPT 2018",
    icon: Users,
  },
  {
    href: "/materials",
    label: "Học liệu",
    desc: "Đề cương và tài liệu giảng dạy",
    icon: BookOpen,
  },
  {
    href: "/assessment",
    label: "Đánh giá bài làm",
    desc: "Đề, bài làm và hồ sơ năng lực",
    icon: Cpu,
  },
  {
    href: "/reference-exams",
    label: "Kho đề tham khảo",
    desc: "Nguồn gợi ý cho bài tập mới",
    icon: Files,
  },
];

const NAV_UPCOMING = [
  { label: "Theo dõi lỗi", icon: ClipboardCheck },
  { label: "Lộ trình & Bài tập", icon: Sparkles },
  { label: "Kiểm định & Hỗ trợ GV", icon: CheckCircle2 },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [mobileOpen, setMobileOpen] = useState(false);

  const SidebarContent = (
    <div className="flex h-full flex-col bg-white">
      {/* Brand */}
      <div className="flex items-center gap-2.5 border-b border-slate-200 px-5 py-4">
        <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-blue-600 text-white shadow-sm">
          <GraduationCap className="h-4 w-4" />
        </div>
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold tracking-tight text-slate-900">
            EduAgent Studio
          </div>
          <div className="truncate text-[11px] text-slate-500">
            Toán GDPT 2018 • Lớp 1–12
          </div>
        </div>
      </div>

      {/* Navigation */}
      <nav className="flex-1 space-y-6 overflow-y-auto px-3 py-4">
        <div>
          <div className="px-2.5 pb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Không gian làm việc
          </div>
          <div className="space-y-1">
            {NAV_MAIN.map((item) => {
              const active = pathname === item.href;
              const Icon = item.icon;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  onClick={async (event) => {
                    if (item.href === pathname) return;
                    event.preventDefault();
                    if (await canNavigate()) { setMobileOpen(false); router.push(item.href); }
                  }}
                  className={`flex items-start gap-2.5 rounded-lg px-2.5 py-2 transition ${
                    active
                      ? "bg-blue-50/80 text-blue-700 ring-1 ring-inset ring-blue-200/70"
                      : "text-slate-700 hover:bg-slate-50"
                  }`}
                >
                  <Icon
                    className={`mt-0.5 h-4 w-4 shrink-0 ${
                      active ? "text-blue-600" : "text-slate-400"
                    }`}
                  />
                  <div className="min-w-0">
                    <div className="truncate text-sm font-medium leading-snug">
                      {item.label}
                    </div>
                    <div className="truncate text-[11px] text-slate-500">{item.desc}</div>
                  </div>
                </Link>
              );
            })}
          </div>
        </div>

        <div>
          <div className="flex items-center gap-1.5 px-2.5 pb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            <Layers className="h-3 w-3" />
            Tính năng mở rộng
          </div>
          <div className="space-y-1">
            {NAV_UPCOMING.map((item) => {
              const Icon = item.icon;
              return (
                <div
                  key={item.label}
                  className="flex items-center justify-between rounded-lg px-2.5 py-2 text-slate-400 select-none"
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <Icon className="h-4 w-4 shrink-0 text-slate-300" />
                    <span className="truncate text-xs font-medium">{item.label}</span>
                  </div>
                  <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-500">
                    Sắp ra mắt
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      </nav>
    </div>
  );

  return (
    <div className="flex min-h-screen bg-white text-slate-900">
      {/* Desktop Sidebar */}
      <aside className="hidden lg:block w-64 shrink-0 border-r border-slate-200 sticky top-0 h-screen">
        {SidebarContent}
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 lg:hidden flex">
          <div className="w-64 max-w-[82vw] border-r border-slate-200 shadow-xl">
            {SidebarContent}
          </div>
          <button
            type="button"
            aria-label="Đóng menu"
            onClick={() => setMobileOpen(false)}
            className="flex-1 bg-slate-900/20 backdrop-blur-[1px]"
          />
        </div>
      )}

      {/* Main Content */}
      <div className="flex-1 min-w-0 flex flex-col">
        {/* Mobile Header */}
        <header className="flex lg:hidden items-center justify-between border-b border-slate-200 bg-white px-4 py-3 sticky top-0 z-30">
          <div className="flex items-center gap-2">
            <div className="flex h-7 w-7 items-center justify-center rounded-md bg-blue-600 text-white">
              <GraduationCap className="h-4 w-4" />
            </div>
            <span className="text-sm font-semibold text-slate-900">EduAgent Studio</span>
          </div>
          <button
            type="button"
            onClick={() => setMobileOpen((v) => !v)}
            className="rounded-lg border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-50"
          >
            {mobileOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
          </button>
        </header>

        <main className="flex-1 bg-white">{children}</main>
      </div>
    </div>
  );
}
