import { NavLink, Outlet } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui";

const linkClass = ({ isActive }: { isActive: boolean }) =>
  `block rounded-lg px-3 py-2 text-sm font-medium ${isActive ? "bg-brand-50 text-brand-700" : "text-slate-600 hover:bg-slate-100"}`;

export function Layout() {
  const { user, hasRole, logout } = useAuth();
  const isAdmin = hasRole("ADMIN");
  const isStaff = hasRole("ADMIN", "SUPPORT_AGENT");

  return (
    <div className="flex min-h-screen">
      <aside className="flex w-60 shrink-0 flex-col border-r border-slate-200 bg-white p-4">
        <div className="mb-6 px-2">
          <p className="text-lg font-semibold text-slate-900">SupportIQ</p>
          <p className="text-xs text-slate-500">Knowledge-grounded support</p>
        </div>

        <nav className="space-y-1" aria-label="Main">
          <NavLink to="/chat" className={linkClass}>Assistant</NavLink>
          <NavLink to="/tickets" className={linkClass}>Support tickets</NavLink>
          {isStaff && <NavLink to="/tickets/queue" className={linkClass}>Escalation queue</NavLink>}
          {isAdmin && (
            <>
              <p className="px-3 pb-1 pt-4 text-xs font-semibold uppercase tracking-wide text-slate-400">Admin</p>
              <NavLink to="/admin/dashboard" className={linkClass}>Dashboard</NavLink>
              <NavLink to="/admin/knowledge" className={linkClass}>Knowledge bases</NavLink>
              <NavLink to="/admin/users" className={linkClass}>Users</NavLink>
            </>
          )}
        </nav>

        <div className="mt-auto space-y-3 border-t border-slate-100 pt-4">
          <div className="px-2 text-xs">
            <p className="font-medium text-slate-800">{user?.full_name}</p>
            <p className="text-slate-500">{user?.email}</p>
            <p className="mt-1 inline-block rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-600">{user?.role}</p>
          </div>
          <Button variant="secondary" className="w-full" onClick={() => void logout()}>Sign out</Button>
        </div>
      </aside>

      <main className="flex-1 overflow-y-auto">
        <Outlet />
      </main>
    </div>
  );
}
