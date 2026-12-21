#!/usr/bin/env python3
"""Generate salted PBKDF2-HMAC-SHA256 passcode hash and session secret for prompt-data.env."""

from __future__ import annotations

import getpass
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.auth import hash_passcode


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--stdin":
        passcode = sys.stdin.read().strip()
    else:
        passcode = getpass.getpass("Enter passcode: ").strip()
    if not passcode:
        print("Error: passcode must not be empty.", file=sys.stderr)
        return 1
    print(f"PROMPT_DATA_PASSCODE_HASH={hash_passcode(passcode)}")
    print(f"PROMPT_DATA_SESSION_SECRET={secrets.token_hex(32)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
