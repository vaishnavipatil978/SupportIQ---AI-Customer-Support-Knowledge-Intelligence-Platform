import io
import zipfile

import pytest

from app.core.exceptions import (
    AppError,
    BadRequestError,
    PayloadTooLargeError,
    UnsupportedMediaTypeError,
)
from app.utils.file_validation import DocumentKind, sanitize_filename, validate_upload
from app.utils.text import estimate_tokens, normalize_text, truncate_to_tokens
from app.utils.url_guard import is_public_address, validate_public_url


def _docx_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "<w:document/>")
    return buffer.getvalue()


# --- text ------------------------------------------------------------------


def test_normalize_repairs_hyphenation_and_whitespace() -> None:
    raw = "Refunds are proc-\r\nessed   within\x00 five\n\n\n\ndays."
    assert normalize_text(raw) == "Refunds are processed within five\n\ndays."


def test_token_estimate_and_truncation_respect_budget() -> None:
    text = "word " * 400
    assert estimate_tokens(text) == 500
    assert estimate_tokens(truncate_to_tokens(text, 50)) <= 50


# --- filenames & uploads ---------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("../../etc/passwd.pdf", "passwd.pdf"),
        ("..\\..\\windows\\system32\\evil.exe.pdf", "evil.exe.pdf"),
        ("policy; rm -rf.txt", "policy_ rm -rf.txt"),
        ("   .hidden", "hidden"),
    ],
)
def test_sanitize_filename_removes_path_components(raw: str, expected: str) -> None:
    assert sanitize_filename(raw) == expected


def test_valid_text_upload_is_accepted_with_generated_storage_name() -> None:
    result = validate_upload("refunds.md", b"# Refunds\n\nWithin 30 days.", max_bytes=1000)

    assert result.kind is DocumentKind.MARKDOWN
    assert result.display_name == "refunds.md"
    assert result.storage_name.endswith(".md")
    assert result.storage_name != "refunds.md"


def test_pdf_and_docx_signatures_are_verified() -> None:
    assert validate_upload("a.pdf", b"%PDF-1.4 body", max_bytes=1000).kind is DocumentKind.PDF
    assert validate_upload("a.docx", _docx_bytes(), max_bytes=1000).kind is DocumentKind.DOCX


def test_executable_renamed_to_pdf_is_rejected() -> None:
    with pytest.raises(UnsupportedMediaTypeError):
        validate_upload("invoice.pdf", b"MZ\x90\x00 not a pdf", max_bytes=1000)


def test_docx_extension_without_word_payload_is_rejected() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("payload.bin", "x")
    with pytest.raises(UnsupportedMediaTypeError):
        validate_upload("a.docx", buffer.getvalue(), max_bytes=1000)


def test_binary_content_in_text_file_is_rejected() -> None:
    with pytest.raises(UnsupportedMediaTypeError):
        validate_upload("notes.txt", b"hello\x00world", max_bytes=1000)


def test_unknown_extension_is_rejected() -> None:
    with pytest.raises(UnsupportedMediaTypeError):
        validate_upload("script.exe", b"hello", max_bytes=1000)


def test_oversized_upload_is_rejected() -> None:
    with pytest.raises(PayloadTooLargeError):
        validate_upload("a.txt", b"x" * 2000, max_bytes=1000)


def test_empty_upload_is_rejected() -> None:
    with pytest.raises(UnsupportedMediaTypeError):
        validate_upload("a.txt", b"", max_bytes=1000)


# --- SSRF guard ------------------------------------------------------------


def _resolve_to(*addresses: str):
    return lambda host: list(addresses)


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.1.2.3", "192.168.0.5", "172.16.4.4", "169.254.169.254", "0.0.0.0", "224.0.0.1", "::1",
     "fc00::1", "fe80::1", "::ffff:127.0.0.1", "::ffff:10.0.0.7"],
)
def test_non_public_addresses_are_not_public(address: str) -> None:
    assert is_public_address(address) is False


def test_public_address_is_accepted() -> None:
    assert validate_public_url("https://docs.example.com/policy", resolver=_resolve_to("93.184.216.34")) == [
        "93.184.216.34"
    ]


def test_dns_name_resolving_to_metadata_endpoint_is_rejected() -> None:
    with pytest.raises(BadRequestError) as info:
        validate_public_url("http://evil.example.com/", resolver=_resolve_to("169.254.169.254"))
    assert info.value.code == "UNSAFE_URL"


def test_mixed_resolution_is_rejected_if_any_address_is_private() -> None:
    with pytest.raises(BadRequestError):
        validate_public_url("https://x.example.com", resolver=_resolve_to("93.184.216.34", "10.0.0.1"))


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/a",
        "gopher://example.com/",
        "http://user:pass@example.com/",
        "http://example.com:8080/",
        "https://",
        "http://[::1",
    ],
)
def test_disallowed_urls_are_rejected(url: str) -> None:
    with pytest.raises(AppError):
        validate_public_url(url, resolver=_resolve_to("93.184.216.34"))


def test_ip_literal_is_checked_without_dns() -> None:
    def resolver_must_not_run(host: str) -> list[str]:
        raise AssertionError("IP literals must not be resolved")

    with pytest.raises(BadRequestError):
        validate_public_url("http://127.0.0.1/admin", resolver=resolver_must_not_run)
