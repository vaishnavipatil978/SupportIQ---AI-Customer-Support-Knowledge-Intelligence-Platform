import { ApiError, currentAccessToken, refreshSession } from "@/lib/api";
import type { StreamEvent } from "@/types/api";

/**
 * Reads the chat stream. EventSource cannot send a POST body or an Authorization header,
 * so the stream is read with fetch and split into SSE frames by hand.
 */
export async function streamChat(
  body: { knowledge_base_id: string; conversation_id?: string | null; message: string },
  onEvent: (event: StreamEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const send = () =>
    fetch("/api/v1/chat/stream", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
        ...(currentAccessToken() ? { Authorization: `Bearer ${currentAccessToken()}` } : {}),
      },
      body: JSON.stringify(body),
      signal,
    });

  let response = await send();
  if (response.status === 401 && (await refreshSession())) response = await send();
  if (!response.ok || !response.body) {
    const payload = await response.json().catch(() => null);
    const error = payload?.error;
    throw new ApiError(response.status, error?.code ?? "HTTP_ERROR", error?.message ?? "Request failed");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let boundary = buffer.indexOf("\n\n");
    while (boundary !== -1) {
      const frame = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const parsed = parseFrame(frame);
      if (parsed) onEvent(parsed);
      boundary = buffer.indexOf("\n\n");
    }
  }
}

function parseFrame(frame: string): StreamEvent | null {
  let name: string | null = null;
  let data: string | null = null;
  for (const line of frame.split("\n")) {
    if (line.startsWith("event: ")) name = line.slice(7);
    else if (line.startsWith("data: ")) data = line.slice(6);
  }
  if (!name || data === null) return null;
  return { event: name, data: JSON.parse(data) } as StreamEvent;
}
