"""Format-specific text extraction. Every loader returns `Section`s so the chunker
and citations can keep page numbers and headings. Parsing is CPU-bound, so
`load_document` runs it in a worker thread instead of the event loop."""

import asyncio
import io
import re
from dataclasses import dataclass
from html.parser import HTMLParser

import docx
from pypdf import PdfReader

from app.utils.file_validation import DocumentKind
from app.utils.text import normalize_text


@dataclass(frozen=True)
class Section:
    text: str
    title: str | None = None
    page_number: int | None = None


_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")


def load_pdf(content: bytes) -> list[Section]:
    reader = PdfReader(io.BytesIO(content))
    sections: list[Section] = []
    for index, page in enumerate(reader.pages, start=1):
        text = normalize_text(page.extract_text() or "")
        if text:
            sections.append(Section(text=text, page_number=index))
    return sections


def load_docx(content: bytes) -> list[Section]:
    document = docx.Document(io.BytesIO(content))
    sections: list[Section] = []
    current_title: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        text = normalize_text("\n".join(buffer))
        if text:
            sections.append(Section(text=text, title=current_title))
        buffer.clear()

    for paragraph in document.paragraphs:
        style = paragraph.style.name if paragraph.style is not None else ""
        if not paragraph.text.strip():
            continue
        if style.startswith("Heading"):
            flush()
            current_title = paragraph.text.strip()
        else:
            buffer.append(paragraph.text)
    flush()
    return sections


def load_text(content: bytes) -> list[Section]:
    text = normalize_text(content.decode("utf-8"))
    return [Section(text=text)] if text else []


def load_markdown(content: bytes) -> list[Section]:
    """Split on ATX headings so each section carries its heading as its title."""
    sections: list[Section] = []
    title: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        text = normalize_text("\n".join(buffer))
        if text:
            sections.append(Section(text=text, title=title))
        buffer.clear()

    for line in content.decode("utf-8").splitlines():
        match = _MD_HEADING.match(line)
        if match:
            flush()
            title = match.group(2).strip()
            buffer.append(title)
        else:
            buffer.append(line)
    flush()
    return sections


class _HTMLTextExtractor(HTMLParser):
    _SKIP = frozenset({"script", "style", "noscript", "template"})
    _HEADINGS = frozenset({"h1", "h2", "h3", "h4"})
    _BLOCKS = frozenset({"p", "li", "div", "br", "tr", "section", "article"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sections: list[tuple[str | None, list[str]]] = [(None, [])]
        self._skip_depth = 0
        self._in_heading = False
        self._heading_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag in self._HEADINGS:
            self._in_heading = True
            self._heading_parts = []
            self.sections.append((None, []))
        elif tag in self._BLOCKS:
            self.sections[-1][1].append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag in self._HEADINGS and self._in_heading:
            self._in_heading = False
            title = normalize_text(" ".join(self._heading_parts))
            self.sections[-1] = (title or None, [])

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._in_heading:
            self._heading_parts.append(data)
        else:
            self.sections[-1][1].append(data)


def load_html(content: bytes) -> list[Section]:
    parser = _HTMLTextExtractor()
    parser.feed(content.decode("utf-8", errors="replace"))
    parser.close()
    sections: list[Section] = []
    for title, parts in parser.sections:
        text = normalize_text("".join(parts))
        if text:
            sections.append(Section(text=text, title=title))
    return sections


_LOADERS = {
    DocumentKind.PDF: load_pdf,
    DocumentKind.DOCX: load_docx,
    DocumentKind.TXT: load_text,
    DocumentKind.MARKDOWN: load_markdown,
    DocumentKind.HTML: load_html,
}


def load_document_sync(kind: DocumentKind, content: bytes) -> list[Section]:
    return _LOADERS[kind](content)


async def load_document(kind: DocumentKind, content: bytes) -> list[Section]:
    return await asyncio.to_thread(load_document_sync, kind, content)
