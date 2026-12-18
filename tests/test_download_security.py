import httpx
import pytest

from src.web import download


def test_is_allowed_rejects_non_https_and_host_suffix_spoofing():
    assert download.is_allowed("https://scontent.cdninstagram.com/image.jpg")
    assert download.is_allowed("https://instagram.fcdn.net/image.jpg")
    assert not download.is_allowed("http://scontent.cdninstagram.com/image.jpg")
    assert not download.is_allowed("https://cdninstagram.com.attacker.example/image.jpg")
    assert not download.is_allowed("https://instagram.fcdn.net.attacker.example/image.jpg")
    assert not download.is_allowed("https://notfcdn.net/image.jpg")
    assert not download.is_allowed("https://user:pass@scontent.cdninstagram.com/image.jpg")
    assert not download.is_allowed("https://scontent.cdninstagram.com:8443/image.jpg")


def test_fetch_media_rejects_redirect_to_untrusted_host():
    def handler(request):
        return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    with client:
        with pytest.raises(download.DownloadError, match="not on an allowed"):
            download._fetch_media(client, "https://scontent.cdninstagram.com/a.jpg", 1024)


def test_fetch_media_follows_only_validated_cdn_redirects():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if len(seen) == 1:
            return httpx.Response(302, headers={"location": "https://cdninstagram.com/b.jpg"})
        return httpx.Response(200, content=b"image-bytes")

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    with client:
        assert download._fetch_media(client, "https://scontent.cdninstagram.com/a.jpg", 100) == b"image-bytes"
    assert len(seen) == 2


def test_fetch_media_rejects_content_length_over_remaining_budget():
    def handler(request):
        return httpx.Response(200, headers={"content-length": "1000"}, content=b"x")

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    with client:
        with pytest.raises(download.DownloadError, match="remaining archive size"):
            download._fetch_media(client, "https://scontent.cdninstagram.com/a.jpg", 10)


def test_fetch_media_enforces_streamed_byte_limit_without_content_length():
    def handler(request):
        return httpx.Response(200, content=b"x" * 100)

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    with client:
        with pytest.raises(download.DownloadError, match="remaining archive size"):
            download._fetch_media(client, "https://scontent.cdninstagram.com/a.jpg", 10)
