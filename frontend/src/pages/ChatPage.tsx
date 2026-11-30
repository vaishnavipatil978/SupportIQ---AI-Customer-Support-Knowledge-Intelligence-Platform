import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { streamChat } from "@/lib/sse";
import { Badge, Button, Empty, ErrorText, inputClass } from "@/components/ui";
import type { Citation, Confidence, ConversationDetail, ConversationSummary, KnowledgeBase, MessageView, Page, Ticket } from "@/types/api";

interface Pending {
  question: string;
  text: string;
  confidence: Confidence | null;
  citations: Citation[];
  error: string | null;
}

export function ChatPage() {
  const queryClient = useQueryClient();
  const [kbId, setKbId] = useState<string | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<Pending | null>(null);
  const [sendError, setSendError] = useState<unknown>(null);
  const abortRef = useRef<AbortController | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);

  const kbs = useQuery({
    queryKey: ["knowledge-bases"],
    queryFn: () => api<Page<KnowledgeBase>>("/knowledge-bases?limit=100"),
  });
  const conversations = useQuery({
    queryKey: ["conversations"],
    queryFn: () => api<Page<ConversationSummary>>("/conversations?limit=50"),
  });
  const detail = useQuery({
    queryKey: ["conversation", conversationId],
    queryFn: () => api<ConversationDetail>(`/conversations/${conversationId}`),
    enabled: conversationId !== null,
  });

  useEffect(() => {
    if (!kbId && kbs.data?.items[0]) setKbId(kbs.data.items[0].id);
  }, [kbId, kbs.data]);

  useEffect(() => () => abortRef.current?.abort(), []);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [detail.data, pending?.text]);

  const messages: MessageView[] = useMemo(() => detail.data?.messages ?? [], [detail.data]);

  async function send(event: FormEvent) {
    event.preventDefault();
    const question = draft.trim();
    if (!question || !kbId || pending) return;
    setDraft("");
    setSendError(null);
    setPending({ question, text: "", confidence: null, citations: [], error: null });

    const controller = new AbortController();
    abortRef.current = controller;
    let finalConversation = conversationId;
    try {
      await streamChat(
        { knowledge_base_id: kbId, conversation_id: conversationId, message: question },
        (evt) => {
          if (evt.event === "conversation") {
            finalConversation = evt.data.conversation_id;
            setConversationId(evt.data.conversation_id);
          } else if (evt.event === "retrieval") {
            setPending((p) => (p ? { ...p, confidence: evt.data.confidence } : p));
          } else if (evt.event === "token") {
            setPending((p) => (p ? { ...p, text: p.text + evt.data.text } : p));
          } else if (evt.event === "error") {
            setPending((p) => (p ? { ...p, error: evt.data.message } : p));
          } else if (evt.event === "done") {
            setPending((p) => (p ? { ...p, text: evt.data.answer, citations: evt.data.citations, confidence: evt.data.confidence, error: p.error } : p));
          }
        },
        controller.signal,
      );
    } catch (err) {
      if (!controller.signal.aborted) setSendError(err);
    } finally {
      abortRef.current = null;
      setPending(null);
      await queryClient.invalidateQueries({ queryKey: ["conversations"] });
      if (finalConversation) await queryClient.invalidateQueries({ queryKey: ["conversation", finalConversation] });
    }
  }

  function newConversation() {
    abortRef.current?.abort();
    setConversationId(null);
    setPending(null);
    setSendError(null);
  }

  const busy = pending !== null;

  return (
    <div className="flex h-screen">
      <aside className="flex w-64 shrink-0 flex-col border-r border-slate-200 bg-white">
        <div className="space-y-3 p-4">
          <Button className="w-full" onClick={newConversation}>New conversation</Button>
          <label className="block text-xs font-medium text-slate-500">
            Knowledge base
            <select className={`${inputClass} mt-1`} value={kbId ?? ""} onChange={(e) => { setKbId(e.target.value); newConversation(); }}>
              {kbs.data?.items.map((kb) => <option key={kb.id} value={kb.id}>{kb.name}</option>)}
            </select>
          </label>
        </div>
        <nav className="flex-1 overflow-y-auto px-2 pb-4" aria-label="Conversations">
          {conversations.data?.items.length === 0 && <Empty>No conversations yet.</Empty>}
          {conversations.data?.items.map((c) => (
            <button
              key={c.id}
              onClick={() => { setConversationId(c.id); setPending(null); }}
              className={`mb-1 w-full truncate rounded-lg px-3 py-2 text-left text-sm ${c.id === conversationId ? "bg-brand-50 text-brand-700" : "text-slate-700 hover:bg-slate-100"}`}
            >
              {c.title}
            </button>
          ))}
        </nav>
      </aside>

      <section className="flex min-w-0 flex-1 flex-col">
        <div className="flex-1 space-y-5 overflow-y-auto p-6">
          {!kbId && <Empty>No knowledge base is available yet. Ask an administrator to add one.</Empty>}
          {kbId && messages.length === 0 && !pending && (
            <Empty>Ask a question about our policies, shipping, payments, or your account.</Empty>
          )}

          {messages.map((m) => (
            <MessageBubble
              key={m.id}
              message={m}
              conversationId={conversationId ?? detail.data?.id ?? ""}
              onEscalated={() => queryClient.invalidateQueries({ queryKey: ["tickets"] })}
            />
          ))}

          {pending && (
            <>
              <UserBubble text={pending.question} />
              <div className="max-w-3xl">
                <AnswerBox
                  text={pending.text}
                  confidence={pending.confidence}
                  citations={pending.citations}
                  streaming
                  error={pending.error}
                />
              </div>
            </>
          )}
          <ErrorText error={sendError} />
          <div ref={endRef} />
        </div>

        <form onSubmit={send} className="border-t border-slate-200 bg-white p-4">
          <div className="mx-auto flex max-w-3xl gap-2">
            <textarea
              className={`${inputClass} min-h-[44px] resize-none`}
              rows={1}
              maxLength={2000}
              placeholder="Ask a question…"
              aria-label="Your question"
              value={draft}
              disabled={!kbId || busy}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void send(e as unknown as FormEvent);
                }
              }}
            />
            <Button type="submit" disabled={!kbId || busy || !draft.trim()}>Send</Button>
          </div>
        </form>
      </section>
    </div>
  );
}

