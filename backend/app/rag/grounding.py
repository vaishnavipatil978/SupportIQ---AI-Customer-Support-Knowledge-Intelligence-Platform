"""Grounding: evidence-based confidence, citation validation and conversation memory.

Confidence is derived from retrieval evidence, not from the model's own claim of
certainty. Citations are built only from retrieved chunks; any marker the model
invents is removed. Conversation memory sends a bounded window of recent turns and
expands short follow-up questions with the previous user question for retrieval.
"""

import re
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from app.rag.prompts import ChatMessage
from app.rag.retrieval import RetrievedChunk
from app.utils.text import estimate_tokens


class ConfidenceLevel(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


@dataclass(frozen=True)
class ConfidenceAssessment:
    score: float
    level: ConfidenceLevel


def assess_confidence(sources: list[RetrievedChunk]) -> ConfidenceAssessment:
    """Score = 70% best similarity + 30% corroboration (up to three supporting chunks)."""
    if not sources:
        return ConfidenceAssessment(score=0.0, level=ConfidenceLevel.LOW)
    best = max(source.score for source in sources)
    corroboration = min(len(sources), 3) / 3
    score = round(0.7 * max(best, 0.0) + 0.3 * corroboration, 4)
    if score >= 0.7:
        level = ConfidenceLevel.HIGH
    elif score >= 0.5:
        level = ConfidenceLevel.MEDIUM
    else:
        level = ConfidenceLevel.LOW
    return ConfidenceAssessment(score=score, level=level)


@dataclass(frozen=True)
class Citation:
    number: int
    chunk_id: UUID
    document_id: UUID
    document_name: str
    section_title: str | None
    page_number: int | None
    source_url: str | None
    referenced: bool


_MARKER = re.compile(r"\[(\d{1,3})\]")


class CitationService:
    def validate(self, answer: str, sources: list[RetrievedChunk]) -> tuple[str, list[Citation]]:
        """Remove citation markers that do not match a retrieved source and return the
        citations the answer actually uses. Source numbers are 1-based, as shown to the model."""
        valid_numbers = set(range(1, len(sources) + 1))
        referenced: list[int] = []

        def keep_or_drop(match: re.Match[str]) -> str:
            number = int(match.group(1))
            if number in valid_numbers:
                if number not in referenced:
                    referenced.append(number)
                return match.group(0)
            return ""

        cleaned = _MARKER.sub(keep_or_drop, answer)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        cleaned = re.sub(r"[ \t]+([.,;:])", r"\1", cleaned).strip()

        citations = [
            self._citation(number, sources[number - 1], referenced=True) for number in sorted(referenced)
        ]
        return cleaned, citations

    @staticmethod
    def _citation(number: int, source: RetrievedChunk, *, referenced: bool) -> Citation:
        return Citation(
            number=number,
            chunk_id=source.chunk_id,
            document_id=source.document_id,
            document_name=source.document_name,
            section_title=source.section_title,
            page_number=source.page_number,
            source_url=source.source_url,
            referenced=referenced,
        )


_FOLLOW_UP_WORDS = frozenset({"it", "that", "this", "those", "they", "them", "there", "also", "else", "too"})


def build_retrieval_query(question: str, history: list[ChatMessage]) -> str:
    """Expand a short follow-up ("What about international orders?") with the previous
    user question, so retrieval searches the right topic. Long, self-contained questions
    are used as they are."""
    words = re.findall(r"[a-z']+", question.lower())
    is_follow_up = len(words) <= 6 or bool(_FOLLOW_UP_WORDS & set(words))
    previous_user = next((m.content for m in reversed(history) if m.role == "user"), None)
    if is_follow_up and previous_user:
        return f"{previous_user} {question}"
    return question


def select_history(
    history: list[ChatMessage], *, max_turns: int = 6, max_tokens: int = 800
) -> list[ChatMessage]:
    """Keep the most recent turns that fit within a budget. Older turns are dropped rather
    than summarised, which keeps the prompt bounded and avoids carrying stale claims."""
    window = history[-(max_turns * 2) :]
    selected: list[ChatMessage] = []
    used = 0
    for message in reversed(window):
        cost = estimate_tokens(message.content)
        if used + cost > max_tokens:
            break
        selected.append(message)
        used += cost
    selected.reverse()
    return selected
