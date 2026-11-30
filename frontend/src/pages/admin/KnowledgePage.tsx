import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, formData } from "@/lib/api";
import { Badge, Button, Card, Empty, ErrorText, Field, inputClass } from "@/components/ui";
import type { Document, KnowledgeBase, Page } from "@/types/api";

export function KnowledgePage() {
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [newDescription, setNewDescription] = useState("");
  const [url, setUrl] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<unknown>(null);

  const kbs = useQuery({
    queryKey: ["knowledge-bases"],
    queryFn: () => api<Page<KnowledgeBase>>("/knowledge-bases?limit=100"),
  });

  const documents = useQuery({
    queryKey: ["documents", selected],
    queryFn: () => api<Page<Document>>(`/knowledge-bases/${selected}/documents?limit=100`),
    enabled: selected !== null,
    // Poll while anything is still being processed, so the status moves to READY or FAILED.
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      return items.some((d) => d.status === "PENDING" || d.status === "PROCESSING") ? 2000 : false;
    },
  });

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["documents", selected] });
    void queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
  };

  const createKb = useMutation({
    mutationFn: () => api<KnowledgeBase>("/knowledge-bases", { method: "POST", body: { name: newName, description: newDescription || null } }),
    onSuccess: (kb) => {
      setNewName("");
      setNewDescription("");
      setSelected(kb.id);
      void queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
    },
    onError: setError,
  });

  const uploadFile = useMutation({
    mutationFn: (upload: File) => {
      const form = new FormData();
      form.append("file", upload);
      return formData(`/knowledge-bases/${selected}/documents`, form);
    },
    onSuccess: () => { setFile(null); refresh(); },
    onError: setError,
  });

  const ingestUrl = useMutation({
    mutationFn: () => api(`/knowledge-bases/${selected}/documents/url`, { method: "POST", body: { url } }),
    onSuccess: () => { setUrl(""); refresh(); },
    onError: setError,
  });

  const remove = useMutation({
    mutationFn: (id: string) => api(`/knowledge-bases/${selected}/documents/${id}`, { method: "DELETE" }),
    onSuccess: refresh,
    onError: setError,
  });

  function submitCreate(event: FormEvent) {
    event.preventDefault();
    setError(null);
    createKb.mutate();
  }

  function submitUpload(event: FormEvent) {
    event.preventDefault();
    if (file) {
      setError(null);
      uploadFile.mutate(file);
    }
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-8">
      <header>
        <h1 className="text-xl font-semibold text-slate-900">Knowledge bases</h1>
        <p className="text-sm text-slate-500">Documents here are the only source the assistant answers from.</p>
      </header>

      <div className="grid gap-6 lg:grid-cols-3">
        <Card title="Knowledge bases" className="lg:col-span-1">
          <ul className="space-y-1">
            {kbs.data?.items.length === 0 && <Empty>None yet. Create one below.</Empty>}
            {kbs.data?.items.map((kb) => (
              <li key={kb.id}>
                <button onClick={() => setSelected(kb.id)}
                  className={`w-full rounded-lg px-3 py-2 text-left text-sm ${kb.id === selected ? "bg-brand-50 text-brand-700" : "text-slate-700 hover:bg-slate-100"}`}>
                  <span className="font-medium">{kb.name}</span>
                  <span className="block text-xs text-slate-500">version {kb.version}</span>
                </button>
              </li>
            ))}
          </ul>
          <form onSubmit={submitCreate} className="mt-6 space-y-3 border-t border-slate-100 pt-4">
            <Field label="New knowledge base">
              <input className={inputClass} required maxLength={120} value={newName} onChange={(e) => setNewName(e.target.value)} />
            </Field>
            <Field label="Description (optional)">
              <input className={inputClass} maxLength={2000} value={newDescription} onChange={(e) => setNewDescription(e.target.value)} />
            </Field>
            <Button type="submit" variant="secondary" className="w-full" disabled={createKb.isPending}>Create</Button>
          </form>
        </Card>

        <div className="space-y-6 lg:col-span-2">
          {selected === null ? (
            <Card><Empty>Select a knowledge base to manage its documents.</Empty></Card>
          ) : (
            <>
              <Card title="Add content">
                <div className="grid gap-6 md:grid-cols-2">
                  <form onSubmit={submitUpload} className="space-y-3">
                    <Field label="Upload PDF, DOCX, TXT, Markdown or HTML">
                      <input type="file" accept=".pdf,.docx,.txt,.md,.markdown,.html,.htm" className="block w-full text-sm"
                        onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
                    </Field>
                    <Button type="submit" disabled={!file || uploadFile.isPending}>Upload</Button>
                  </form>
                  <form onSubmit={(e) => { e.preventDefault(); setError(null); ingestUrl.mutate(); }} className="space-y-3">
                    <Field label="Or import a public web page">
                      <input className={inputClass} type="url" required placeholder="https://" value={url} onChange={(e) => setUrl(e.target.value)} />
                    </Field>
                    <Button type="submit" variant="secondary" disabled={!url || ingestUrl.isPending}>Import page</Button>
                  </form>
                </div>
                <div className="mt-4"><ErrorText error={error} /></div>
              </Card>

              <Card title="Documents" actions={documents.isFetching ? <span className="text-xs text-slate-400">Updating…</span> : null}>
                {documents.data?.items.length === 0 && <Empty>No documents yet.</Empty>}
                <table className="w-full text-sm">
                  <thead className="text-left text-xs uppercase text-slate-500">
                    <tr><th className="py-2">Name</th><th>Status</th><th className="text-right">Chunks</th><th /></tr>
                  </thead>
                  <tbody>
                    {documents.data?.items.map((d) => (
                      <tr key={d.id} className="border-t border-slate-100 align-top">
                        <td className="py-3 pr-3">
                          <p className="font-medium text-slate-800">{d.name}</p>
                          {d.error_message && <p className="text-xs text-rose-600">{d.error_message}</p>}
                          {(d.status === "PROCESSING" || d.status === "PENDING") && (
                            <div className="mt-2 h-1.5 w-40 rounded bg-slate-100">
                              <div className="h-1.5 rounded bg-brand-500 transition-all" style={{ width: `${d.progress}%` }} />
                            </div>
                          )}
                        </td>
                        <td><Badge value={d.status} /></td>
                        <td className="text-right">{d.chunk_count}</td>
                        <td className="text-right">
                          <Button variant="ghost" onClick={() => remove.mutate(d.id)} disabled={remove.isPending}>Delete</Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </Card>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
