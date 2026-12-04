import asyncio
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import commande_ai  # noqa: E402


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    """Resolve every test host to a public address, without network access."""
    monkeypatch.setattr(commande_ai, "_resolve_host", lambda host: {"93.184.216.34"})


class FakeResponse:
    def __init__(self, content=b"", content_type="image/png", status=200, location=None):
        self.content = content
        self.headers = {"Content-Type": content_type}
        if location:
            self.headers["Location"] = location
        self.status_code = status
        self.is_redirect = location is not None
        self.closed = False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise commande_ai.requests.HTTPError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=1):
        for start in range(0, len(self.content), chunk_size):
            yield self.content[start:start + chunk_size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True


def _png_bytes():
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def test_download_image_has_timeout(monkeypatch):
    seen = {}

    def fake_get(url, **kwargs):
        seen.update(kwargs)
        return FakeResponse(_png_bytes())

    monkeypatch.setattr(commande_ai.requests, "get", fake_get)

    assert commande_ai.download_image("https://example.test/image.png") == _png_bytes()
    assert seen["timeout"] == commande_ai.IMAGE_FETCH_TIMEOUT
    assert seen["stream"] is True


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/x.png",
    "http://169.254.169.254/latest/x.png",
    "http://192.168.1.109:3000/x.png",
    "file:///etc/passwd",
])
def test_download_image_rejects_non_public_targets(monkeypatch, url):
    monkeypatch.setattr(commande_ai, "_resolve_host", lambda host: {host})
    monkeypatch.setattr(commande_ai.requests, "get", lambda *a, **k: pytest.fail("must not fetch"))
    with pytest.raises(ValueError):
        commande_ai.download_image(url)


def test_download_image_checks_redirect_targets(monkeypatch):
    def resolve(host):
        return {"10.0.0.5"} if host == "internal.test" else {"93.184.216.34"}

    monkeypatch.setattr(commande_ai, "_resolve_host", resolve)
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        assert kwargs["allow_redirects"] is False
        return FakeResponse(status=302, location="http://internal.test/secret.png")

    monkeypatch.setattr(commande_ai.requests, "get", fake_get)
    with pytest.raises(ValueError):
        commande_ai.download_image("https://example.test/a.png")
    assert calls == ["https://example.test/a.png"]


