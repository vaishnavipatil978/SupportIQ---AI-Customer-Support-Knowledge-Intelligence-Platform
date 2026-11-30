"""Server-Sent Events framing. Pure functions so the wire format is unit-tested."""

import json
from typing import Any


def format_event(event: str, data: dict[str, Any]) -> str:
    """Encode one SSE message. JSON is single-line, so no embedded newline can split a
    frame; the event name is restricted to a safe token."""
    if not event.replace("_", "").isalnum():
        raise ValueError("SSE event name must be alphanumeric or underscore")
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"
