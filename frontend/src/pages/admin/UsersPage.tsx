import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { Button, Card, ErrorText, inputClass } from "@/components/ui";
import type { Page, Role, User } from "@/types/api";

const PAGE_SIZE = 20;
const ROLES: Role[] = ["USER", "SUPPORT_AGENT", "ADMIN"];

export function UsersPage() {
  const { user: me } = useAuth();
  const queryClient = useQueryClient();
  const [offset, setOffset] = useState(0);

  const users = useQuery({
    queryKey: ["users", offset],
    queryFn: () => api<Page<User>>(`/users?limit=${PAGE_SIZE}&offset=${offset}`),
  });

  const changeRole = useMutation({
    mutationFn: ({ id, role }: { id: string; role: Role }) => api<User>(`/users/${id}/role`, { method: "PATCH", body: { role } }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["users"] }),
  });

  const setActive = useMutation({
    mutationFn: ({ id, active }: { id: string; active: boolean }) =>
      api<User>(`/users/${id}/active`, { method: "PATCH", body: { is_active: active } }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["users"] }),
  });

  const total = users.data?.total ?? 0;
  const error = users.error ?? changeRole.error ?? setActive.error;

  return (
    <div className="mx-auto max-w-5xl space-y-6 p-8">
      <header>
        <h1 className="text-xl font-semibold text-slate-900">Users</h1>
        <p className="text-sm text-slate-500">Roles decide what each person can see and do. Every change is recorded in the audit log.</p>
      </header>

      <Card>
        <ErrorText error={error} />
        <table className="mt-2 w-full text-sm">
          <thead className="text-left text-xs uppercase text-slate-500">
            <tr><th className="py-2">Name</th><th>Email</th><th>Role</th><th>Status</th><th /></tr>
          </thead>
          <tbody>
            {users.data?.items.map((u) => {
              const self = u.id === me?.id;
              return (
                <tr key={u.id} className="border-t border-slate-100">
                  <td className="py-3 font-medium text-slate-800">{u.full_name}</td>
                  <td className="text-slate-600">{u.email}</td>
                  <td>
                    <select className={`${inputClass} w-auto`} value={u.role} disabled={self || changeRole.isPending}
                      aria-label={`Role for ${u.email}`}
                      onChange={(e) => changeRole.mutate({ id: u.id, role: e.target.value as Role })}>
                      {ROLES.map((r) => <option key={r} value={r}>{r.replace("_", " ")}</option>)}
                    </select>
                  </td>
                  <td>{u.is_active ? "Active" : <span className="text-rose-600">Deactivated</span>}</td>
                  <td className="text-right">
                    <Button variant="ghost" disabled={self || setActive.isPending}
                      onClick={() => setActive.mutate({ id: u.id, active: !u.is_active })}>
                      {u.is_active ? "Deactivate" : "Activate"}
                    </Button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>

        <div className="mt-4 flex items-center justify-between text-sm text-slate-500">
          <span>{total === 0 ? "No users" : `${offset + 1}–${Math.min(offset + PAGE_SIZE, total)} of ${total}`}</span>
          <div className="flex gap-2">
            <Button variant="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>Previous</Button>
            <Button variant="secondary" disabled={offset + PAGE_SIZE >= total} onClick={() => setOffset(offset + PAGE_SIZE)}>Next</Button>
          </div>
        </div>
      </Card>
    </div>
  );
}
