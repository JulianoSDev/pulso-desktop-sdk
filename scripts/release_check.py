#!/usr/bin/env python3
"""Conservative source-tree preflight; prints only paths/lines, never token values."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

TOKEN_PATTERNS = (
    re.compile(r"BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY"),
    re.compile(r"gsk_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{25,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{35}"),
)
LOCAL_PATH = re.compile(r"[A-Za-z]:\\Users\\[^\\]+\\", re.IGNORECASE)
FORBIDDEN_SUFFIXES = {".pem", ".key", ".pfx", ".p12", ".dmp", ".sqlite", ".sqlite3", ".db", ".log", ".exe", ".dll"}
FORBIDDEN_PARTS = {".venv", "venv", "world_model", ".runtime", "qa_reports", "qa-reports", "__pycache__"}


def classify(path: str, line: str) -> list[str]:
    findings = []
    if any(p.search(line) for p in TOKEN_PATTERNS):
        findings.append("credential-like text")
    if LOCAL_PATH.search(line):
        findings.append("machine-specific user path")
    return findings


def main() -> int:
    output = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT
    )
    names = sorted({part.decode("utf-8") for part in output.split(b"\0") if part})
    findings = []
    for name in names:
        file = ROOT / name
        if not file.exists():
            continue
        if file.is_symlink() or not file.resolve().is_relative_to(ROOT):
            findings.append((name, 0, "symlink or out-of-tree file"))
            continue
        if (file.name.startswith(".env") and file.name != ".env.example") or (
            file.suffix.lower() in FORBIDDEN_SUFFIXES
        ) or name.startswith("benchmarks/reports/") or any(part in FORBIDDEN_PARTS for part in Path(name).parts) or (
            file.name.startswith("session_") and file.suffix == ".jsonl"
        ):
            findings.append((name, 0, "sensitive/generated path"))
        try:
            data = file.read_text(encoding="utf-8-sig")
        except (UnicodeError, OSError):
            findings.append((name, 0, "non-text or unreadable file; manual review"))
            continue
        for number, line in enumerate(data.splitlines(), 1):
            findings.extend((name, number, reason) for reason in classify(name, line))
    for file, number, reason in findings:
        print(f"{file}:{number}: {reason}")
    print(f"Scanned {len(names)} tracked/non-ignored paths; {len(findings)} finding(s).")
    print("This shallow scan is not a substitute for full history, dependency, or manual security review.")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
