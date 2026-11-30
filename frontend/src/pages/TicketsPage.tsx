import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { Badge, Card, Empty, ErrorText, inputClass } from "@/components/ui";
import type { Page, Ticket, TicketStatus } from "@/types/api";

const STATUSES: TicketStatus[] = ["OPEN", "ASSIGNED", "IN_PROGRESS", "RESOLVED", "CLOSED"];

export function TicketsPage({ queue = false }: { queue?: boolean }) {
  const { hasRole } = useAuth();
  const isStaff = hasRole("ADMIN", "SUPPORT_AGENT");
  const [filter, setFilter] = useState<TicketStatus | "">("");
  const queryClient = useQueryClient();

  // The queue shows work that still needs a person; the customer view shows everything.
  const statusParam = filter ? `&status=${filter}` : "";
  const tickets = useQuery({
    queryKey: ["tickets", queue, filter],
    queryFn: () => api<Page<Ticket>>(`/tickets?limit=100${statusParam}`),
  });
  const visible = (tickets.data?.items ?? []).filter((t) =>
    queue ? t.status === "OPEN" || t.status === "ASSIGNED" || t.status === "IN_PROGRESS" : true,
  );

  const update = useMutation({
    mutationFn: ({ id, body }: { id: string; body: Partial<Pick<Ticket, "status" | "priority">> }) =>
      api<Ticket>(`/tickets/${id}`, { method: "PATCH", body }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["tickets"] }),
  });

  return (
    <div className="mx-auto max-w-5xl space-y-6 p-8">
      <header className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">{queue ? "Escalation queue" : "Support tickets"}</h1>
          <p className="text-sm text-slate-500">
            {queue ? "Conversations that need a human response." : "Requests you have raised with our team."}
          </p>
        </div>
        <select className={`${inputClass} w-44`} value={filter} onChange={(e) => setFilter(e.target.value as TicketStatus | "")}
          aria-label="Filter by status">
          <option value="">All statuses</option>
          {STATUSES.map((s) => <option key={s} value={s}>{s.replace("_", " ")}</option>)}
        </select>
      </header>

      <Card>
        <ErrorText error={tickets.error ?? update.error} />
        {visible.length === 0 && !tickets.isLoading && <Empty>No tickets to show.</Empty>}
        <ul className="divide-y divide-slate-100">
          {visible.map((t) => (
            <li key={t.id} className="flex flex-col gap-2 py-4 md:flex-row md:items-center md:justify-between">
              <div className="min-w-0">
                <p className="truncate font-medium text-slate-900">{t.subject}</p>
                <p className="line-clamp-2 text-sm text-slate-500">{t.summary}</p>
                <p className="mt-1 text-xs text-slate-400">
                  Opened {new Date(t.created_at).toLocaleString()} · Priority {t.priority.toLowerCase()}
                </p>
              </div>
              <div className="flex shrink-0 items-center gap-3">
                <Badge value={t.status} />
                {isStaff && (
                  <select
                    className={`${inputClass} w-auto`}
                    value={t.status}
                    aria-label={`Status for ${t.subject}`}
                    disabled={update.isPending}
                    onChange={(e) => update.mutate({ id: t.id, body: { status: e.target.value as TicketStatus } })}
                  >
                    {STATUSES.map((s) => <option key={s} value={s}>{s.replace("_", " ")}</option>)}
                  </select>
                )}
              </div>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