def test_download_image_enforces_overall_deadline(monkeypatch):
    clock = iter([0, 0] + [100] * 10)  # start, first hop check, then past the deadline in the body
    monkeypatch.setattr(commande_ai.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(commande_ai.requests, "get", lambda *a, **k: FakeResponse(b"x" * 10, "image/png"))
    with pytest.raises(ValueError):
        commande_ai.download_image("https://example.test/slow.png", deadline=30)


def test_download_image_accepts_octet_stream(monkeypatch):
    monkeypatch.setattr(commande_ai.requests, "get", lambda *a, **k: FakeResponse(_png_bytes(), "application/octet-stream"))
    assert commande_ai.download_image("https://example.test/scan.png") == _png_bytes()


def test_improve_image_quality_rejects_huge_images(monkeypatch):
    monkeypatch.setattr(commande_ai, "MAX_IMAGE_PIXELS", 10)
    monkeypatch.setattr(commande_ai.requests, "get", lambda *a, **k: FakeResponse(_png_bytes()))
    with pytest.raises(ValueError):
        commande_ai.improve_image_quality("https://example.test/big.png")


def test_load_discord_token_invalid_json(tmp_path):
    secrets = tmp_path / "secrets.json"
    secrets.write_text("{oops", encoding="utf-8")
    with pytest.raises(ValueError):
        commande_ai._load_discord_token(secrets)


def test_download_image_rejects_non_image(monkeypatch):
    monkeypatch.setattr(
        commande_ai.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(b"<html>", "text/html"),
    )

    with pytest.raises(ValueError, match="image"):
        commande_ai.download_image("https://example.test/page")


def test_download_image_rejects_missing_content_type(monkeypatch):
    monkeypatch.setattr(
        commande_ai.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(b"not an image", ""),
    )

    with pytest.raises(ValueError, match="image"):
        commande_ai.download_image("https://example.test/no-header")


def test_download_image_rejects_oversized_payload(monkeypatch):
    monkeypatch.setattr(
        commande_ai.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(b"x" * 64, "image/png"),
    )

    with pytest.raises(ValueError, match="volumineuse"):
        commande_ai.download_image("https://example.test/big.png", max_bytes=32)


def test_improve_image_quality_returns_jpeg(monkeypatch):
    monkeypatch.setattr(
        commande_ai.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(_png_bytes()),
    )

    result = commande_ai.improve_image_quality("https://example.test/image.png")

    assert result.startswith(b"\xff\xd8")


def test_is_expected_response_only_accepts_same_author_and_channel():
    author = SimpleNamespace(id=1)
    channel = SimpleNamespace(id=2)
    other = SimpleNamespace(id=3)

    assert commande_ai._is_expected_response(
        SimpleNamespace(author=author, channel=channel), author, channel
    )
    assert not commande_ai._is_expected_response(
        SimpleNamespace(author=other, channel=channel), author, channel
    )
    assert not commande_ai._is_expected_response(
        SimpleNamespace(author=author, channel=other), author, channel
    )


def test_devoir_wait_for_filters_author_and_channel(monkeypatch):
    ctx = SimpleNamespace(
        author=SimpleNamespace(id=1),
        channel=SimpleNamespace(id=2),
        send=AsyncMock(),
    )
    seen = {}

    async def fake_wait_for(event, **kwargs):
        seen.update(kwargs)
        raise asyncio.TimeoutError

    monkeypatch.setattr(commande_ai.client, "wait_for", fake_wait_for)

    asyncio.run(commande_ai.devoir.callback(ctx))

    check = seen["check"]
    assert check(SimpleNamespace(author=ctx.author, channel=ctx.channel))
    assert not check(SimpleNamespace(author=SimpleNamespace(id=3), channel=ctx.channel))
    assert not check(SimpleNamespace(author=ctx.author, channel=SimpleNamespace(id=4)))


def test_display_text_sends_the_extracted_text():
    ctx = SimpleNamespace(send=AsyncMock())

    asyncio.run(commande_ai.display_text(ctx, "bonjour"))

    ctx.send.assert_awaited_once()
    embed = ctx.send.await_args.kwargs["embed"]
    assert embed.description == "bonjour"


def test_display_text_handles_empty_text():
    ctx = SimpleNamespace(send=AsyncMock())

    asyncio.run(commande_ai.display_text(ctx, "   "))

    ctx.send.assert_awaited_once_with("Aucun texte détecté dans l'image.")


def test_intents_are_minimal():
    assert commande_ai.intents.message_content is True
    assert commande_ai.intents.presences is False
    assert commande_ai.intents.members is False


def test_load_discord_token_from_explicit_path(tmp_path):
    secrets = tmp_path / "secrets.json"
    secrets.write_text(json.dumps({"discord_bot_token": "test-token"}))

    assert commande_ai._load_discord_token(secrets) == "test-token"


def test_load_discord_token_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        commande_ai._load_discord_token(tmp_path / "missing.json")


mod = commande_ai


def test_split_into_chunks_empty():
    assert mod.split_into_chunks("") == []


def test_split_into_chunks_short():
    assert mod.split_into_chunks("bonjour") == ["bonjour"]


def test_split_into_chunks_respects_limit():
    text = "a" * 4000
    chunks = mod.split_into_chunks(text, limit=1900)
    assert len(chunks) == 3
    assert sum(len(c) for c in chunks) == 4000
    assert all(len(c) <= 1900 for c in chunks)


def test_split_into_chunks_respects_newlines():
    text = "ligne1\nligne2\n" + "x" * 3000
    chunks = mod.split_into_chunks(text, limit=100)
    joined = "".join(chunks)
    assert joined == text


def test_extract_text_from_image_returns_text():
    img = Image.new("RGB", (10, 10), color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    text = mod.extract_text_from_image(buf.getvalue())
    assert isinstance(text, str)


def test_image_extensions_contains_common():
    assert ".png" in mod.IMAGE_EXTENSIONS
    assert ".jpg" in mod.IMAGE_EXTENSIONS
    assert ".jpeg" in mod.IMAGE_EXTENSIONS


def test_download_image_pins_validated_address(monkeypatch):
    seen = {}

    def fake_get(url, **kwargs):
        seen["pins"] = dict(commande_ai._PINNED_HOSTS.hosts)
        return FakeResponse(_png_bytes())

    monkeypatch.setattr(commande_ai.requests, "get", fake_get)
    commande_ai.download_image("https://Example.test./a.png")
    assert seen["pins"] == {"example.test": "93.184.216.34"}
    assert commande_ai._PINNED_HOSTS.hosts is None, "pin cleared after the request"


def test_pinned_connection_uses_validated_ip_and_refuses_others(monkeypatch):
    opened = []
    monkeypatch.setattr(commande_ai, "_original_create_connection", lambda address, *a, **k: opened.append(address) or "sock")
    commande_ai._PINNED_HOSTS.hosts = {"example.test": "93.184.216.34"}
    try:
        assert commande_ai._pinned_create_connection(("EXAMPLE.test", 443)) == "sock"
        assert opened == [("93.184.216.34", 443)], "DNS answer of the check is reused, never re-resolved"
        with pytest.raises(OSError):
            commande_ai._pinned_create_connection(("proxy.local", 3128))  # proxy or rebinding target
    finally:
        commande_ai._PINNED_HOSTS.hosts = None
    commande_ai._pinned_create_connection(("other.test", 80))
    assert opened[-1] == ("other.test", 80), "no pin outside a download"


def test_download_image_rejects_empty_redirect(monkeypatch):
    monkeypatch.setattr(commande_ai.requests, "get", lambda *a, **k: FakeResponse(status=302, location=" "))
    with pytest.raises(ValueError, match="Redirection invalide"):
        commande_ai.download_image("https://example.test/a.png")


def test_download_image_limits_redirects(monkeypatch):
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return FakeResponse(status=302, location=f"/hop{len(calls)}")

    monkeypatch.setattr(commande_ai.requests, "get", fake_get)
    with pytest.raises(ValueError, match="Trop de redirections"):
        commande_ai.download_image("https://example.test/a.png")
    assert len(calls) == commande_ai.MAX_REDIRECTS + 1


def test_download_image_rejects_redirect_to_other_scheme(monkeypatch):
    monkeypatch.setattr(commande_ai.requests, "get", lambda *a, **k: FakeResponse(status=302, location="file:///etc/passwd"))
    with pytest.raises(ValueError, match="http"):
        commande_ai.download_image("https://example.test/a.png")


def test_download_image_caps_hop_timeout_to_remaining_time(monkeypatch):
    clock = iter([0, 25] + [25] * 10)
    monkeypatch.setattr(commande_ai.time, "monotonic", lambda: next(clock))
    seen = {}

    def fake_get(url, **kwargs):
        seen["timeout"] = kwargs["timeout"]
        return FakeResponse(_png_bytes())

    monkeypatch.setattr(commande_ai.requests, "get", fake_get)
    commande_ai.download_image("https://example.test/a.png", deadline=30, timeout=15)
    assert seen["timeout"] == 5


def test_no_key_providers_exist_in_g4f():
    import g4f

    missing = [name for name in commande_ai.NO_KEY_PROVIDERS if not hasattr(g4f.Provider, name)]
    assert not missing, f"providers removed from g4f: {missing}"
