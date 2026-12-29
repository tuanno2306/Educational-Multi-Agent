import type { LucideIcon } from "lucide-react";
import {
  Activity,
  BookOpen,
  CalendarCheck,
  ClipboardList,
  LayoutDashboard,
  School,
  Send,
  Sparkles,
  TrendingUp,
  UserCog,
  Users,
} from "lucide-react";
import { safeNextPath } from "./safe-next";
import type { Role } from "./types";

export interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  /** Các trang khác cũng thuộc mục này. */
  also?: string[];
}

const LIBRARY: NavItem = { href: "/materials", label: "Kho tài liệu", icon: BookOpen, also: ["/reference-exams"] };

export const NAV_BY_ROLE: Record<Role, NavItem[]> = {
  teacher: [
    { href: "/", label: "Hôm nay", icon: CalendarCheck },
    { href: "/classrooms", label: "Lớp học", icon: Users, also: ["/students"] },
    { href: "/assignments", label: "Bài đã giao", icon: Send, also: ["/practice-review"] },
    { href: "/assessment", label: "Gia sư AI", icon: Sparkles },
    LIBRARY,
  ],
  admin: [
    { href: "/admin", label: "Tổng quan", icon: LayoutDashboard },
    { href: "/admin/users", label: "Tài khoản", icon: UserCog },
    { href: "/admin/classrooms", label: "Lớp học và phân công", icon: School },
    { href: "/admin/usage", label: "Lượt dùng AI", icon: Activity },
    LIBRARY,
  ],
  student: [
    { href: "/student", label: "Bài của em", icon: ClipboardList, also: ["/student/work"] },
    { href: "/student/progress", label: "Tiến bộ của em", icon: TrendingUp },
  ],
};

export const ROLE_LABEL: Record<Role, string> = {
  admin: "Quản trị viên",
  teacher: "Giáo viên",
  student: "Học sinh",
};

export function homeFor(role: Role): string {
  if (role === "admin") return "/admin";
  if (role === "student") return "/student";
  return "/";
}

function stripQueryAndHash(pathname: string): string {
  const idx = pathname.search(/[?#]/);
  return idx === -1 ? pathname : pathname.slice(0, idx);
}

export function canVisit(role: Role, pathname: string): boolean {
  const path = stripQueryAndHash(pathname);
  if (path === "/change-password" || path === "/change-password/") {
    return true;
  }
  if (path === "/admin" || path.startsWith("/admin/")) {
    return role === "admin";
  }
  if (path === "/student" || path.startsWith("/student/")) {
    return role === "student";
  }
  return role === "teacher" || role === "admin";
}

export function resolveAfterLogin(role: Role, rawNext: string | null): string {
  const safe = safeNextPath(rawNext);
  if (safe && canVisit(role, safe)) {
    return safe;
  }
  return homeFor(role);
}

const isUnder = (href: string, pathname: string) => pathname === href || pathname.startsWith(`${href}/`);

export function isNavActive({ href, also = [] }: NavItem, pathname: string): boolean {
  if (also.some((item) => isUnder(item, pathname))) return true;
  if (href === "/" || href === "/admin" || href === "/student") {
    return pathname === href;
  }
  return isUnder(href, pathname);
}
