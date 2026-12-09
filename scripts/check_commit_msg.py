"""commit-msg hook: Conventional Commits subject, no attribution trailers.

Usage: python scripts/check_commit_msg.py <path to the commit message file>
"""

import re
import sys
from pathlib import Path

ALLOWED_TYPES = ("feat", "fix", "test", "docs", "refactor", "chore")
MAX_SUBJECT_LENGTH = 72

_SUBJECT = re.compile(rf"^(?:{'|'.join(ALLOWED_TYPES)})(?:\([a-z0-9_./-]+\))?!?: \S.*$")
_FORBIDDEN = (
    (re.compile(r"^\s*co-authored-by\s*:", re.IGNORECASE | re.MULTILINE), "Co-Authored-By trailer"),
    (re.compile(r"\bgenerated (?:with|by)\b", re.IGNORECASE), "'Generated with/by' line"),
)
_EXEMPT_PREFIXES = ("Merge ", 'Revert "', "fixup! ", "squash! ")


def check_message(message: str) -> list[str]:
    """Return the problems with a commit message; an empty list means it is acceptable."""
    lines = [line for line in message.splitlines() if not line.startswith("#")]
    while lines and not lines[0].strip():
        lines.pop(0)
    subject = lines[0] if lines else ""
    if subject.startswith(_EXEMPT_PREFIXES):
        return []

    problems: list[str] = []
    if not _SUBJECT.match(subject):
        problems.append(
            f"subject must look like '<type>[(scope)]: <summary>' with type in {ALLOWED_TYPES}"
        )
    if len(subject) > MAX_SUBJECT_LENGTH:
        problems.append(f"subject is {len(subject)} characters; keep it to {MAX_SUBJECT_LENGTH}")
    body = "\n".join(lines)
    problems.extend(f"remove the {label}" for pattern, label in _FORBIDDEN if pattern.search(body))
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        sys.stderr.write("usage: check_commit_msg.py <commit message file>\n")
        return 2
    problems = check_message(Path(argv[0]).read_text(encoding="utf-8"))
    for problem in problems:
        sys.stderr.write(f"commit message: {problem}\n")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
