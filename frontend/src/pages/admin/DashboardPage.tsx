import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { Card, Empty, Stat } from "@/components/ui";
import type { Costs, Overview } from "@/types/api";

interface TopQuestion { question: string; count: number }
interface TopDocument { document_name: string; document_id: string | null; citations: number }

const RANGES = [7, 30, 90] as const;

export function DashboardPage() {
  const [days, setDays] = useState<(typeof RANGES)[number]>(30);
  const overview = useQuery({ queryKey: ["analytics", "overview", days], queryFn: () => api<Overview>(`/analytics/overview?days=${days}`) });
  const costs = useQuery({ queryKey: ["analytics", "costs", days], queryFn: () => api<Costs>(`/analytics/costs?days=${days}`) });
  const questions = useQuery({
    queryKey: ["analytics", "questions", days],
    queryFn: () => api<TopQuestion[]>(`/analytics/top-questions?days=${days}&limit=8`),
  });
  const documents = useQuery({
    queryKey: ["analytics", "documents", days],
    queryFn: () => api<TopDocument[]>(`/analytics/top-documents?days=${days}&limit=8`),
  });

  const o = overview.data;
  const feedbackTotal = o ? o.feedback_helpful + o.feedback_not_helpful : 0;

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-8">
      <header className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Dashboard</h1>
          <p className="text-sm text-slate-500">How the assistant is performing for customers.</p>
        </div>
        <div className="inline-flex rounded-lg border border-slate-300 bg-white p-0.5" role="group" aria-label="Date range">
          {RANGES.map((r) => (
            <button key={r} onClick={() => setDays(r)} aria-pressed={days === r}
              className={`rounded-md px-3 py-1.5 text-sm ${days === r ? "bg-brand-600 text-white" : "text-slate-600"}`}>
              {r} days
            </button>
          ))}
        </div>
      </header>

      {o && (
        <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
          <Stat label="Conversations" value={String(o.conversations)} />
          <Stat label="Questions answered" value={String(o.questions_answered)} hint={`${o.unanswered} escalated to fallback`} />
          <Stat label="Avg response time" value={`${Math.round(o.avg_latency_ms)} ms`} hint={`retrieval ${Math.round(o.avg_retrieval_ms)} ms · model ${Math.round(o.avg_llm_ms)} ms`} />
          <Stat label="Escalation rate" value={`${o.escalation_rate_pct}%`} hint={`${o.tickets} tickets`} />
          <Stat label="Tokens used" value={o.total_tokens.toLocaleString()} />
          <Stat label="Estimated cost" value={`$${o.estimated_cost_usd.toFixed(4)}`} />
          <Stat label="Positive feedback" value={`${o.positive_feedback_pct}%`} hint={`${o.feedback_total} ratings`} />
          <Stat label="Negative feedback" value={`${o.negative_feedback_pct}%`} />
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="Feedback mix">
          {feedbackTotal === 0 ? <Empty>No ratings in this period.</Empty> : (
            <div className="space-y-4">
              <Bar label="Helpful" value={o?.feedback_helpful ?? 0} total={feedbackTotal} colour="bg-emerald-500" />
              <Bar label="Not helpful" value={o?.feedback_not_helpful ?? 0} total={feedbackTotal} colour="bg-rose-500" />
            </div>
          )}
        </Card>

        <Card title="Cost by model">
          {costs.data?.by_model.length ? (
            <table className="w-full text-sm">
              <thead className="text-left text-xs uppercase text-slate-500">
                <tr><th className="py-2">Model</th><th className="text-right">Requests</th><th className="text-right">Cost</th></tr>
              </thead>
              <tbody>
                {costs.data.by_model.map((r) => (
                  <tr key={`${r.provider}/${r.model}`} className="border-t border-slate-100">
                    <td className="py-2">{r.provider} / {r.model}</td>
                    <td className="text-right">{r.requests}</td>
                    <td className="text-right">${r.estimated_cost_usd.toFixed(4)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <Empty>No model usage in this period.</Empty>}
        </Card>

        <Card title="Most asked questions">
          {questions.data?.length ? (
            <ol className="space-y-2 text-sm">
              {questions.data.map((q) => (
                <li key={q.question} className="flex justify-between gap-4">
                  <span className="truncate text-slate-700">{q.question}</span>
                  <span className="shrink-0 font-medium text-slate-900">{q.count}</span>
                </li>
              ))}
            </ol>
          ) : <Empty>No questions yet.</Empty>}
        </Card>

        <Card title="Most cited documents">
          {documents.data?.length ? (
            <ol className="space-y-3">
              {documents.data.map((d) => {
                const max = documents.data![0].citations || 1;
                return (
                  <li key={d.document_name + (d.document_id ?? "")}>
                    <div className="mb-1 flex justify-between text-sm">
                      <span className="truncate text-slate-700">{d.document_name}</span>
                      <span className="font-medium">{d.citations}</span>
                    </div>
                    <div className="h-2 rounded bg-slate-100">
                      <div className="h-2 rounded bg-brand-500" style={{ width: `${(d.citations / max) * 100}%` }} />
                    </div>
                  </li>
                );
              })}
            </ol>
          ) : <Empty>No citations yet.</Empty>}
        </Card>
      </div>
    </div>
  );
}

function Bar({ label, value, total, colour }: { label: string; value: number; total: number; colour: string }) {
  const pct = total ? Math.round((value / total) * 100) : 0;
  return (
    <div>
      <div className="mb-1 flex justify-between text-sm">
        <span className="text-slate-700">{label}</span>
        <span className="font-medium">{value} ({pct}%)</span>
      </div>
      <div className="h-3 rounded bg-slate-100">
        <div className={`h-3 rounded ${colour}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}
