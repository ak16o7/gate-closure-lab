"""The polite downloader: the only code in this repository that touches the network.

* At most one request per `min_interval_seconds` (measured between request starts).
* Retries with exponential backoff on timeouts, connection errors, 429 and 5xx.
* A file is stored only if the status is 200 and the body is not an HTML page
  (OMIE answers a missing file with a 404 HTML page).
* Every attempt is appended to `manifest.jsonl` under the raw directory: path, URL,
  HTTP status, sha256, bytes, fetched_at. The latest entry per path wins.
* Setting GATECLOSURE_OFFLINE refuses every request.
* Extra headers (an API token) go with every request but never into the manifest or a log.
"""

import datetime as dt
import hashlib
import os
import time
from collections.abc import Callable, Mapping
from enum import StrEnum
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from gateclosure.ingest.sources import FileRequest, HttpPolicy

OFFLINE_ENV = "GATECLOSURE_OFFLINE"
MANIFEST_NAME = "manifest.jsonl"
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_HTML_PREFIXES = (b"<!doctype", b"<html", b"<?xml", b"<head", b"<body")


class OfflineError(RuntimeError):
    """Raised when a download is attempted while GATECLOSURE_OFFLINE is set."""


class Outcome(StrEnum):
    DOWNLOADED = "downloaded"
    CACHED = "cached"
    MISSING = "missing"
    FAILED = "failed"


class ManifestEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    url: str
    http_status: int | None
    stored: bool
    is_html: bool
    sha256: str | None
    bytes: int | None
    fetched_at: dt.datetime
    error: str | None = None


def is_html(body: bytes, content_type: str | None) -> bool:
    if content_type and "html" in content_type.lower():
        return True
    return body.lstrip()[:16].lower().startswith(_HTML_PREFIXES)


def load_manifest(raw_dir: Path) -> dict[str, ManifestEntry]:
    """Latest manifest entry per relative path."""
    path = raw_dir / MANIFEST_NAME
    entries: dict[str, ManifestEntry] = {}
    if not path.exists():
        return entries
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            entry = ManifestEntry.model_validate_json(line)
            entries[entry.path] = entry
    return entries


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class PoliteDownloader:
    def __init__(
        self,
        source: HttpPolicy,
        raw_dir: Path,
        *,
        headers: Mapping[str, str] | None = None,
        client: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], dt.datetime] = _utc_now,
    ) -> None:
        self._source = source
        self._raw_dir = raw_dir
        self._client = client or httpx.Client(
            headers={"User-Agent": source.user_agent, **(headers or {})},
            timeout=source.timeout_seconds,
            follow_redirects=True,
        )
        self._clock = clock
        self._sleep = sleep
        self._now = now
        self._last_request_at: float | None = None
        self.manifest = load_manifest(raw_dir)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "PoliteDownloader":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def local_path(self, request: FileRequest) -> Path:
        return self._raw_dir / request.relpath

    def is_cached(self, request: FileRequest) -> bool:
        entry = self.manifest.get(request.relpath)
        return bool(entry and entry.stored and self.local_path(request).exists())

    def fetch(self, request: FileRequest, *, force: bool = False) -> Outcome:
        """Fetch one file unless it is cached (or `force`), and record the attempt."""
        if not force and self.is_cached(request):
            return Outcome.CACHED
        if os.environ.get(OFFLINE_ENV):
            raise OfflineError(f"{OFFLINE_ENV} is set; refusing to fetch {request.url}")

        response, error = self._get_with_retries(request.url)
        if response is None:
            self._record(request, status=None, body=None, html=False, error=error)
            return Outcome.FAILED

        body = response.content
        html = is_html(body, response.headers.get("content-type"))
        if response.status_code == httpx.codes.OK and not html and body:
            target = self.local_path(request)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".part")
            tmp.write_bytes(body)
            tmp.replace(target)
            self._record(request, status=response.status_code, body=body, html=False, error=None)
            return Outcome.DOWNLOADED

        self._record(request, status=response.status_code, body=None, html=html, error=None)
        if response.status_code == httpx.codes.NOT_FOUND or html:
            return Outcome.MISSING
        return Outcome.FAILED

    def _wait_for_slot(self) -> None:
        if self._last_request_at is not None:
            elapsed = self._clock() - self._last_request_at
            remaining = self._source.min_interval_seconds - elapsed
            if remaining > 0:
                self._sleep(remaining)
        self._last_request_at = self._clock()

    def _get_with_retries(self, url: str) -> tuple[httpx.Response | None, str | None]:
        error: str | None = None
        for attempt in range(self._source.max_retries + 1):
            if attempt:
                self._sleep(self._source.backoff_base_seconds * 2 ** (attempt - 1))
            self._wait_for_slot()
            try:
                response = self._client.get(url)
            except httpx.TransportError as exc:
                error = f"{type(exc).__name__}: {exc}"
                continue
            if response.status_code in RETRY_STATUSES:
                error = f"HTTP {response.status_code}"
                continue
            return response, None
        return None, error

    def _record(
        self,
        request: FileRequest,
        *,
        status: int | None,
        body: bytes | None,
        html: bool,
        error: str | None,
    ) -> None:
        entry = ManifestEntry(
            path=request.relpath,
            url=request.url,
            http_status=status,
            stored=body is not None,
            is_html=html,
            sha256=hashlib.sha256(body).hexdigest() if body is not None else None,
            bytes=len(body) if body is not None else None,
            fetched_at=self._now(),
            error=error,
        )
        self._raw_dir.mkdir(parents=True, exist_ok=True)
        with (self._raw_dir / MANIFEST_NAME).open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(entry.model_dump_json() + "\n")
        self.manifest[entry.path] = entry
