"""Bundle Instagram media into a zip, validating redirects and streaming under a byte cap."""
import io
import posixpath
import re
import zipfile
from urllib.parse import unquote, urljoin, urlparse

import httpx

ALLOWED_HOSTS = ("cdninstagram.com", "fbcdn.net", "fcdn.net")
MAX_FILES = 100
MAX_TOTAL_BYTES = 300 * 1024 * 1024
PER_FILE_TIMEOUT = 20.0
MAX_REDIRECTS = 5
CHUNK_SIZE = 64 * 1024
REDIRECTS = {301, 302, 303, 307, 308}


class DownloadError(Exception):
    """The request cannot be served safely."""


def is_allowed(url: str) -> bool:
    try:
        parsed = urlparse(url)
        host, port = (parsed.hostname or "").lower(), parsed.port
    except (TypeError, ValueError):
        return False
    if parsed.scheme != "https" or parsed.username or parsed.password or port not in (None, 443):
        return False
    return any(host == suffix.lstrip(".") or host.endswith(suffix) for suffix in ALLOWED_HOSTS)


def _fetch_media(client: httpx.Client, url: str, max_bytes: int) -> bytes:
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        if not is_allowed(current):
            raise DownloadError("Media URL or redirect is not on an allowed Instagram CDN host.")
        with client.stream("GET", current) as response:
            if response.status_code in REDIRECTS:
                location = response.headers.get("location")
                if not location:
                    raise DownloadError("Redirect has no Location header.")
                if hop >= MAX_REDIRECTS:
                    raise DownloadError("Too many CDN redirects.")
                current = urljoin(str(response.url), location)
                continue
            response.raise_for_status()
            length = response.headers.get("content-length")
            if length:
                try:
                    if int(length) > max_bytes:
                        raise DownloadError("Media item exceeds remaining archive size limit.")
                except ValueError:
                    pass
            chunks, size = [], 0
            for chunk in response.iter_bytes(chunk_size=CHUNK_SIZE):
                size += len(chunk)
                if size > max_bytes:
                    raise DownloadError("Media item exceeds remaining archive size limit.")
                chunks.append(chunk)
            return b"".join(chunks)
    raise DownloadError("Too many CDN redirects.")


def _filename(url: str, index: int, used: set) -> str:
    base = posixpath.basename(unquote(urlparse(url).path)) or "media"
    base = re.sub(r"[^A-Za-z0-9_.-]+", "_", base)[:60]
    if "." not in base:
        base += ".jpg"
    name = f"{index:03d}_{base}"
    while name in used:
        index += 1
        name = f"{index:03d}_{base}"
    used.add(name)
    return name


def build_zip(urls: list) -> tuple:
    allowed = [u for u in urls if isinstance(u, str) and is_allowed(u)]
    skipped = len(urls) - len(allowed)
    unique = list(dict.fromkeys(allowed))
    skipped += max(0, len(unique) - MAX_FILES)
    allowed = unique[:MAX_FILES]
    if not allowed:
        raise DownloadError("No downloadable media: URLs are not on Instagram's CDN.")

    buffer, used, errors = io.BytesIO(), set(), []
    total = saved = 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        with httpx.Client(timeout=PER_FILE_TIMEOUT, follow_redirects=False) as client:
            for index, url in enumerate(allowed, 1):
                remaining = MAX_TOTAL_BYTES - total
                if remaining <= 0:
                    errors.append(f"{url}\n  -> skipped: total archive size limit reached")
                    continue
                try:
                    content = _fetch_media(client, url, remaining)
                except (httpx.HTTPError, DownloadError) as exc:
                    errors.append(f"{url}\n  -> {type(exc).__name__}: {exc}")
                    continue
                total += len(content)
                saved += 1
                archive.writestr(_filename(url, index, used), content)
        if errors:
            archive.writestr("errori.txt", "\n".join(errors))
    return buffer.getvalue(), {"saved": saved, "failed": len(errors), "skipped": skipped, "bytes": total}
