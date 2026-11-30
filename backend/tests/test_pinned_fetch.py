"""URL fetching connects to the validated address, so a second DNS answer cannot redirect the
connection to an internal host (DNS rebinding). Each redirect hop is validated and pinned."""

import httpx
import pytest

from app.core.exceptions import BadRequestError
from app.services.ingestion import fetch_public_url


def _resolver_for(*addresses: str):
    return lambda host: list(addresses)


async def test_connection_goes_to_validated_address_with_original_host_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=b"<p>policy</p>", headers={"content-type": "text/html"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        body = await fetch_public_url(
            client, "https://docs.example.com/refunds", resolver=_resolver_for("93.184.216.34")
        )

    assert body == b"<p>policy</p>"
    assert seen[0].url.host == "93.184.216.34"
    assert seen[0].headers["host"] == "docs.example.com"


async def test_rebinding_to_private_address_is_refused_even_if_first_answer_was_public() -> None:
    """The resolver answers differently on each call. Only one answer is used, and it is the
    one that was validated, so the private answer never becomes the connection target."""
    answers = iter([["93.184.216.34"], ["10.0.0.5"]])
    seen: list[str] = []

    def resolver(host: str) -> list[str]:
        return next(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(200, content=b"ok", headers={"content-type": "text/plain"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await fetch_public_url(client, "https://docs.example.com/", resolver=resolver)

    assert seen == ["93.184.216.34"]


async def test_redirect_hop_is_revalidated_and_pinned() -> None:
    hops: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hops.append(request.url.host)
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "https://cdn.example.com/final"})
        return httpx.Response(200, content=b"done", headers={"content-type": "text/html"})

    def resolver(host: str) -> list[str]:
        return ["93.184.216.34"] if host == "docs.example.com" else ["151.101.1.1"]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        body = await fetch_public_url(client, "https://docs.example.com/start", resolver=resolver)

    assert body == b"done"
    assert hops == ["93.184.216.34", "151.101.1.1"]


async def test_redirect_to_internal_name_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://intranet.example.com/admin"})

    def resolver(host: str) -> list[str]:
        return ["93.184.216.34"] if host == "docs.example.com" else ["192.168.1.10"]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BadRequestError) as info:
            await fetch_public_url(client, "https://docs.example.com/start", resolver=resolver)

    assert info.value.code == "UNSAFE_URL"
