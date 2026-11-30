import type { ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { Layout } from "@/components/Layout";
import { useAuth } from "@/lib/auth";
import type { Role } from "@/types/api";
import { LoginPage } from "@/pages/LoginPage";
import { ChatPage } from "@/pages/ChatPage";
import { TicketsPage } from "@/pages/TicketsPage";
import { DashboardPage } from "@/pages/admin/DashboardPage";
import { KnowledgePage } from "@/pages/admin/KnowledgePage";
import { UsersPage } from "@/pages/admin/UsersPage";

function RequireAuth({ children, roles }: { children: ReactNode; roles?: Role[] }) {
  const { user, ready, hasRole } = useAuth();
  if (!ready) return <p className="p-10 text-sm text-slate-500">Loading…</p>;
  if (!user) return <Navigate to="/login" replace />;
  if (roles && !hasRole(...roles)) return <Navigate to="/chat" replace />;
  return <>{children}</>;
}

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route element={<RequireAuth><Layout /></RequireAuth>}>
        <Route path="/chat" element={<ChatPage />} />
        <Route path="/tickets" element={<TicketsPage />} />
        <Route path="/tickets/queue" element={<RequireAuth roles={["ADMIN", "SUPPORT_AGENT"]}><TicketsPage queue /></RequireAuth>} />
        <Route path="/admin/dashboard" element={<RequireAuth roles={["ADMIN"]}><DashboardPage /></RequireAuth>} />
        <Route path="/admin/knowledge" element={<RequireAuth roles={["ADMIN"]}><KnowledgePage /></RequireAuth>} />
        <Route path="/admin/users" element={<RequireAuth roles={["ADMIN"]}><UsersPage /></RequireAuth>} />
      </Route>
      <Route path="*" element={<Navigate to="/chat" replace />} />
    </Routes>
  );
}
