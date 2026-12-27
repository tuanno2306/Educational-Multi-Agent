import type { LucideIcon } from "lucide-react";
import {
  Activity,
  BookOpen,
  ClipboardList,
  Cpu,
  Files,
  LayoutDashboard,
  School,
  Send,
  TrendingUp,
  UserCog,
  Users,
} from "lucide-react";
import { safeNextPath } from "./safe-next";
import type { Role } from "./types";

export interface NavItem {
  href: string;
  label: string;
  desc: string;
  icon: LucideIcon;
}

// bật ở việc H4
export const PLANNED_STUDENT_NAV: NavItem[] = [
  {
    href: "/student/progress",
    label: "Tiến bộ của em",
    desc: "Theo dõi kết quả luyện tập",
    icon: TrendingUp,
  },
];

export const NAV_BY_ROLE: Record<Role, NavItem[]> = {
  teacher: [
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
      href: "/reference-exams",
      label: "Kho đề tham khảo",
      desc: "Nguồn gợi ý cho bài tập mới",
      icon: Files,
    },
    {
      href: "/assessment",
      label: "Đánh giá bài làm",
      desc: "Đề, bài làm và hồ sơ năng lực",
      icon: Cpu,
    },
    {
      href: "/assignments",
      label: "Giao bài",
      desc: "Bài đã giao và tình trạng nộp",
      icon: Send,
    },
  ],
  admin: [
    {
      href: "/admin",
      label: "Tổng quan",
      desc: "Quản trị hệ thống",
      icon: LayoutDashboard,
    },
    {
      href: "/admin/users",
      label: "Tài khoản",
      desc: "Quản lý tài khoản và vai trò",
      icon: UserCog,
    },
    {
      href: "/admin/classrooms",
      label: "Lớp học & phân công",
      desc: "Phân công giáo viên phụ trách lớp",
      icon: School,
    },
    {
      href: "/admin/usage",
      label: "Lượt dùng AI",
      desc: "Thống kê mức sử dụng theo người dùng",
      icon: Activity,
    },
    {
      href: "/materials",
      label: "Học liệu",
      desc: "Đề cương và tài liệu giảng dạy",
      icon: BookOpen,
    },
    {
      href: "/reference-exams",
      label: "Kho đề tham khảo",
      desc: "Nguồn gợi ý cho bài tập mới",
      icon: Files,
    },
  ],
  student: [
    {
      href: "/student",
      label: "Bài của em",
      desc: "Bài luyện tập được giao",
      icon: ClipboardList,
    },
  ],
};

export const ROLE_LABEL: Record<Role, string> = {
  admin: "Quản trị viên",
  teacher: "Giáo viên",
  student: "Học sinh",
};

export const ROLE_SUBTITLE: Record<Role, string> = {
  admin: "Quản trị hệ thống",
  teacher: "Toán GDPT 2018 • Lớp 1–12",
  student: "Góc học tập cá nhân",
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

export function isNavActive(href: string, pathname: string): boolean {
  if (href === "/" || href === "/admin" || href === "/student") {
    return pathname === href;
  }
  return pathname === href || pathname.startsWith(`${href}/`);
}
