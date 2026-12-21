#!/usr/bin/env python3
"""Public-repository sanitization gate (zero external dependencies, fail-closed)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache"}
TEXT_EXTS = {
    ".md", ".json", ".py", ".html", ".css", ".js", ".mjs",
    ".txt", ".yml", ".yaml", ".sh", ".example", ".toml", ".env",
}

FORBIDDEN_FILES = [
    re.compile(r"^\.env(?:\..+)?$", re.I),
    re.compile(r"\.(?:db|sqlite|sqlite3|pem|key|p12|pfx)$", re.I),
    re.compile(r"\.db-(?:wal|shm)$", re.I),
    re.compile(r"cookie|credentials", re.I),
]

# Split literal prefixes so this scanner never triggers on its own source.
SENSITIVE_RULES = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRI" + r"VATE KEY-----")),
    ("openai_sk_token", re.compile(r"\b" + r"sk-" + r"[A-Za-z0-9]{20,}\b")),
    ("github_token", re.compile(r"\b(?:gh" + r"p_|gh" + r"o_|github_" + r"pat_)[A-Za-z0-9_]{20,}\b")),
    ("wecom_webhook_key", re.compile(r"(?:^|[?&;\s\"'])key=[A-Za-z0-9_-]{12,}")),
    ("feishu_webhook", re.compile(r"open\.fei" + r"shu\.cn/open-apis/bot/v2/hook/[0-9a-fA-F-]{12,}")),
    ("tailscale_ip", re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")),
    ("host_user_path", re.compile(r"/Use" + r"rs/[A-Za-z0-9._-]+/")),
    ("file_uri", re.compile(r"fi" + r"le:///")),
    ("cn_mobile", re.compile(r"(?<![\d.])1[3-9]\d{9}(?![\d.])")),
    ("cn_id_card", re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)")),
    ("internal_brand_1", re.compile(r"sino" + r"safe", re.I)),
    ("internal_brand_2", re.compile(r"claim" + r"agent", re.I)),
    ("internal_host_1", re.compile(r"chexian" + r"-vps", re.I)),
    ("internal_host_2", re.compile(r"chexian" + r"\.cretvalu", re.I)),
    ("internal_user_1", re.compile(r"xue" + r"chenglong", re.I)),
    ("internal_org_1", re.compile("华" + "安")),
    ("internal_prod_1", re.compile("理赔" + "数字管家")),
]


def iter_repo_files(root: Path) -> list[Path]:
    if (root / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                capture_output=True,
                check=True,
            )
            paths: list[Path] = []
            for rel in sorted(x for x in proc.stdout.decode("utf-8", errors="surrogateescape").split("\0") if x):
                p = root / rel
                if p.is_file() and not any(part in SKIP_DIRS for part in p.relative_to(root).parts):
                    paths.append(p)
            return paths
        except (OSError, subprocess.SubprocessError):
            pass

    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for fn in sorted(filenames):
            files.append(Path(dirpath) / fn)
    return files


def main() -> int:
    files = iter_repo_files(ROOT)
    findings: list[str] = []

    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        for pat in FORBIDDEN_FILES:
            if pat.search(path.name) and not path.name.endswith(".example"):
                findings.append(f"[FORBIDDEN-FILE] {rel}")
        if path.suffix.lower() not in TEXT_EXTS and not path.name.endswith(".example"):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for name, rx in SENSITIVE_RULES:
                if rx.search(line):
                    findings.append(f"[SENSITIVE:{name}] {rel}:{lineno}")

    print(f"prompt-data sanitization check ({ROOT}):")
    print(f"  - Files scanned : {len(files)}")
    print(f"  - Findings      : {len(findings)}")
    if findings:
        for item in findings:
            print(" ", item)
        return 1
    print("PASS: repository is clean and ready for public release.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
