"use client";

import { useEffect } from "react";
import { usePathname, useRouter } from "next/navigation";
import { AlertCircle, LoaderCircle, RefreshCw } from "lucide-react";
import { AppShell } from "@/components/AppShell";
import { useAuth } from "@/components/AuthProvider";
import { canVisit, homeFor, resolveAfterLogin } from "@/lib/navigation";

function LoadingScreen({ label = "Đang kiểm tra phiên đăng nhập..." }: { label?: string }) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
      <div className="flex items-center gap-3 rounded-xl border border-slate-200 bg-white px-5 py-4 text-sm text-slate-600 shadow-sm">
        <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
        <span>{label}</span>
      </div>
    </div>
  );
}

export function AuthGate({ children }: { children: React.ReactNode }) {
  const { user, loading, error, refresh } = useAuth();
  const pathname = usePathname();
  const router = useRouter();

  const isLoginPage = pathname === "/login";
  const isChangePasswordPage = pathname === "/change-password";

  useEffect(() => {
    if (loading || error) return;

    if (!user) {
      if (!isLoginPage) {
        const search = typeof window !== "undefined" ? window.location.search : "";
        const fullPath = `${pathname}${search}`;
        const target =
          fullPath && fullPath !== "/" && !isChangePasswordPage
            ? `/login?next=${encodeURIComponent(fullPath)}`
            : "/login";
        router.replace(target);
      }
      return;
    }

    if (user.must_change_password) {
      if (!isChangePasswordPage) {
        router.replace("/change-password");
      }
      return;
    }

    if (isLoginPage) {
      const nextParam =
        typeof window !== "undefined"
          ? new URLSearchParams(window.location.search).get("next")
          : null;
      router.replace(resolveAfterLogin(user.role, nextParam));
      return;
    }

    if (!isChangePasswordPage && !canVisit(user.role, pathname)) {
      router.replace(homeFor(user.role));
    }
  }, [loading, error, user, pathname, isLoginPage, isChangePasswordPage, router]);

  if (loading) {
    return <LoadingScreen />;
  }

  if (error) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
        <div
          role="alert"
          className="w-full max-w-md space-y-4 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm"
        >
          <div className="flex items-start gap-3 text-rose-700">
            <AlertCircle className="mt-0.5 h-5 w-5 shrink-0" />
            <div className="space-y-1">
              <h1 className="text-base font-semibold text-slate-900">Không kết nối được máy chủ</h1>
              <p className="text-sm text-slate-600">{error}</p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => refresh()}
            className="inline-flex w-full items-center justify-center gap-2 rounded-lg bg-blue-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-blue-700"
          >
            <RefreshCw className="h-4 w-4" />
            Thử lại
          </button>
        </div>
      </div>
    );
  }

  if (!user) {
    return isLoginPage ? <>{children}</> : <LoadingScreen label="Đang chuyển tới trang đăng nhập..." />;
  }

  if (user.must_change_password) {
    return isChangePasswordPage ? (
      <>{children}</>
    ) : (
      <LoadingScreen label="Đang chuyển tới trang đổi mật khẩu..." />
    );
  }

  if (isLoginPage) {
    return <LoadingScreen label="Đang chuyển hướng..." />;
  }

  if (isChangePasswordPage) {
    return <>{children}</>;
  }

  if (!canVisit(user.role, pathname)) {
    return <LoadingScreen label="Đang chuyển hướng..." />;
  }

  return <AppShell>{children}</AppShell>;
}
