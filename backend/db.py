"""SQLite WAL persistence layer for copy stats, custom commands, and quick variables."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

VAR_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_\u4e00-\u9fff-]+)\s*\}\}")
VALID_ROUTE_IDS = {"route-1", "route-2", "route-3", "route-4", "route-5", "custom"}
VALID_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}$")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def extract_template_vars(template: str) -> list[dict[str, str]]:
    """Extract ordered unique {{var}} placeholders from a template string."""
    seen: set[str] = set()
    result: list[dict[str, str]] = []
    for match in VAR_PATTERN.finditer(template):
        key = match.group(1)
        if key not in seen:
            seen.add(key)
            result.append({"key": key, "label": key, "fallback": f"<{key}>"})
    return result


class PromptStore:
    """Thread-safe SQLite store (WAL mode) for runtime user data."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS command_stats (
                    command_id TEXT PRIMARY KEY,
                    copy_count INTEGER NOT NULL DEFAULT 0,
                    last_copied_at TEXT
                );

                CREATE TABLE IF NOT EXISTS custom_commands (
                    id TEXT PRIMARY KEY,
                    route_id TEXT NOT NULL DEFAULT 'custom',
                    title TEXT NOT NULL,
                    trigger_text TEXT NOT NULL DEFAULT '',
                    template TEXT NOT NULL,
                    output_text TEXT NOT NULL DEFAULT '',
                    guardrail TEXT NOT NULL DEFAULT '',
                    vars_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS quick_vars (
                    var_key TEXT PRIMARY KEY,
                    var_value TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                """
            )

    def get_all_stats(self) -> dict[str, dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT command_id, copy_count, last_copied_at FROM command_stats"
            ).fetchall()
        return {
            row["command_id"]: {
                "count": int(row["copy_count"]),
                "lastCopiedAt": row["last_copied_at"],
            }
            for row in rows
        }

    def record_copy(self, command_id: str) -> dict[str, Any]:
        if not VALID_ID_PATTERN.match(command_id):
            raise ValueError("Invalid command id.")
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO command_stats (command_id, copy_count, last_copied_at)
                VALUES (?, 1, ?)
                ON CONFLICT(command_id) DO UPDATE SET
                    copy_count = command_stats.copy_count + 1,
                    last_copied_at = excluded.last_copied_at
                """,
                (command_id, now),
            )
            row = conn.execute(
                "SELECT copy_count, last_copied_at FROM command_stats WHERE command_id = ?",
                (command_id,),
            ).fetchone()
        return {
            "id": command_id,
            "count": int(row["copy_count"]),
            "lastCopiedAt": row["last_copied_at"],
        }

    def reset_count(self, command_id: str) -> dict[str, Any]:
        if not VALID_ID_PATTERN.match(command_id):
            raise ValueError("Invalid command id.")
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO command_stats (command_id, copy_count, last_copied_at)
                VALUES (?, 0, NULL)
                ON CONFLICT(command_id) DO UPDATE SET
                    copy_count = 0,
                    last_copied_at = NULL
                """,
                (command_id,),
            )
        return {"id": command_id, "count": 0, "lastCopiedAt": None}

    def list_custom_commands(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, route_id, title, trigger_text, template, output_text,
                       guardrail, vars_json, created_at, updated_at
                FROM custom_commands
                ORDER BY created_at DESC, id DESC
                """
            ).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            try:
                parsed_vars = json.loads(row["vars_json"]) if row["vars_json"] else []
            except json.JSONDecodeError:
                parsed_vars = extract_template_vars(row["template"])
            items.append(
                {
                    "id": row["id"],
                    "routeId": row["route_id"],
                    "title": row["title"],
                    "trigger": row["trigger_text"],
                    "template": row["template"],
                    "output": row["output_text"],
                    "guardrail": row["guardrail"],
                    "vars": parsed_vars,
                    "source": "custom",
                    "weight": 50,
                    "createdAt": row["created_at"],
                    "updatedAt": row["updated_at"],
                }
            )
        return items

    def get_custom_command(self, command_id: str) -> dict[str, Any] | None:
        for item in self.list_custom_commands():
            if item["id"] == command_id:
                return item
        return None

    def _validate_custom_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        title = str(payload.get("title", "")).strip()
        template = str(payload.get("template", "")).strip()
        if not title:
            raise ValueError("指令标题不能为空。")
        if len(title) > 120:
            raise ValueError("指令标题不能超过 120 字。")
        if not template:
            raise ValueError("指令正文不能为空。")
        if len(template) > 8000:
            raise ValueError("指令正文不能超过 8000 字符。")

        route_id = str(payload.get("routeId", "custom")).strip() or "custom"
        if route_id not in VALID_ROUTE_IDS:
            route_id = "custom"

        trigger = str(payload.get("trigger", "")).strip()[:400]
        output = str(payload.get("output", "")).strip()[:400]
        guardrail = str(payload.get("guardrail", "")).strip()[:600]
        extracted_vars = extract_template_vars(template)

        return {
            "routeId": route_id,
            "title": title,
            "trigger": trigger,
            "template": template,
            "output": output,
            "guardrail": guardrail,
            "vars": extracted_vars,
        }

    def create_custom_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        clean = self._validate_custom_payload(payload)
        now = utc_now_iso()
        cmd_id = f"custom-{uuid.uuid4().hex[:10]}"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO custom_commands
                (id, route_id, title, trigger_text, template, output_text, guardrail, vars_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cmd_id,
                    clean["routeId"],
                    clean["title"],
                    clean["trigger"],
                    clean["template"],
                    clean["output"],
                    clean["guardrail"],
                    json.dumps(clean["vars"], ensure_ascii=False),
                    now,
                    now,
                ),
            )
        return {
            "id": cmd_id,
            **clean,
            "source": "custom",
            "weight": 50,
            "count": 0,
            "lastCopiedAt": None,
            "createdAt": now,
            "updatedAt": now,
        }

    def update_custom_command(self, command_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not VALID_ID_PATTERN.match(command_id):
            raise ValueError("Invalid command id.")
        clean = self._validate_custom_payload(payload)
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE custom_commands
                SET route_id = ?, title = ?, trigger_text = ?, template = ?,
                    output_text = ?, guardrail = ?, vars_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    clean["routeId"],
                    clean["title"],
                    clean["trigger"],
                    clean["template"],
                    clean["output"],
                    clean["guardrail"],
                    json.dumps(clean["vars"], ensure_ascii=False),
                    now,
                    command_id,
                ),
            )
            if cur.rowcount == 0:
                return None
            stat_row = conn.execute(
                "SELECT copy_count, last_copied_at FROM command_stats WHERE command_id = ?",
                (command_id,),
            ).fetchone()
            meta_row = conn.execute(
                "SELECT created_at FROM custom_commands WHERE id = ?",
                (command_id,),
            ).fetchone()
        return {
            "id": command_id,
            **clean,
            "source": "custom",
            "weight": 50,
            "count": int(stat_row["copy_count"]) if stat_row else 0,
            "lastCopiedAt": stat_row["last_copied_at"] if stat_row else None,
            "createdAt": meta_row["created_at"] if meta_row else now,
            "updatedAt": now,
        }

    def delete_custom_command(self, command_id: str) -> bool:
        if not VALID_ID_PATTERN.match(command_id):
            raise ValueError("Invalid command id.")
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM custom_commands WHERE id = ?", (command_id,))
            if cur.rowcount > 0:
                conn.execute("DELETE FROM command_stats WHERE command_id = ?", (command_id,))
                return True
            return False

    def get_quick_vars(self) -> dict[str, str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT var_key, var_value FROM quick_vars").fetchall()
        return {row["var_key"]: row["var_value"] for row in rows}

    def set_quick_vars(self, variables: dict[str, Any]) -> dict[str, str]:
        if not isinstance(variables, dict):
            raise ValueError("Variables payload must be an object.")
        now = utc_now_iso()
        cleaned: dict[str, str] = {}
        for key, val in variables.items():
            k = str(key).strip()
            if not k or len(k) > 40:
                continue
            v = str(val if val is not None else "").strip()[:200]
            cleaned[k] = v
        with self._lock, self._connect() as conn:
            for k, v in cleaned.items():
                conn.execute(
                    """
                    INSERT INTO quick_vars (var_key, var_value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(var_key) DO UPDATE SET
                        var_value = excluded.var_value,
                        updated_at = excluded.updated_at
                    """,
                    (k, v, now),
                )
        return self.get_quick_vars()

    def export_state(self) -> dict[str, Any]:
        return {
            "schemaVersion": 1,
            "exportedAt": utc_now_iso(),
            "stats": self.get_all_stats(),
            "quickVars": self.get_quick_vars(),
            "customCommands": self.list_custom_commands(),
        }

    def import_state(self, payload: dict[str, Any], mode: str = "merge") -> dict[str, int]:
        if mode not in {"merge", "replace"}:
            raise ValueError("Import mode must be 'merge' or 'replace'.")
        if not isinstance(payload, dict):
            raise ValueError("Backup JSON must be an object.")

        stats_in = payload.get("stats", {})
        quick_vars_in = payload.get("quickVars", {})
        custom_in = payload.get("customCommands", [])

        if not isinstance(stats_in, dict) or not isinstance(quick_vars_in, dict) or not isinstance(custom_in, list):
            raise ValueError("Invalid backup JSON structure.")

        now = utc_now_iso()
        imported_custom = 0
        imported_stats = 0

        with self._lock, self._connect() as conn:
            if mode == "replace":
                conn.execute("DELETE FROM command_stats")
                conn.execute("DELETE FROM custom_commands")
                conn.execute("DELETE FROM quick_vars")

            for item in custom_in:
                if not isinstance(item, dict):
                    continue
                clean = self._validate_custom_payload(item)
                raw_id = str(item.get("id", "")).strip()
                cmd_id = raw_id if raw_id.startswith("custom-") and VALID_ID_PATTERN.match(raw_id) else f"custom-{uuid.uuid4().hex[:10]}"
                created_at = str(item.get("createdAt") or now)
                updated_at = str(item.get("updatedAt") or now)
                conn.execute(
                    """
                    INSERT INTO custom_commands
                    (id, route_id, title, trigger_text, template, output_text, guardrail, vars_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        route_id = excluded.route_id,
                        title = excluded.title,
                        trigger_text = excluded.trigger_text,
                        template = excluded.template,
                        output_text = excluded.output_text,
                        guardrail = excluded.guardrail,
                        vars_json = excluded.vars_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        cmd_id,
                        clean["routeId"],
                        clean["title"],
                        clean["trigger"],
                        clean["template"],
                        clean["output"],
                        clean["guardrail"],
                        json.dumps(clean["vars"], ensure_ascii=False),
                        created_at,
                        updated_at,
                    ),
                )
                imported_custom += 1

            for cmd_id, stat in stats_in.items():
                if not isinstance(cmd_id, str) or not VALID_ID_PATTERN.match(cmd_id):
                    continue
                if not isinstance(stat, dict):
                    continue
                try:
                    incoming_count = max(0, int(stat.get("count", 0)))
                except (TypeError, ValueError):
                    continue
                incoming_last = stat.get("lastCopiedAt")
                if incoming_last is not None:
                    incoming_last = str(incoming_last)

                if mode == "merge":
                    conn.execute(
                        """
                        INSERT INTO command_stats (command_id, copy_count, last_copied_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(command_id) DO UPDATE SET
                            copy_count = MAX(command_stats.copy_count, excluded.copy_count),
                            last_copied_at = CASE
                                WHEN excluded.last_copied_at IS NULL THEN command_stats.last_copied_at
                                WHEN command_stats.last_copied_at IS NULL THEN excluded.last_copied_at
                                WHEN excluded.last_copied_at > command_stats.last_copied_at THEN excluded.last_copied_at
                                ELSE command_stats.last_copied_at
                            END
                        """,
                        (cmd_id, incoming_count, incoming_last),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO command_stats (command_id, copy_count, last_copied_at)
                        VALUES (?, ?, ?)
                        """,
                        (cmd_id, incoming_count, incoming_last),
                    )
                imported_stats += 1

            for k, v in quick_vars_in.items():
                key = str(k).strip()
                if not key or len(key) > 40:
                    continue
                val = str(v if v is not None else "").strip()[:200]
                conn.execute(
                    """
                    INSERT INTO quick_vars (var_key, var_value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(var_key) DO UPDATE SET
                        var_value = excluded.var_value,
                        updated_at = excluded.updated_at
                    """,
                    (key, val, now),
                )

        return {"importedCustomCommands": imported_custom, "importedStats": imported_stats}
