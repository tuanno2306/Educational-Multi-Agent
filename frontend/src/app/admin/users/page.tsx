"use client";

import { useEffect, useId, useRef, useState } from "react";
import {
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  KeyRound,
  LoaderCircle,
  Lock,
  Pencil,
  Plus,
  Search,
  Unlock,
  X,
} from "lucide-react";
import { useAuth } from "@/components/AuthProvider";
import {
  TemporaryPasswords,
  type TemporaryPasswordEntry,
} from "@/components/TemporaryPasswords";
import { api } from "@/lib/api";
import { ROLE_LABEL } from "@/lib/navigation";
import type { AdminUserItem, Role } from "@/lib/types";

const PAGE_SIZE = 50;

const ROLE_OPTIONS: { value: Role | ""; label: string }[] = [
  { value: "", label: "Tất cả vai trò" },
  { value: "admin", label: "Quản trị viên" },
  { value: "teacher", label: "Giáo viên" },
  { value: "student", label: "Học sinh" },
];

const ROLE_BADGE: Record<Role, string> = {
  admin: "border-purple-200 bg-purple-50 text-purple-700",
  teacher: "border-blue-200 bg-blue-50 text-blue-700",
  student: "border-slate-200 bg-slate-100 text-slate-700",
};

function formatDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat("vi-VN", { dateStyle: "medium" }).format(date);
}

