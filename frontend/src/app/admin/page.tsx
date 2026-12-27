"use client";

export default function AdminHomePage() {
  return (
    <div className="mx-auto max-w-5xl space-y-6 px-6 py-7">
      <header className="border-b border-slate-200 pb-5">
        <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
          Tổng quan quản trị
        </h1>
      </header>
      <div className="rounded-2xl border border-dashed border-slate-300 bg-slate-50/60 px-6 py-12 text-center text-sm text-slate-500">
        Chưa có dữ liệu tổng quan. Các chức năng quản trị sẽ được bổ sung ở các bước tiếp theo.
      </div>
    </div>
  );
}
