"""Authentication, passcode hashing, signed cookies, and login rate limiting."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from collections import deque

COOKIE_NAME = "prompt_data_session"
DEFAULT_SESSION_TTL_SECONDS = 30 * 24 * 3600  # 30 days
PBKDF2_ITERATIONS = 600_000


def hash_passcode(passcode: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    """Create a salted PBKDF2-HMAC-SHA256 hash string suitable for env storage (shell-safe ':' delimiter)."""
    if not passcode:
        raise ValueError("Passcode must not be empty.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", passcode.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256:{iterations}:{salt.hex()}:{digest.hex()}"


def verify_passcode(passcode: str, stored_hash: str) -> bool:
    """Constant-time verification against a salted PBKDF2 or scrypt hash."""
    if not passcode or not stored_hash:
        return False
    raw = stored_hash.strip()
    sep = ":" if ":" in raw else "$"
    parts = raw.split(sep)
    if len(parts) == 4 and parts[0] == "pbkdf2_sha256":
        try:
            iterations = int(parts[1])
            salt = bytes.fromhex(parts[2])
            expected = bytes.fromhex(parts[3])
        except ValueError:
            return False
        if iterations < 10_000:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", passcode.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(actual, expected)

    if len(parts) == 6 and parts[0] == "scrypt" and hasattr(hashlib, "scrypt"):
        try:
            n_val, r_val, p_val = int(parts[1]), int(parts[2]), int(parts[3])
            salt = bytes.fromhex(parts[4])
            expected = bytes.fromhex(parts[5])
        except ValueError:
            return False
        actual = hashlib.scrypt(
            passcode.encode("utf-8"),
            salt=salt,
            n=n_val,
            r=r_val,
            p=p_val,
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)

    return False


def create_session_token(secret: str, ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS, now: int | None = None) -> str:
    """Generate a compact HMAC-SHA256 signed token containing expiry and nonce."""
    if not secret:
        raise ValueError("Session secret must not be empty.")
    ts = int(time.time()) if now is None else int(now)
    exp = ts + int(ttl_seconds)
    nonce = secrets.token_hex(8)
    payload = f"v1.{exp}.{nonce}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"v1.{exp}.{nonce}.{sig_b64}"


def verify_session_token(token: str, secret: str, now: int | None = None) -> bool:
    """Verify HMAC signature and expiry of a session token."""
    if not token or not secret:
        return False
    parts = token.strip().split(".")
    if len(parts) != 4 or parts[0] != "v1":
        return False
    try:
        exp = int(parts[1])
    except ValueError:
        return False
    ts = int(time.time()) if now is None else int(now)
    if ts >= exp:
        return False
    payload = f"{parts[0]}.{parts[1]}.{parts[2]}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
    return hmac.compare_digest(parts[3], expected_b64)


class LoginRateLimiter:
    """Thread-safe sliding window rate limiter keyed by client IP."""

    def __init__(self, max_failures: int = 10, window_seconds: int = 900) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}

    def _prune(self, dq: deque[float], now: float) -> None:
        cutoff = now - self.window_seconds
        while dq and dq[0] <= cutoff:
            dq.popleft()

    def check_blocked(self, key: str, now: float | None = None) -> int:
        """Return remaining cooldown seconds if blocked, else 0."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            dq = self._failures.get(key)
            if not dq:
                return 0
            self._prune(dq, ts)
            if len(dq) >= self.max_failures:
                retry_after = int(self.window_seconds - (ts - dq[0])) + 1
                return max(1, retry_after)
            return 0

    def record_failure(self, key: str, now: float | None = None) -> int:
        """Record a failed attempt and return current failure count in window."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            dq = self._failures.setdefault(key, deque())
            self._prune(dq, ts)
            dq.append(ts)
            return len(dq)

    def clear(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
