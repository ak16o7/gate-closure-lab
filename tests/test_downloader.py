"""Polite downloader on a mocked transport: no network is ever touched."""

import datetime as dt
import hashlib
import zipfile
from collections.abc import Callable
from io import BytesIO
from pathlib import Path

import httpx
import pytest

from gateclosure.ingest.downloader import (
    OFFLINE_ENV,
    OfflineError,
    Outcome,
    PoliteDownloader,
    load_manifest,
)
from gateclosure.ingest.omie_download import download_window
from gateclosure.ingest.sources import (
    SourceSpec,
    latest_versions,
    load_source,
    plan_requests,
)
from omie_synthetic import HTML_404

CONFIG = Path(__file__).resolve().parents[1] / "config"
NOW = dt.datetime(2026, 12, 9, 12, tzinfo=dt.UTC)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def source() -> SourceSpec:
    return load_source("omie", CONFIG)


def make(
    source: SourceSpec, raw: Path, handler: Callable[[httpx.Request], httpx.Response]
) -> tuple[PoliteDownloader, FakeClock, list[str]]:
    calls: list[str] = []
    clock = FakeClock()

    def record(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        clock.now += 0.1  # each request takes 100 ms
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(record))
    downloader = PoliteDownloader(
        source, raw, client=client, clock=clock.clock, sleep=clock.sleep, now=lambda: NOW
    )
    return downloader, clock, calls


def one_day(source: SourceSpec, dataset: str = "marginalpdbc") -> list:  # type: ignore[type-arg]
    return plan_requests(source, dataset, dt.date(2026, 9, 1), dt.date(2026, 9, 3))


def test_requests_are_spaced_by_the_minimum_interval(source: SourceSpec, tmp_path: Path) -> None:
    downloader, clock, calls = make(
        source, tmp_path, lambda r: httpx.Response(200, content=b"X;\r\n*\r\n")
    )
    for request in one_day(source):
        assert downloader.fetch(request) is Outcome.DOWNLOADED
    assert len(calls) == 3
    assert clock.sleeps == pytest.approx([0.9, 0.9])


def test_manifest_records_hash_size_status_and_time(source: SourceSpec, tmp_path: Path) -> None:
    body = b"MARGINALPDBC;\r\n*\r\n"
    downloader, _, _ = make(source, tmp_path, lambda r: httpx.Response(200, content=body))
    request = one_day(source)[0]
    downloader.fetch(request)
    entry = load_manifest(tmp_path)[request.relpath]
    assert entry.sha256 == hashlib.sha256(body).hexdigest()
    assert entry.bytes == len(body)
    assert entry.http_status == 200
    assert entry.fetched_at == NOW
    assert (tmp_path / request.relpath).read_bytes() == body


def test_cached_files_are_not_fetched_again(source: SourceSpec, tmp_path: Path) -> None:
    downloader, _, calls = make(source, tmp_path, lambda r: httpx.Response(200, content=b"A"))
    request = one_day(source)[0]
    assert downloader.fetch(request) is Outcome.DOWNLOADED
    assert downloader.fetch(request) is Outcome.CACHED
    assert downloader.fetch(request, force=True) is Outcome.DOWNLOADED
    assert len(calls) == 2


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404, content=HTML_404, headers={"content-type": "text/html"}),
        httpx.Response(200, content=HTML_404),  # an HTML page served with 200 is not a file
        httpx.Response(200, content=b"  <html><body>maintenance</body></html>"),
    ],
)
def test_html_and_404_are_missing_and_not_stored(
    source: SourceSpec, tmp_path: Path, response: httpx.Response
) -> None:
    downloader, _, _ = make(source, tmp_path, lambda r: response)
    request = one_day(source)[0]
    assert downloader.fetch(request) is Outcome.MISSING
    assert not (tmp_path / request.relpath).exists()
    entry = load_manifest(tmp_path)[request.relpath]
    assert not entry.stored
    assert entry.sha256 is None


def test_transient_errors_are_retried_with_backoff(source: SourceSpec, tmp_path: Path) -> None:
    answers = iter([httpx.Response(503), httpx.Response(502), httpx.Response(200, content=b"ok")])
    downloader, clock, calls = make(source, tmp_path, lambda r: next(answers))
    assert downloader.fetch(one_day(source)[0]) is Outcome.DOWNLOADED
    assert len(calls) == 3
    assert clock.sleeps[0] == source.backoff_base_seconds
    assert clock.sleeps[1] == 2 * source.backoff_base_seconds


def test_persistent_errors_fail_after_the_retry_budget(source: SourceSpec, tmp_path: Path) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout", request=request)

    downloader, _, calls = make(source, tmp_path, boom)
    request = one_day(source)[0]
    assert downloader.fetch(request) is Outcome.FAILED
    assert len(calls) == source.max_retries + 1
    assert load_manifest(tmp_path)[request.relpath].error


