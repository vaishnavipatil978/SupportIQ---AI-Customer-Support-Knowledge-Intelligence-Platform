"""Context construction: choose which retrieved chunks reach the model.

Chunks are taken in relevance order, duplicates are removed, and the total stays
within a token budget, so prompts stay small and cost stays bounded."""

from collections.abc import Sequence

from app.rag.retrieval import RetrievedChunk
from app.utils.text import estimate_tokens, truncate_to_tokens


class ContextBuilder:
    def __init__(self, max_context_tokens: int) -> None:
        if max_context_tokens < 1:
            raise ValueError("max_context_tokens must be positive")
        self.max_context_tokens = max_context_tokens

    def select(self, chunks: Sequence[RetrievedChunk]) -> list[RetrievedChunk]:
        selected: list[RetrievedChunk] = []
        seen_texts: set[str] = set()
        used_tokens = 0
        for chunk in chunks:
            fingerprint = " ".join(chunk.text.split()).lower()
            if fingerprint in seen_texts:
                continue
            cost = estimate_tokens(chunk.text)
            if used_tokens + cost > self.max_context_tokens:
                if not selected:
                    # The best chunk alone exceeds the budget: keep it, truncated, rather
                    # than answering with nothing.
                    selected.append(_truncate(chunk, self.max_context_tokens))
                break
            seen_texts.add(fingerprint)
            selected.append(chunk)
            used_tokens += cost
        return selected


def _truncate(chunk: RetrievedChunk, max_tokens: int) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk.chunk_id,
        document_id=chunk.document_id,
        document_name=chunk.document_name,
        text=truncate_to_tokens(chunk.text, max_tokens),
        score=chunk.score,
        section_title=chunk.section_title,
        page_number=chunk.page_number,
        source_url=chunk.source_url,
    )
