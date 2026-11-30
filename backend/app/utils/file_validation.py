"""Upload validation: extension allow-list, magic-byte verification, size limit and
safe storage names. A file is accepted only if its content matches its extension."""

import io
import re
import zipfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath, PureWindowsPath
from uuid import uuid4

from app.core.exceptions import PayloadTooLargeError, UnsupportedMediaTypeError


class DocumentKind(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    TXT = "txt"
    MARKDOWN = "markdown"
    HTML = "html"


_EXTENSIONS: dict[str, DocumentKind] = {
    ".pdf": DocumentKind.PDF,
    ".docx": DocumentKind.DOCX,
    ".txt": DocumentKind.TXT,
    ".md": DocumentKind.MARKDOWN,
    ".markdown": DocumentKind.MARKDOWN,
    ".html": DocumentKind.HTML,
    ".htm": DocumentKind.HTML,
}

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]")


@dataclass(frozen=True)
class ValidatedUpload:
    kind: DocumentKind
    display_name: str
    storage_name: str


def sanitize_filename(raw: str) -> str:
    """Strip any directory components and characters outside a conservative set."""
    base = PureWindowsPath(PurePosixPath(raw.replace("\\", "/")).name).name
    cleaned = _SAFE_NAME.sub("_", base).strip(" .")
    return cleaned[:200] or "document"


def validate_upload(filename: str, content: bytes, max_bytes: int) -> ValidatedUpload:
    if len(content) > max_bytes:
        raise PayloadTooLargeError(f"File exceeds the {max_bytes // (1024 * 1024)} MB limit")
    if not content:
        raise UnsupportedMediaTypeError("The uploaded file is empty")

    display = sanitize_filename(filename)
    suffix = PurePosixPath(display.lower()).suffix
    kind = _EXTENSIONS.get(suffix)
    if kind is None:
        raise UnsupportedMediaTypeError("File type is not supported")

    if not _signature_matches(kind, content):
        raise UnsupportedMediaTypeError("File content does not match its extension")

    storage_name = f"{uuid4().hex}{suffix}"
    return ValidatedUpload(kind=kind, display_name=display, storage_name=storage_name)


def _signature_matches(kind: DocumentKind, content: bytes) -> bool:
    if kind is DocumentKind.PDF:
        return content.startswith(b"%PDF-")
    if kind is DocumentKind.DOCX:
        if not content.startswith(b"PK\x03\x04"):
            return False
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                return "word/document.xml" in archive.namelist()
        except zipfile.BadZipFile:
            return False
    # Text formats: must be valid UTF-8 without binary control bytes.
    if b"\x00" in content:
        return False
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True