function UserBubble({ text }: { text: string }) {
  return (
    <div className="ml-auto max-w-xl rounded-2xl rounded-br-sm bg-brand-600 px-4 py-2.5 text-sm text-white">{text}</div>
  );
}

function MessageBubble({ message, conversationId, onEscalated }: {
  message: MessageView;
  conversationId: string;
  onEscalated: () => void;
}) {
  if (message.role === "user") return <UserBubble text={message.content} />;
  return (
    <div className="max-w-3xl">
      <AnswerBox
        text={message.content}
        confidence={message.confidence}
        citations={message.citations}
        fallback={message.fallback}
        incomplete={message.incomplete}
      />
      {!message.incomplete && <Feedback messageId={message.id} initial={message.my_rating} />}
      {message.fallback && <EscalateButton conversationId={conversationId} onDone={onEscalated} />}
    </div>
  );
}

function AnswerBox({ text, confidence, citations, streaming = false, fallback = false, incomplete = false, error = null }: {
  text: string;
  confidence: Confidence | null;
  citations: Citation[];
  streaming?: boolean;
  fallback?: boolean;
  incomplete?: boolean;
  error?: string | null;
}) {
  return (
    <div className="rounded-2xl rounded-bl-sm border border-slate-200 bg-white px-5 py-4 shadow-sm">
      <div className="mb-2 flex items-center gap-2">
        {confidence && <Badge value={confidence} />}
        {streaming && <span className="text-xs text-slate-500">Writing…</span>}
        {incomplete && <span className="text-xs text-amber-600">Answer interrupted</span>}
      </div>
      <p className="prose-answer text-sm leading-relaxed text-slate-800">
        {text || (streaming ? "…" : "")}
      </p>
      {error && <p role="alert" className="mt-2 text-sm text-rose-600">{error}</p>}
      {citations.length > 0 && (
        <div className="mt-4 border-t border-slate-100 pt-3">
          <p className="mb-2 text-xs font-medium text-slate-500">Sources</p>
          <ul className="space-y-1">
            {citations.map((c) => <CitationItem key={c.number} citation={c} />)}
          </ul>
        </div>
      )}
      {fallback && !streaming && (
        <p className="mt-3 text-xs text-slate-500">No matching information was found in the knowledge base.</p>
      )}
    </div>
  );
}

