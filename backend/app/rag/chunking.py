"""Chunking with metadata. Paragraph-aware packing under a character budget, with a
small overlap between neighbouring chunks, so chunks stay readable and citations can
point to a page or heading."""

from dataclasses import dataclass

from app.rag.loaders import Section
from app.utils.text import estimate_tokens


@dataclass(frozen=True)
class Chunk:
    index: int
    text: str
    section_title: str | None
    page_number: int | None
    char_count: int
    token_count: int


class Chunker:
    def __init__(self, max_chars: int = 900, overlap_chars: int = 120) -> None:
        if max_chars < 100:
            raise ValueError("max_chars must be at least 100")
        if not 0 <= overlap_chars < max_chars:
            raise ValueError("overlap_chars must be >= 0 and smaller than max_chars")
        self.max_chars = max_chars
        self.overlap_chars = overlap_chars

    def chunk_sections(self, sections: list[Section]) -> list[Chunk]:
        chunks: list[Chunk] = []
        for section in sections:
            for text in self._split_text(section.text):
                chunks.append(
                    Chunk(
                        index=len(chunks),
                        text=text,
                        section_title=section.title,
                        page_number=section.page_number,
                        char_count=len(text),
                        token_count=estimate_tokens(text),
                    )
                )
        return chunks

    def _split_text(self, text: str) -> list[str]:
        pieces = [part for paragraph in text.split("\n\n") for part in self._hard_split(paragraph)]
        output: list[str] = []
        current = ""
        for piece in pieces:
            candidate = f"{current}\n\n{piece}" if current else piece
            if len(candidate) <= self.max_chars:
                current = candidate
                continue
            if current:
                output.append(current)
                current = self._with_overlap(current, piece)
            else:
                current = piece
        if current.strip():
            output.append(current.strip())
        return output

    def _hard_split(self, paragraph: str) -> list[str]:
        """Split an over-long paragraph at word boundaries."""
        paragraph = paragraph.strip()
        parts: list[str] = []
        remaining = paragraph
        while len(remaining) > self.max_chars:
            cut = remaining.rfind(" ", 0, self.max_chars)
            if cut <= 0:
                cut = self.max_chars
            parts.append(remaining[:cut].strip())
            remaining = remaining[cut:].strip()
        if remaining:
            parts.append(remaining)
        return parts

    def _with_overlap(self, previous: str, next_piece: str) -> str:
        """Start the next chunk with the tail of the previous one, if it still fits."""
        if self.overlap_chars == 0:
            return next_piece
        tail = previous[-self.overlap_chars :]
        space = tail.find(" ")
        tail = tail[space + 1 :] if space != -1 else ""
        candidate = f"{tail}\n\n{next_piece}" if tail else next_piece
        return candidate if len(candidate) <= self.max_chars else next_piece
