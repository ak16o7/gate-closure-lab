"""The commit-msg hook enforces Conventional Commits and rejects attribution trailers."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_commit_msg.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_commit_msg", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hook = _load()


@pytest.mark.parametrize(
    "message",
    [
        "feat: add polite downloader",
        "fix(ingest): parse midnight timestamps without a time part\n\nBody text.",
        "chore!: drop python 3.11",
        "# comment line\ntest: cover A/B contract labels",
        'Revert "feat: something"',
    ],
)
def test_accepts_conventional_messages(message: str) -> None:
    assert hook.check_message(message) == []


@pytest.mark.parametrize(
    "message",
    [
        "Add downloader",
        "feature: add downloader",
        "feat:missing space",
        "feat: " + "x" * 80,
        "feat: ok\n\nCo-Authored-By: Someone <someone@example.com>",
        "docs: ok\n\nGenerated with some tool",
    ],
)
def test_rejects_bad_messages(message: str) -> None:
    assert hook.check_message(message) != []


def test_main_reads_the_message_file(tmp_path: Path) -> None:
    good = tmp_path / "good"
    good.write_text("feat: scaffold\n", encoding="utf-8")
    bad = tmp_path / "bad"
    bad.write_text("scaffold\n", encoding="utf-8")
    assert hook.main([str(good)]) == 0
    assert hook.main([str(bad)]) == 1
    assert hook.main([]) == 2
