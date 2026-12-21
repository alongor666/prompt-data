#!/usr/bin/env python3
"""Zero-dependency HTTP server for Prompt Data workbench."""

from __future__ import annotations

import json
import mimetypes
import os
import secrets
import sys
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.auth import (
    COOKIE_NAME,
    DEFAULT_SESSION_TTL_SECONDS,
    LoginRateLimiter,
    create_session_token,
    verify_passcode,
    verify_session_token,
)
from backend.db import PromptStore

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG_PATH = ROOT_DIR / "data" / "catalog.json"
DEFAULT_FRONTEND_DIR = ROOT_DIR / "frontend"
DEFAULT_DB_PATH = ROOT_DIR / "data" / "local_state.db"
APP_VERSION = "1.0.0"

STATIC_MIME_MAP = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
    ".ico": "image/x-icon",
}


class AppConfig:
    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 4319,
        base_path: str = "",
        db_path: str | Path = DEFAULT_DB_PATH,
        catalog_path: str | Path = DEFAULT_CATALOG_PATH,
        frontend_dir: str | Path = DEFAULT_FRONTEND_DIR,
        passcode_hash: str = "",
        session_secret: str = "",
        dev_no_auth: bool = False,
        cookie_secure: bool = False,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.base_path = self._normalize_base_path(base_path)
        self.db_path = Path(db_path)
        self.catalog_path = Path(catalog_path)
        self.frontend_dir = Path(frontend_dir)
        self.passcode_hash = passcode_hash.strip()
        self.session_secret = session_secret.strip()
        self.dev_no_auth = bool(dev_no_auth)
        self.cookie_secure = bool(cookie_secure)

        if not self.dev_no_auth and not self.passcode_hash:
            raise RuntimeError(
                "PROMPT_DATA_PASSCODE_HASH is required unless PROMPT_DATA_DEV_NO_AUTH=1 (localhost dev only)."
            )
        if not self.dev_no_auth and not self.session_secret:
            raise RuntimeError(
                "PROMPT_DATA_SESSION_SECRET is required unless PROMPT_DATA_DEV_NO_AUTH=1."
            )
        if self.dev_no_auth and self.host not in {"127.0.0.1", "localhost"}:
            raise RuntimeError("PROMPT_DATA_DEV_NO_AUTH=1 is only allowed when binding to 127.0.0.1/localhost.")
        if not self.session_secret:
            self.session_secret = secrets.token_hex(32)

    @staticmethod
    def _normalize_base_path(raw: str) -> str:
        val = (raw or "").strip()
        if not val or val == "/":
            return ""
        if not val.startswith("/"):
            val = "/" + val
        return val.rstrip("/")

    @classmethod
    def from_env(cls) -> "AppConfig":
        return cls(
            host=os.environ.get("PROMPT_DATA_HOST", "127.0.0.1"),
            port=int(os.environ.get("PROMPT_DATA_PORT", "4319")),
            base_path=os.environ.get("PROMPT_DATA_BASE_PATH", ""),
            db_path=os.environ.get("PROMPT_DATA_DB_PATH", str(DEFAULT_DB_PATH)),
            catalog_path=os.environ.get("PROMPT_DATA_CATALOG_PATH", str(DEFAULT_CATALOG_PATH)),
            frontend_dir=os.environ.get("PROMPT_DATA_FRONTEND_DIR", str(DEFAULT_FRONTEND_DIR)),
            passcode_hash=os.environ.get("PROMPT_DATA_PASSCODE_HASH", ""),
            session_secret=os.environ.get("PROMPT_DATA_SESSION_SECRET", ""),
            dev_no_auth=os.environ.get("PROMPT_DATA_DEV_NO_AUTH", "0") == "1",
            cookie_secure=os.environ.get("PROMPT_DATA_COOKIE_SECURE", "0") == "1",
        )


class PromptDataServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.store = PromptStore(config.db_path)
        self.rate_limiter = LoginRateLimiter(max_failures=10, window_seconds=900)
        self.catalog = self._load_catalog(config.catalog_path)
        self.builtin_ids = {cmd["id"] for cmd in self.catalog.get("commands", [])}
        super().__init__((config.host, config.port), PromptDataHandler)

    @staticmethod
    def _load_catalog(path: Path) -> dict[str, Any]:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or "routes" not in data or "commands" not in data:
            raise ValueError(f"Invalid catalog file: {path}")
        return data

    def build_bootstrap(self) -> dict[str, Any]:
        stats = self.store.get_all_stats()
        commands: list[dict[str, Any]] = []
        for item in self.catalog.get("commands", []):
            st = stats.get(item["id"], {"count": 0, "lastCopiedAt": None})
            commands.append(
                {
                    **item,
                    "source": "builtin",
                    "count": st["count"],
                    "lastCopiedAt": st["lastCopiedAt"],
                }
            )
        for item in self.store.list_custom_commands():
            st = stats.get(item["id"], {"count": 0, "lastCopiedAt": None})
            commands.append(
                {
                    **item,
                    "count": st["count"],
                    "lastCopiedAt": st["lastCopiedAt"],
                }
            )
        return {
            "version": APP_VERSION,
            "title": self.catalog.get("title", "Prompt Data"),
            "subtitle": self.catalog.get("subtitle", ""),
            "sharedVars": self.catalog.get("sharedVars", []),
            "routes": self.catalog.get("routes", []),
            "commands": commands,
            "quickVars": self.store.get_quick_vars(),
            "authRequired": not self.config.dev_no_auth,
        }