def test_offline_mode_refuses_to_fetch(
    source: SourceSpec, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(OFFLINE_ENV, "1")
    downloader, _, calls = make(source, tmp_path, lambda r: httpx.Response(200, content=b"A"))
    with pytest.raises(OfflineError):
        downloader.fetch(one_day(source)[0])
    assert calls == []


def zip_with_sessions(days: list[dt.date]) -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for day in days:
            archive.writestr(f"trades_{day:%Y%m%d}.1", b"x")
    return buffer.getvalue()


def test_window_refetches_newest_and_incomplete_months_only(
    source: SourceSpec, tmp_path: Path
) -> None:
    august = [dt.date(2026, 8, d) for d in range(1, 32)]
    september = [dt.date(2026, 9, d) for d in range(1, 11)]
    july_partial = [dt.date(2026, 7, d) for d in range(1, 20)]
    files = {
        "trades_202607.zip": zip_with_sessions(july_partial),
        "trades_202608.zip": zip_with_sessions(august),
        "trades_202609.zip": zip_with_sessions(september),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.params["filename"]
        if name in files:
            return httpx.Response(200, content=files[name])
        if name.startswith("trades_"):
            return httpx.Response(404, content=HTML_404)
        return httpx.Response(200, content=b"MARGINAL;\r\n*\r\n")

    downloader, _, calls = make(source, tmp_path, handler)
    kwargs = {"start": dt.date(2026, 7, 2), "today": dt.date(2026, 10, 5), "datasets": ["trades"]}
    first = download_window(downloader, source, **kwargs)  # type: ignore[arg-type]
    assert first.latest_session == dt.date(2026, 9, 10)
    assert first.count(Outcome.DOWNLOADED) == 3
    assert first.count(Outcome.MISSING) == 1  # October not published yet

    calls.clear()
    download_window(downloader, source, **kwargs)  # type: ignore[arg-type]
    fetched = sorted(c.split("filename=")[1] for c in calls)
    # July is incomplete, September is the newest month, October is still missing
    assert fetched == ["trades_202607.zip", "trades_202609.zip", "trades_202610.zip"]


def test_daily_files_run_to_the_day_after_the_latest_session(
    source: SourceSpec, tmp_path: Path
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.params["filename"]
        if name == "trades_202609.zip":
            return httpx.Response(
                200, content=zip_with_sessions([dt.date(2026, 9, 1), dt.date(2026, 9, 2)])
            )
        return httpx.Response(200, content=b"MARGINAL;\r\n*\r\n")

    downloader, _, calls = make(source, tmp_path, handler)
    download_window(
        downloader,
        source,
        start=dt.date(2026, 9, 2),
        today=dt.date(2026, 9, 5),
        datasets=["trades", "marginalpdbc"],
    )
    daily = sorted(c.split("filename=")[1] for c in calls if "marginalpdbc" in c)
    assert daily == ["marginalpdbc_20260902.1", "marginalpdbc_20260903.1"]


def test_sample_dataset_fetches_only_the_validation_days(
    source: SourceSpec, tmp_path: Path
) -> None:
    downloader, _, calls = make(
        source, tmp_path, lambda _: httpx.Response(200, content=b"OMIE;totals\r\n")
    )
    days = [dt.date(2026, 9, 2), dt.date(2025, 3, 20)]
    download_window(
        downloader,
        source,
        start=dt.date(2025, 3, 19),
        today=dt.date(2026, 12, 9),
        datasets=["pibcic_tot"],
        sample_days=days,
    )
    fetched = [c.split("filename=")[1] for c in calls]
    assert fetched == ["pibcic_tot_20250320.1", "pibcic_tot_20260902.1"]


def _filenames(calls: list[str]) -> list[str]:
    return [c.split("filename=")[1] for c in calls]


def test_a_missing_first_version_falls_back_to_later_versions(
    source: SourceSpec, tmp_path: Path
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["filename"] == "marginalpdbc_20260902.3":
            return httpx.Response(200, content=b"MARGINAL;\r\n*\r\n")
        return httpx.Response(404, content=HTML_404)

    downloader, _, calls = make(source, tmp_path, handler)
    window = {
        "start": dt.date(2026, 9, 2),
        "today": dt.date(2026, 9, 5),
        "end": dt.date(2026, 9, 2),
        "datasets": ["marginalpdbc"],
    }
    summary = download_window(downloader, source, **window)  # type: ignore[arg-type]
    assert _filenames(calls) == [f"marginalpdbc_20260902.{v}" for v in (1, 2, 3)]
    assert summary.outcomes == {"marginalpdbc/marginalpdbc_20260902.3": Outcome.DOWNLOADED}
    assert (tmp_path / "marginalpdbc" / "marginalpdbc_20260902.3").exists()

    calls.clear()
    again = download_window(downloader, source, **window)  # type: ignore[arg-type]
    assert calls == []
    assert again.outcomes == {"marginalpdbc/marginalpdbc_20260902.3": Outcome.CACHED}


def test_a_file_missing_in_every_version_is_missing(source: SourceSpec, tmp_path: Path) -> None:
    downloader, _, calls = make(source, tmp_path, lambda _: httpx.Response(404, content=HTML_404))
    summary = download_window(
        downloader,
        source,
        start=dt.date(2026, 9, 2),
        today=dt.date(2026, 9, 5),
        end=dt.date(2026, 9, 2),
        datasets=["marginalpdbc"],
    )
    max_version = source.datasets["marginalpdbc"].max_version
    assert len(calls) == max_version
    assert summary.outcomes == {"marginalpdbc/marginalpdbc_20260902.1": Outcome.MISSING}


def test_a_server_failure_stops_the_version_search(source: SourceSpec, tmp_path: Path) -> None:
    downloader, _, calls = make(source, tmp_path, lambda _: httpx.Response(503))
    summary = download_window(
        downloader,
        source,
        start=dt.date(2026, 9, 2),
        today=dt.date(2026, 9, 5),
        end=dt.date(2026, 9, 2),
        datasets=["marginalpdbc"],
    )
    assert set(_filenames(calls)) == {"marginalpdbc_20260902.1"}
    assert summary.outcomes == {"marginalpdbc/marginalpdbc_20260902.1": Outcome.FAILED}


def test_the_build_reads_the_highest_version_of_each_file() -> None:
    names = ["marginalpdbc_20251030.3", "marginalpdbc_20251030.1", "marginalpdbc_20251031.1"]
    names += ["marginalpdbc_20251030.10", "readme.txt"]
    picked = latest_versions(Path(n) for n in names)
    assert [p.name for p in picked] == ["marginalpdbc_20251030.10", "marginalpdbc_20251031.1"]
