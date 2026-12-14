"""Local secrets (ESIOS_TOKEN) from a gitignored `.env` file into the environment.

Values are only ever placed in the environment: nothing here prints, logs or returns them.
A variable the environment already defines wins over the file.
"""

import os
import re
from collections.abc import MutableMapping
from pathlib import Path

ENV_FILE = Path(".env")
_LINE = re.compile(r"^\s*(?:export\s+)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?P<value>.*?)\s*$")


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def load_env_file(
    path: Path = ENV_FILE, environ: MutableMapping[str, str] | None = None
) -> tuple[str, ...]:
    """Set each `NAME=value` line of `path` that `environ` does not define yet.

    Blank lines, `#` comments and lines without `=` are skipped. A UTF-8 byte-order mark and
    one pair of surrounding quotes are dropped. Returns the names set, never the values.
    """
    target = os.environ if environ is None else environ
    if not path.is_file():
        return ()
    loaded: list[str] = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        match = _LINE.match(raw)
        if match is None:
            continue
        name, value = match.group("name"), _unquote(match.group("value"))
        if name in target or not value:
            continue
        target[name] = value
        loaded.append(name)
    return tuple(loaded)