function CitationItem({ citation }: { citation: Citation }) {
  const [open, setOpen] = useState(false);
  const safeUrl = citation.source_url && /^https?:\/\//.test(citation.source_url) ? citation.source_url : null;
  return (
    <li className="text-sm">
      <button type="button" onClick={() => setOpen(!open)} className="text-left text-brand-700 hover:underline" aria-expanded={open}>
        [{citation.number}] {citation.document_name}
        {citation.section_title ? ` — ${citation.section_title}` : ""}
        {citation.page_number ? ` — page ${citation.page_number}` : ""}
      </button>
      {open && (
        <dl className="mt-1 ml-4 grid grid-cols-[auto_1fr] gap-x-3 text-xs text-slate-600">
          <dt>Document</dt><dd>{citation.document_name}</dd>
          {citation.section_title && (<><dt>Section</dt><dd>{citation.section_title}</dd></>)}
          {citation.page_number && (<><dt>Page</dt><dd>{citation.page_number}</dd></>)}
          {safeUrl && (<><dt>Source</dt><dd><a className="text-brand-600 underline" href={safeUrl} target="_blank" rel="noreferrer noopener">{safeUrl}</a></dd></>)}
        </dl>
      )}
    </li>
  );
}

function Feedback({ messageId, initial }: { messageId: string; initial: "helpful" | "not_helpful" | null }) {
  const [rating, setRating] = useState<"helpful" | "not_helpful" | null>(initial);
  const [reason, setReason] = useState("");
  const [comment, setComment] = useState("");
  const [showDetails, setShowDetails] = useState(false);
  const save = useMutation({
    mutationFn: (body: { rating: "helpful" | "not_helpful"; reason?: string; comment?: string }) =>
      api("/feedback", { method: "POST", body: { message_id: messageId, ...body } }),
  });

  function rate(next: "helpful" | "not_helpful") {
    setRating(next);
    setShowDetails(next === "not_helpful");
    if (next === "helpful") save.mutate({ rating: "helpful" });
  }

  return (
    <div className="mt-2 text-xs text-slate-500">
      <div className="flex items-center gap-2">
        <span>Was this helpful?</span>
        <Button variant="ghost" className="px-2 py-1" aria-pressed={rating === "helpful"} onClick={() => rate("helpful")}>👍</Button>
        <Button variant="ghost" className="px-2 py-1" aria-pressed={rating === "not_helpful"} onClick={() => rate("not_helpful")}>👎</Button>
        {save.isSuccess && <span className="text-emerald-600">Thanks for the feedback</span>}
      </div>
      {showDetails && (
        <form
          className="mt-2 flex flex-wrap items-end gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate({ rating: "not_helpful", reason: reason || undefined, comment: comment || undefined });
            setShowDetails(false);
          }}
        >
          <select className={`${inputClass} w-auto`} value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Reason">
            <option value="">Reason (optional)</option>
            <option value="incorrect">Incorrect</option>
            <option value="incomplete">Incomplete</option>
            <option value="unclear">Hard to understand</option>
            <option value="no_source">Missing source</option>
          </select>
          <input className={`${inputClass} w-64`} maxLength={1000} placeholder="Tell us more (optional)" value={comment}
            onChange={(e) => setComment(e.target.value)} aria-label="Comment" />
          <Button type="submit" variant="secondary">Send</Button>
        </form>
      )}
    </div>
  );
}

function EscalateButton({ conversationId, onDone }: { conversationId: string; onDone: () => void }) {
  const [ticket, setTicket] = useState<Ticket | null>(null);
  const [error, setError] = useState<unknown>(null);
  const queryClient = useQueryClient();
  const escalate = useMutation({
    mutationFn: () => api<Ticket>("/tickets", { method: "POST", body: { conversation_id: conversationId } }),
    onSuccess: (created) => {
      setTicket(created);
      onDone();
      void queryClient.invalidateQueries({ queryKey: ["tickets"] });
    },
    onError: (err) => setError(err),
  });
  return (
    <div className="mt-3 space-y-1">
      {ticket ? (
        <p className="text-sm text-emerald-700">A support representative will follow up. Reference: {ticket.id.slice(0, 8)}</p>
      ) : (
        <Button variant="secondary" disabled={escalate.isPending} onClick={() => escalate.mutate()}>
          Talk to a human
        </Button>
      )}
      <ErrorText error={error} />
    </div>
  );
}