export default function AdminUsersPage() {
  const { user: currentUser } = useAuth();

  const [roleFilter, setRoleFilter] = useState<Role | "">("");
  const [searchInput, setSearchInput] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [page, setPage] = useState(0);
  const [reloadTick, setReloadTick] = useState(0);

  const [items, setItems] = useState<AdminUserItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");
  const requestSeq = useRef(0);

  // Create user modal
  const [showCreate, setShowCreate] = useState(false);
  const [newUsername, setNewUsername] = useState("");
  const [newFullName, setNewFullName] = useState("");
  const [newRole, setNewRole] = useState<"teacher" | "admin">("teacher");
  const [createBusy, setCreateBusy] = useState(false);
  const [createError, setCreateError] = useState("");

  // Edit name modal
  const [editingUser, setEditingUser] = useState<AdminUserItem | null>(null);
  const [editFullName, setEditFullName] = useState("");
  const [editBusy, setEditBusy] = useState(false);
  const [editError, setEditError] = useState("");

  // Confirm lock/unlock modal
  const [togglingUser, setTogglingUser] = useState<AdminUserItem | null>(null);
  const [toggleBusy, setToggleBusy] = useState(false);
  const [toggleError, setToggleError] = useState("");

  // Confirm reset password modal
  const [resettingUser, setResettingUser] = useState<AdminUserItem | null>(null);
  const [resetBusy, setResetBusy] = useState(false);
  const [resetError, setResetError] = useState("");

  // One-time temporary password modal
  const [tempDialog, setTempDialog] = useState<{
    title: string;
    subtitle?: string;
    entries: TemporaryPasswordEntry[];
  } | null>(null);

  const notify = (msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast(""), 3500);
  };

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(searchInput.trim());
      setPage(0);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    const seq = ++requestSeq.current;
    const controller = new AbortController();
    setLoading(true);
    setError("");

    api
      .listAdminUsers(
        {
          role: roleFilter,
          q: debouncedQuery,
          limit: PAGE_SIZE,
          offset: page * PAGE_SIZE,
        },
        controller.signal
      )
      .then((res) => {
        if (controller.signal.aborted || seq !== requestSeq.current) return;
        setItems(res.items);
        setTotal(res.total);
      })
      .catch((e: unknown) => {
        if (controller.signal.aborted || seq !== requestSeq.current) return;
        setError(e instanceof Error ? e.message : "Không thể tải danh sách tài khoản.");
      })
      .finally(() => {
        if (!controller.signal.aborted && seq === requestSeq.current) {
          setLoading(false);
        }
      });

    return () => controller.abort();
  }, [roleFilter, debouncedQuery, page, reloadTick]);

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const rangeStart = total === 0 ? 0 : page * PAGE_SIZE + 1;
  const rangeEnd = Math.min(total, (page + 1) * PAGE_SIZE);

  function openCreateModal() {
    setNewUsername("");
    setNewFullName("");
    setNewRole("teacher");
    setCreateError("");
    setShowCreate(true);
  }

  async function handleCreateSubmit(e: React.FormEvent) {
    e.preventDefault();
    const body = {
      username: newUsername,
      full_name: newFullName,
      role: newRole,
    };
    setCreateError("");
    setCreateBusy(true);
    try {
      const res = await api.createAdminUser(body);
      setTempDialog({
        title: "Tài khoản mới đã được tạo",
        subtitle: ROLE_LABEL[res.user.role],
        entries: [
          {
            full_name: res.user.full_name,
            username: res.user.username,
            temporary_password: res.temporary_password,
          },
        ],
      });
      setShowCreate(false);
      setPage(0);
      setReloadTick((n) => n + 1);
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "Không thể tạo tài khoản.");
    } finally {
      setCreateBusy(false);
    }
  }

  function openEditModal(target: AdminUserItem) {
    setEditingUser(target);
    setEditFullName(target.full_name);
    setEditError("");
  }

  async function handleEditSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!editingUser) return;
    setEditError("");
    setEditBusy(true);
    try {
      const updated = await api.updateAdminUser(editingUser.id, { full_name: editFullName });
      setItems((prev) => prev.map((row) => (row.id === updated.id ? updated : row)));
      setEditingUser(null);
      notify(`Đã cập nhật họ tên cho @${updated.username}`);
    } catch (err) {
      setEditError(err instanceof Error ? err.message : "Không thể cập nhật họ tên.");
    } finally {
      setEditBusy(false);
    }
  }

  async function handleConfirmToggleActive() {
    if (!togglingUser) return;
    setToggleError("");
    setToggleBusy(true);
    const nextActive = !togglingUser.is_active;
    try {
      const updated = await api.updateAdminUser(togglingUser.id, { is_active: nextActive });
      setItems((prev) => prev.map((row) => (row.id === updated.id ? updated : row)));
      setTogglingUser(null);
      notify(
        nextActive
          ? `Đã mở khóa tài khoản @${updated.username}`
          : `Đã khóa tài khoản @${updated.username}`
      );
    } catch (err) {
      setToggleError(
        err instanceof Error ? err.message : "Không thể cập nhật trạng thái tài khoản."
      );
    } finally {
      setToggleBusy(false);
    }
  }

  async function handleConfirmResetPassword() {
    if (!resettingUser) return;
    const targetId = resettingUser.id;
    setResetError("");
    setResetBusy(true);
    try {
      const res = await api.resetAdminUserPassword(targetId);
      setTempDialog({
        title: "Đã đặt lại mật khẩu tạm",
        subtitle: ROLE_LABEL[res.user.role],
        entries: [
          {
            full_name: res.user.full_name,
            username: res.user.username,
            temporary_password: res.temporary_password,
          },
        ],
      });
      setResettingUser(null);
      setItems((prev) => prev.map((row) => (row.id === res.user.id ? res.user : row)));
    } catch (err) {
      setResetError(err instanceof Error ? err.message : "Không thể đặt lại mật khẩu.");
    } finally {
      setResetBusy(false);
    }
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6 px-5 py-6 lg:px-8">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 pb-5">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-900">
            Quản lý tài khoản
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            Tạo tài khoản giáo viên, quản trị viên; khóa/mở khóa và cấp lại mật khẩu tạm.
          </p>
        </div>

        <button
          type="button"
          onClick={openCreateModal}
          className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3.5 py-2 text-sm font-medium text-white shadow-sm hover:bg-blue-700 transition"
        >
          <Plus className="h-4 w-4" />
          Tạo tài khoản GV / Admin
        </button>
      </div>

      {toast && (
        <div
          role="status"
          className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-sm text-emerald-800"
        >
          {toast}
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
        >
          <span className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0" />
            {error}
          </span>
          <button
            type="button"
            onClick={() => setReloadTick((n) => n + 1)}
            className="rounded-md border border-rose-300 bg-white px-2.5 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50"
          >
            Thử lại
          </button>
        </div>
      )}

      {/* Filter & Search bar */}
      <div className="flex flex-wrap items-center gap-3">
        <div className="relative flex-1 min-w-[220px]">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
          <input
            type="search"
            aria-label="Tìm theo tên đăng nhập hoặc họ tên"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            placeholder="Tìm theo tên đăng nhập hoặc họ tên..."
            className="w-full rounded-lg border border-slate-200 bg-white py-2 pl-9 pr-3 text-sm text-slate-800 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
          />
        </div>

        <select
          aria-label="Lọc theo vai trò"
          value={roleFilter}
          onChange={(e) => {
            setRoleFilter(e.target.value as Role | "");
            setPage(0);
          }}
          className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-800 focus:border-blue-500 focus:outline-none"
        >
          {ROLE_OPTIONS.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      </div>

      {/* Users Table */}
      <section className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50/70 text-xs font-semibold uppercase tracking-wider text-slate-500">
                <th className="px-4 py-3">Tài khoản</th>
                <th className="px-4 py-3">Vai trò</th>
                <th className="px-4 py-3">Lớp / Phụ trách</th>
                <th className="px-4 py-3">Trạng thái</th>
                <th className="px-4 py-3">Ngày tạo</th>
                <th className="px-4 py-3 text-right">Thao tác</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {loading ? (
                <tr>
                  <td colSpan={6} className="px-4 py-10 text-center text-sm text-slate-500">
                    <span className="inline-flex items-center gap-2">
                      <LoaderCircle className="h-4 w-4 animate-spin text-blue-600" />
                      Đang tải danh sách tài khoản…
                    </span>
                  </td>
                </tr>
              ) : items.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-10 text-center text-sm text-slate-400">
                    Không tìm thấy tài khoản nào khớp bộ lọc.
                  </td>
                </tr>
              ) : (
                items.map((row) => {
                  const isSelf = row.id === currentUser?.id;
                  return (
                    <tr key={row.id} className="hover:bg-slate-50/60 transition">
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-2">
                          <span className="font-medium text-slate-900">{row.full_name}</span>
                          {isSelf && (
                            <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-semibold text-blue-700">
                              Bạn
                            </span>
                          )}
                        </div>
                        <div className="font-mono text-xs text-slate-500">@{row.username}</div>
                      </td>

                      <td className="px-4 py-3">
                        <span
                          className={`inline-flex rounded-full border px-2.5 py-0.5 text-xs font-medium ${ROLE_BADGE[row.role]}`}
                        >
                          {ROLE_LABEL[row.role]}
                        </span>
                      </td>

                      <td className="px-4 py-3 text-xs text-slate-600">
                        {row.role === "student"
                          ? row.classroom_name || "Chưa gán lớp"
                          : row.role === "teacher"
                          ? `${row.classroom_count ?? 0} lớp`
                          : "—"}
                      </td>

                      <td className="px-4 py-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className={`inline-flex rounded-full border px-2 py-0.5 text-[11px] font-medium ${
                              row.is_active
                                ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                                : "border-rose-200 bg-rose-50 text-rose-700"
                            }`}
                          >
                            {row.is_active ? "Hoạt động" : "Đã khóa"}
                          </span>
                          {row.must_change_password && (
                            <span className="inline-flex rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-700">
                              Chưa đổi MK
                            </span>
                          )}
                        </div>
                      </td>

                      <td className="px-4 py-3 text-xs text-slate-500 whitespace-nowrap">
                        {formatDate(row.created_at)}
                      </td>

                      <td className="px-4 py-3">
                        <div className="flex items-center justify-end gap-1.5">
                          <button
                            type="button"
                            onClick={() => openEditModal(row)}
                            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 transition"
                          >
                            <Pencil className="h-3.5 w-3.5" />
                            Sửa tên
                          </button>

                          <button
                            type="button"
                            disabled={isSelf}
                            title={
                              isSelf
                                ? "Không thể tự khóa tài khoản đang đăng nhập"
                                : row.is_active
                                ? "Khóa tài khoản"
                                : "Mở khóa tài khoản"
                            }
                            onClick={() => {
                              setToggleError("");
                              setTogglingUser(row);
                            }}
                            className={`inline-flex items-center gap-1 rounded-md border px-2.5 py-1.5 text-xs font-medium transition disabled:cursor-not-allowed disabled:opacity-40 ${
                              row.is_active
                                ? "border-rose-200 bg-white text-rose-700 hover:bg-rose-50"
                                : "border-emerald-200 bg-white text-emerald-700 hover:bg-emerald-50"
                            }`}
                          >
                            {row.is_active ? (
                              <>
                                <Lock className="h-3.5 w-3.5" />
                                Khóa
                              </>
                            ) : (
                              <>
                                <Unlock className="h-3.5 w-3.5" />
                                Mở khóa
                              </>
                            )}
                          </button>

                          <button
                            type="button"
                            disabled={isSelf}
                            title={
                              isSelf
                                ? "Dùng trang Đổi mật khẩu cho tài khoản của bạn"
                                : "Đặt lại mật khẩu tạm"
                            }
                            onClick={() => {
                              setResetError("");
                              setResettingUser(row);
                            }}
                            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 transition disabled:cursor-not-allowed disabled:opacity-40"
                          >
                            <KeyRound className="h-3.5 w-3.5" />
                            Đặt lại MK
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {/* Pagination */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-200 bg-slate-50/60 px-4 py-3 text-xs text-slate-600">
          <span>
            {total > 0
              ? `Hiển thị ${rangeStart}–${rangeEnd} trên tổng ${total} tài khoản`
              : "0 tài khoản"}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={page === 0 || loading}
              onClick={() => setPage((p) => Math.max(0, p - 1))}
              className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
              Trước
            </button>
            <span className="font-mono text-slate-500">
              Trang {page + 1} / {totalPages}
            </span>
            <button
              type="button"
              disabled={page + 1 >= totalPages || loading}
              onClick={() => setPage((p) => p + 1)}
              className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
            >
              Sau
              <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </section>

      {/* Dialog: Tạo tài khoản mới */}
      {showCreate && (
        <Dialog
          title="Tạo tài khoản giáo viên / quản trị"
          busy={createBusy}
          onClose={() => setShowCreate(false)}
        >
          <form onSubmit={handleCreateSubmit} className="space-y-3.5">
            {createError && (
              <p
                role="alert"
                className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
              >
                {createError}
              </p>
            )}
            <div>
              <label
                htmlFor="create-username"
                className="mb-1 block text-xs font-medium text-slate-700"
              >
                Tên đăng nhập *
              </label>
              <input
                id="create-username"
                type="text"
                required
                autoFocus
                value={newUsername}
                onChange={(e) => setNewUsername(e.target.value)}
                placeholder="vd: gv.nguyenvana"
                className="w-full rounded-lg border border-slate-200 px-3 py-2 font-mono text-sm focus:border-blue-500 focus:outline-none"
              />
              <p className="mt-1 text-[11px] text-slate-500">
                3–64 ký tự, chỉ gồm chữ thường, số và ký tự . _ - (bắt đầu bằng chữ hoặc số).
              </p>
            </div>

            <div>
              <label
                htmlFor="create-fullname"
                className="mb-1 block text-xs font-medium text-slate-700"
              >
                Họ và tên *
              </label>
              <input
                id="create-fullname"
                type="text"
                required
                value={newFullName}
                onChange={(e) => setNewFullName(e.target.value)}
                placeholder="Nguyễn Văn A"
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm focus:border-blue-500 focus:outline-none"
              />
            </div>

            <div>
              <label
                htmlFor="create-role"
                className="mb-1 block text-xs font-medium text-slate-700"
              >
                Vai trò *
              </label>
              <select
                id="create-role"
                value={newRole}
                onChange={(e) => setNewRole(e.target.value as "teacher" | "admin")}
                className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm focus:border-blue-500 focus:outline-none"
              >
                <option value="teacher">Giáo viên</option>
                <option value="admin">Quản trị viên</option>
              </select>
              <p className="mt-1 text-[11px] text-slate-500">
                Mật khẩu tạm sẽ được hệ thống tự sinh và hiển thị một lần sau khi tạo.
              </p>
            </div>

            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                disabled={createBusy}
                onClick={() => setShowCreate(false)}
                className="rounded-lg border border-slate-200 px-3.5 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
              >
                Hủy
              </button>
              <button
                type="submit"
                disabled={createBusy}
                className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
              >
                {createBusy ? "Đang tạo..." : "Tạo tài khoản"}
              </button>
            </div>
          </form>
        </Dialog>
      )}

      {/* Dialog: Sửa họ tên */}
      {editingUser && (
        <Dialog
          title={`Sửa họ tên (@${editingUser.username})`}
          busy={editBusy}
          onClose={() => setEditingUser(null)}
        >
          <form onSubmit={handleEditSubmit} className="space-y-3.5">
            {editError && (
              <p
                role="alert"
                className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
              >
                {editError}
              </p>
            )}
            <div>
              <label
                htmlFor="edit-fullname"
                className="mb-1 block text-xs font-medium text-slate-700"
              >
                Họ và tên *
              </label>
              <input
                id="edit-fullname"
                type="text"
                required
                autoFocus
                value={editFullName}
                onChange={(e) => setEditFullName(e.target.value)}
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm focus:border-blue-500 focus:outline-none"
              />
            </div>

            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                disabled={editBusy}
                onClick={() => setEditingUser(null)}
                className="rounded-lg border border-slate-200 px-3.5 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
              >
                Hủy
              </button>
              <button
                type="submit"
                disabled={editBusy}
                className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
              >
                {editBusy ? "Đang lưu..." : "Lưu thay đổi"}
              </button>
            </div>
          </form>
        </Dialog>
      )}

      {/* Dialog: Xác nhận khóa / mở khóa */}
      {togglingUser && (
        <Dialog
          title={
            togglingUser.is_active ? "Xác nhận khóa tài khoản" : "Xác nhận mở khóa tài khoản"
          }
          busy={toggleBusy}
          onClose={() => setTogglingUser(null)}
        >
          <div className="space-y-4">
            {toggleError && (
              <p
                role="alert"
                className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
              >
                {toggleError}
              </p>
            )}
            <p className="text-sm text-slate-700">
              {togglingUser.is_active ? (
                <>
                  Khóa tài khoản <strong>{togglingUser.full_name}</strong> (
                  <span className="font-mono">@{togglingUser.username}</span>)? Mọi phiên đăng nhập
                  đang mở của tài khoản này sẽ bị đăng xuất ngay lập tức.
                </>
              ) : (
                <>
                  Mở khóa lại tài khoản <strong>{togglingUser.full_name}</strong> (
                  <span className="font-mono">@{togglingUser.username}</span>) để người dùng có thể
                  đăng nhập?
                </>
              )}
            </p>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                disabled={toggleBusy}
                onClick={() => setTogglingUser(null)}
                className="rounded-lg border border-slate-200 px-3.5 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
              >
                Hủy
              </button>
              <button
                type="button"
                disabled={toggleBusy}
                onClick={handleConfirmToggleActive}
                className={`rounded-lg px-4 py-2 text-xs font-medium text-white disabled:opacity-50 ${
                  togglingUser.is_active
                    ? "bg-rose-600 hover:bg-rose-700"
                    : "bg-emerald-600 hover:bg-emerald-700"
                }`}
              >
                {toggleBusy
                  ? "Đang xử lý..."
                  : togglingUser.is_active
                  ? "Khóa tài khoản"
                  : "Mở khóa"}
              </button>
            </div>
          </div>
        </Dialog>
      )}

      {/* Dialog: Xác nhận đặt lại mật khẩu */}
      {resettingUser && (
        <Dialog
          title="Xác nhận đặt lại mật khẩu"
          busy={resetBusy}
          onClose={() => setResettingUser(null)}
        >
          <div className="space-y-4">
            {resetError && (
              <p
                role="alert"
                className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
              >
                {resetError}
              </p>
            )}
            <p className="text-sm text-slate-700">
              Sinh mật khẩu tạm mới cho <strong>{resettingUser.full_name}</strong> (
              <span className="font-mono">@{resettingUser.username}</span>)? Mật khẩu cũ và các
              phiên đang đăng nhập sẽ mất hiệu lực ngay; người dùng phải đổi mật khẩu ở lần đăng
              nhập tới.
            </p>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                disabled={resetBusy}
                onClick={() => setResettingUser(null)}
                className="rounded-lg border border-slate-200 px-3.5 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
              >
                Hủy
              </button>
              <button
                type="button"
                disabled={resetBusy}
                onClick={handleConfirmResetPassword}
                className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
              >
                {resetBusy ? "Đang tạo..." : "Đặt lại mật khẩu"}
              </button>
            </div>
          </div>
        </Dialog>
      )}

      {/* Hộp thoại mật khẩu tạm (chỉ hiện một lần) */}
      {tempDialog && (
        <TemporaryPasswords
          title={tempDialog.title}
          subtitle={tempDialog.subtitle}
          entries={tempDialog.entries}
          onClose={() => setTempDialog(null)}
        />
      )}
    </div>
  );
}

function Dialog({
  title,
  busy = false,
  onClose,
  children,
}: {
  title: string;
  busy?: boolean;
  onClose: () => void;
  children: React.ReactNode;
}) {
  const titleId = useId();
  const boxRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    const previousFocus = document.activeElement as HTMLElement | null;
    const frame = window.requestAnimationFrame(() => {
      const box = boxRef.current;
      if (!box) return;
      const target =
        box.querySelector<HTMLElement>(
          "input:not([disabled]), select:not([disabled]), textarea:not([disabled])"
        ) ??
        box.querySelector<HTMLElement>("[data-dialog-body] button:not([disabled])") ??
        box;
      target.focus();
    });
    return () => {
      window.cancelAnimationFrame(frame);
      previousFocus?.focus?.();
    };
  }, []);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) {
        onCloseRef.current();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [busy]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/25 p-4 backdrop-blur-[1px]"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <div
        ref={boxRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className="w-full max-w-md rounded-2xl border border-slate-200 bg-white shadow-xl outline-none"
      >
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
          <h3 id={titleId} className="text-sm font-semibold text-slate-900">
            {title}
          </h3>
          <button
            type="button"
            disabled={busy}
            aria-label="Đóng"
            onClick={onClose}
            className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600 disabled:opacity-40"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        <div data-dialog-body className="p-5">{children}</div>
      </div>
    </div>
  );
}
