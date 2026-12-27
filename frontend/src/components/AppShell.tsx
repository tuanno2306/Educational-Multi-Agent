"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { GraduationCap, KeyRound, LogOut, Menu, X } from "lucide-react";
import { useAuth } from "@/components/AuthProvider";
import {
  NAV_BY_ROLE,
  ROLE_LABEL,
  ROLE_SUBTITLE,
  isNavActive,
} from "@/lib/navigation";
import { canNavigate } from "@/lib/navigation-guard";

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, logout } = useAuth();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [loggingOut, setLoggingOut] = useState(false);
  const [logoutError, setLogoutError] = useState("");

  useEffect(() => {
    if (!mobileOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMobileOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [mobileOpen]);

  const navItems = user ? NAV_BY_ROLE[user.role] : [];
  const subtitle = user ? ROLE_SUBTITLE[user.role] : "Toán GDPT 2018 • Lớp 1–12";

  async function navigateWithGuard(event: React.MouseEvent, href: string) {
    if (href === pathname) {
      setMobileOpen(false);
      return;
    }
    event.preventDefault();
    if (await canNavigate()) {
      setMobileOpen(false);
      router.push(href);
    }
  }

  async function handleLogout() {
    setLogoutError("");
    if (!(await canNavigate())) return;
    setLoggingOut(true);
    try {
      await logout();
      setMobileOpen(false);
      router.replace("/login");
    } catch {
      setLogoutError("Chưa đăng xuất được. Kiểm tra kết nối rồi thử lại.");
    } finally {
      setLoggingOut(false);
    }
  }

  const SidebarContent = (
    <div className="flex h-full flex-col bg-white">
      <div className="flex items-center gap-2.5 border-b border-slate-200 px-5 py-4">
        <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-blue-600 text-white shadow-sm">
          <GraduationCap className="h-4 w-4" />
        </div>
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold tracking-tight text-slate-900">
            EduAgent Studio
          </div>
          <div className="truncate text-[11px] text-slate-500">{subtitle}</div>
        </div>
      </div>

      <nav aria-label="Điều hướng chính" className="flex-1 overflow-y-auto px-3 py-4">
        <div className="px-2.5 pb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
          Không gian làm việc
        </div>
        <div className="space-y-1">
          {navItems.map((item) => {
            const active = isNavActive(item.href, pathname);
            const Icon = item.icon;
            return (
              <Link
                key={item.href}
                href={item.href}
                aria-current={active ? "page" : undefined}
                onClick={(event) => navigateWithGuard(event, item.href)}
                className={`flex items-start gap-2.5 rounded-lg px-2.5 py-2 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 ${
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
      </nav>

      {user && (
        <div className="space-y-2.5 border-t border-slate-200 px-3 py-3.5">
          <div className="px-2">
            <div className="truncate text-sm font-semibold text-slate-900">
              {user.full_name}
            </div>
            <div className="mt-1 flex items-center gap-2">
              <span className="inline-flex rounded-md bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-700">
                {ROLE_LABEL[user.role]}
              </span>
              <span className="truncate text-[11px] text-slate-400">@{user.username}</span>
            </div>
          </div>

          {logoutError && (
            <p
              role="alert"
              className="rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-2 text-xs text-rose-700"
            >
              {logoutError}
            </p>
          )}

          <div className="space-y-1">
            <Link
              href="/change-password"
              aria-current={pathname === "/change-password" ? "page" : undefined}
              onClick={(event) => navigateWithGuard(event, "/change-password")}
              className="flex items-center gap-2 rounded-lg px-2.5 py-2 text-xs font-medium text-slate-600 transition hover:bg-slate-50 hover:text-slate-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
            >
              <KeyRound className="h-3.5 w-3.5 shrink-0 text-slate-400" />
              Đổi mật khẩu
            </Link>
            <button
              type="button"
              disabled={loggingOut}
              onClick={handleLogout}
              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs font-medium text-slate-600 transition hover:bg-rose-50 hover:text-rose-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 disabled:opacity-50"
            >
              <LogOut className="h-3.5 w-3.5 shrink-0" />
              {loggingOut ? "Đang đăng xuất..." : "Đăng xuất"}
            </button>
          </div>
        </div>
      )}
    </div>
  );

  return (
    <div className="flex min-h-screen bg-white text-slate-900">
      <aside className="hidden lg:block w-64 shrink-0 border-r border-slate-200 sticky top-0 h-screen">
        {SidebarContent}
      </aside>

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

      <div className="flex-1 min-w-0 flex flex-col">
        <header className="flex lg:hidden items-center justify-between border-b border-slate-200 bg-white px-4 py-3 sticky top-0 z-30">
          <div className="flex items-center gap-2">
            <div className="flex h-7 w-7 items-center justify-center rounded-md bg-blue-600 text-white">
              <GraduationCap className="h-4 w-4" />
            </div>
            <span className="text-sm font-semibold text-slate-900">EduAgent Studio</span>
          </div>
          <button
            type="button"
            aria-label={mobileOpen ? "Đóng menu" : "Mở menu"}
            aria-expanded={mobileOpen}
            onClick={() => setMobileOpen((v) => !v)}
            className="rounded-lg border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
          >
            {mobileOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
          </button>
        </header>

        <main className="flex-1 bg-white">{children}</main>
      </div>
    </div>
  );
}
