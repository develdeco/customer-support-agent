"""Fail on em dashes, Windows home paths and non-example emails in tracked text files.

Usage: uv run python scripts/check_text.py
Exit code 1 when any violation is found; each is printed as path:line: reason.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

EXCLUDED_NAMES = {"uv.lock", "package-lock.json"}
EM_DASH = chr(0x2014)
WINDOWS_HOME = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s]+", re.IGNORECASE)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}")
ALLOWED_EMAIL_DOMAINS = {"example.com", "example.net", "example.org", "users.noreply.github.com"}


def tracked_files(root: Path) -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z"],  # noqa: S607
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    return [root / p for p in out.split("\0") if p]


def check_text(text: str) -> list[tuple[int, str]]:
    problems: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if EM_DASH in line:
            problems.append((lineno, "em dash character"))
        if WINDOWS_HOME.search(line):
            problems.append((lineno, "Windows home path"))
        for match in EMAIL.finditer(line):
            domain = match.group(0).rsplit("@", 1)[1].lower()
            if not any(domain == d or domain.endswith("." + d) for d in ALLOWED_EMAIL_DOMAINS):
                problems.append((lineno, f"non-example email domain: {domain}"))
    return problems


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    failures = 0
    for path in tracked_files(root):
        if path.name in EXCLUDED_NAMES or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # binary file
        for lineno, reason in check_text(text):
            print(f"{path.relative_to(root).as_posix()}:{lineno}: {reason}")
            failures += 1
    if failures:
        print(f"\n{failures} violation(s)")
        return 1
    print("check_text: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
