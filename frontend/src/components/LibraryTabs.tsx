"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { canNavigate } from "@/lib/navigation-guard";

const tabs = [
  { href: "/materials", label: "Học liệu" },
  { href: "/reference-exams", label: "Đề tham khảo" },
];

export function LibraryTabs() {
  const pathname = usePathname();
  const router = useRouter();
  return (
    <nav aria-label="Kho tài liệu" className="flex gap-6 border-b border-slate-200">
      {tabs.map(({ href, label }) => (
        <Link key={href} href={href} aria-current={pathname === href ? "page" : undefined}
          onClick={async (event) => {
            event.preventDefault();
            if (pathname !== href && (await canNavigate())) router.push(href);
          }}
          className={`-mb-px flex min-h-11 items-center border-b-2 font-semibold ${
            pathname === href ? "border-ink-600 text-ink-600" : "border-transparent text-slate-500 hover:text-slate-900"
          }`}>
          {label}
        </Link>
      ))}
    </nav>
  );
}