class PromptDataHandler(BaseHTTPRequestHandler):
    server: PromptDataServer  # type: ignore[assignment]

    def log_message(self, fmt: str, *args: Any) -> None:
        # Compact structured access log without leaking request bodies or cookies.
        sys.stdout.write(f"[prompt-data] {self._client_ip()} {fmt % args}\n")
        sys.stdout.flush()

    def _client_ip(self) -> str:
        # Trust X-Real-IP only when traffic arrives from loopback reverse proxy.
        peer_ip = self.client_address[0] if self.client_address else "unknown"
        if peer_ip in {"127.0.0.1", "::1"}:
            real_ip = self.headers.get("X-Real-IP", "").strip()
            if real_ip:
                return real_ip
            fwd = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            if fwd:
                return fwd
        return peer_ip

    def _is_https(self) -> bool:
        if self.server.config.cookie_secure:
            return True
        proto = self.headers.get("X-Forwarded-Proto", "").lower().strip()
        return proto == "https"

    def _cookie_path(self) -> str:
        prefix = self.headers.get("X-Forwarded-Prefix", "").strip()
        if prefix:
            norm = AppConfig._normalize_base_path(prefix)
            return norm or "/"
        return self.server.config.base_path or "/"

    def _normalized_path(self) -> str:
        raw_path = unquote(urlsplit(self.path).path)
        base = self.server.config.base_path
        if base and raw_path == base:
            return "/"
        if base and raw_path.startswith(base + "/"):
            return raw_path[len(base) :]
        return raw_path

    def _is_authenticated(self) -> bool:
        if self.server.config.dev_no_auth:
            return True
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return False
        jar = SimpleCookie()
        try:
            jar.load(raw_cookie)
        except Exception:
            return False
        morsel = jar.get(COOKIE_NAME)
        if morsel is None:
            return False
        return verify_session_token(morsel.value, self.server.config.session_secret)

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self, max_bytes: int = 65_536) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length", "0").strip()
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if length < 0 or length > max_bytes:
            raise ValueError(f"Request payload exceeds {max_bytes} bytes.")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Invalid JSON request body.") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def _require_auth(self) -> bool:
        if self._is_authenticated():
            return True
        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "请先输入访问口令解锁工作台。", "code": "UNAUTHORIZED"})
        return False

    def _serve_static(self, rel_path: str, head_only: bool = False) -> None:
        if rel_path in {"", "/"}:
            target_rel = "index.html"
        else:
            target_rel = rel_path.lstrip("/")
        frontend_root = self.server.config.frontend_dir.resolve()
        candidate = (frontend_root / target_rel).resolve()
        if not str(candidate).startswith(str(frontend_root) + os.sep) and candidate != frontend_root:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
            return
        if not candidate.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        ext = candidate.suffix.lower()
        content_type = STATIC_MIME_MAP.get(ext) or mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        data = candidate.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache" if ext in {".html", ".js", ".css"} else "public, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def do_HEAD(self) -> None:
        path = self._normalized_path()
        if path == "/api/health":
            body = json.dumps(
                {"ok": True, "version": APP_VERSION, "basePath": self.server.config.base_path or "/"},
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            return
        if path.startswith("/api/"):
            self.send_response(HTTPStatus.METHOD_NOT_ALLOWED)
            self.end_headers()
            return
        self._serve_static(path, head_only=True)

    def _command_exists(self, command_id: str) -> bool:
        if command_id in self.server.builtin_ids:
            return True
        return self.server.store.get_custom_command(command_id) is not None

    def do_GET(self) -> None:
        path = self._normalized_path()

        if path == "/api/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "version": APP_VERSION,
                    "basePath": self.server.config.base_path or "/",
                },
            )
            return

        if path == "/api/auth/status":
            self._send_json(
                HTTPStatus.OK,
                {
                    "authenticated": self._is_authenticated(),
                    "authRequired": not self.server.config.dev_no_auth,
                },
            )
            return

        if path == "/api/bootstrap":
            if not self._require_auth():
                return
            self._send_json(HTTPStatus.OK, self.server.build_bootstrap())
            return

        if path == "/api/state/export":
            if not self._require_auth():
                return
            snapshot = self.server.store.export_state()
            self._send_json(
                HTTPStatus.OK,
                snapshot,
                extra_headers=[
                    ("Content-Disposition", 'attachment; filename="prompt-data-backup.json"'),
                ],
            )
            return

        if path.startswith("/api/"):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "API endpoint not found."})
            return

        self._serve_static(path)

    def do_POST(self) -> None:
        path = self._normalized_path()

        if path == "/api/auth/login":
            if self.server.config.dev_no_auth:
                self._send_json(HTTPStatus.OK, {"authenticated": True})
                return
            client_ip = self._client_ip()
            blocked_for = self.server.rate_limiter.check_blocked(client_ip)
            if blocked_for > 0:
                self._send_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {
                        "error": f"尝试次数过多，请 {blocked_for} 秒后再试。",
                        "retryAfter": blocked_for,
                    },
                    extra_headers=[("Retry-After", str(blocked_for))],
                )
                return
            try:
                body = self._read_json_body(max_bytes=4096)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            passcode = str(body.get("passcode", ""))
            if not verify_passcode(passcode, self.server.config.passcode_hash):
                attempts = self.server.rate_limiter.record_failure(client_ip)
                remaining = max(0, self.server.rate_limiter.max_failures - attempts)
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {
                        "error": f"口令错误，请重试（本时段还可尝试 {remaining} 次）。",
                        "remaining": remaining,
                    },
                )
                return
            self.server.rate_limiter.clear(client_ip)
            token = create_session_token(self.server.config.session_secret, DEFAULT_SESSION_TTL_SECONDS)
            cookie_parts = [
                f"{COOKIE_NAME}={token}",
                f"Path={self._cookie_path()}",
                f"Max-Age={DEFAULT_SESSION_TTL_SECONDS}",
                "HttpOnly",
                "SameSite=Lax",
            ]
            if self._is_https():
                cookie_parts.append("Secure")
            self._send_json(
                HTTPStatus.OK,
                {"authenticated": True},
                extra_headers=[("Set-Cookie", "; ".join(cookie_parts))],
            )
            return

        if path == "/api/auth/logout":
            cookie_parts = [
                f"{COOKIE_NAME}=",
                f"Path={self._cookie_path()}",
                "Max-Age=0",
                "HttpOnly",
                "SameSite=Lax",
            ]
            if self._is_https():
                cookie_parts.append("Secure")
            self._send_json(
                HTTPStatus.OK,
                {"authenticated": False},
                extra_headers=[("Set-Cookie", "; ".join(cookie_parts))],
            )
            return

        if not self._require_auth():
            return

        parts = [p for p in path.split("/") if p]

        # POST /api/commands/<id>/copy
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "commands" and parts[3] == "copy":
            cmd_id = parts[2]
            if not self._command_exists(cmd_id):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "未找到该指令。"})
                return
            try:
                result = self.server.store.record_copy(cmd_id)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        # POST /api/commands/<id>/reset-count
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "commands" and parts[3] == "reset-count":
            cmd_id = parts[2]
            if not self._command_exists(cmd_id):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "未找到该指令。"})
                return
            try:
                result = self.server.store.reset_count(cmd_id)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        # POST /api/custom-commands
        if path == "/api/custom-commands":
            try:
                body = self._read_json_body(max_bytes=65_536)
                created = self.server.store.create_custom_command(body)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, created)
            return

        # POST /api/state/import
        if path == "/api/state/import":
            try:
                body = self._read_json_body(max_bytes=524_288)
                mode = str(body.get("mode", "merge"))
                data = body.get("data", body)
                summary = self.server.store.import_state(data, mode=mode)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, **summary})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "API endpoint not found."})

    def do_PUT(self) -> None:
        if not self._require_auth():
            return
        path = self._normalized_path()
        parts = [p for p in path.split("/") if p]

        # PUT /api/custom-commands/<id>
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "custom-commands":
            cmd_id = parts[2]
            try:
                body = self._read_json_body(max_bytes=65_536)
                updated = self.server.store.update_custom_command(cmd_id, body)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if updated is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "未找到该自定义指令。"})
                return
            self._send_json(HTTPStatus.OK, updated)
            return

        # PUT /api/quick-vars
        if path == "/api/quick-vars":
            try:
                body = self._read_json_body(max_bytes=16_384)
                saved = self.server.store.set_quick_vars(body)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"quickVars": saved})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "API endpoint not found."})

    def do_DELETE(self) -> None:
        if not self._require_auth():
            return
        path = self._normalized_path()
        parts = [p for p in path.split("/") if p]

        # DELETE /api/custom-commands/<id>
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "custom-commands":
            cmd_id = parts[2]
            try:
                deleted = self.server.store.delete_custom_command(cmd_id)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if not deleted:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "未找到该自定义指令。"})
                return
            self._send_json(HTTPStatus.OK, {"deleted": cmd_id})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "API endpoint not found."})


def main() -> None:
    config = AppConfig.from_env()
    server = PromptDataServer(config)
    sys.stdout.write(
        f"[prompt-data] listening on http://{config.host}:{config.port}{config.base_path or '/'} "
        f"(auth={'off' if config.dev_no_auth else 'on'}, db={config.db_path})\n"
    )
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
