"""SQLite WAL durable inbox for webhook alerts and execution state."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from condor.webhook.idempotency import IdempotencyStore
from condor.webhook.intervals import interval_event_fields
from condor.webhook.ledger import default_trades_root

log = logging.getLogger(__name__)

_SECRET_KEYS = {
    "secret",
    "token",
    "password",
    "api_key",
    "apikey",
    "authorization",
    "webhook_secret",
    "x_webhook_secret",
}


def default_db_path() -> Path:
    return default_trades_root() / "webhooks.db"


def redact_payload_secrets(payload: Any) -> Any:
    if isinstance(payload, dict):
        out: dict[str, Any] = {}
        for k, v in payload.items():
            if str(k).lower() in _SECRET_KEYS:
                out[k] = "[REDACTED]"
            else:
                out[k] = redact_payload_secrets(v)
        return out
    if isinstance(payload, list):
        return [redact_payload_secrets(x) for x in payload]
    return payload


@dataclass(frozen=True)
class AcceptResult:
    request_id: str
    duplicate: bool
    accepted_at: str


# Forward-only migrations. Version 1 is the baseline schema.
MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS alerts (
            request_id TEXT PRIMARY KEY,
            strategy_id TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            strategy_snapshot TEXT NOT NULL,
            payload TEXT NOT NULL,
            received_at REAL NOT NULL,
            state TEXT NOT NULL,
            lease_owner TEXT,
            lease_expires_at REAL,
            retry_count INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL,
            terminal_error TEXT,
            attempt_id TEXT,
            UNIQUE(strategy_id, idempotency_key)
        );
        CREATE INDEX IF NOT EXISTS idx_alerts_claim
            ON alerts(state, next_attempt_at, received_at);
        CREATE INDEX IF NOT EXISTS idx_alerts_strategy_received
            ON alerts(strategy_id, received_at DESC);

        CREATE TABLE IF NOT EXISTS execution_attempts (
            attempt_id TEXT PRIMARY KEY,
            request_id TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            started_at REAL NOT NULL,
            controller_id TEXT,
            trading_pair TEXT,
            side INTEGER,
            amount REAL,
            status TEXT NOT NULL,
            error TEXT,
            FOREIGN KEY(request_id) REFERENCES alerts(request_id)
        );
        CREATE INDEX IF NOT EXISTS idx_attempts_request
            ON execution_attempts(request_id);

        CREATE TABLE IF NOT EXISTS executor_bindings (
            executor_id TEXT PRIMARY KEY,
            request_id TEXT,
            strategy_id TEXT NOT NULL,
            trade_id TEXT,
            side INTEGER,
            bound_at REAL NOT NULL,
            exit_recorded INTEGER NOT NULL DEFAULT 0,
            close_type TEXT,
            pnl REAL,
            exited_at REAL
        );
        CREATE INDEX IF NOT EXISTS idx_bindings_strategy
            ON executor_bindings(strategy_id);
        CREATE INDEX IF NOT EXISTS idx_bindings_request
            ON executor_bindings(request_id);

        CREATE TABLE IF NOT EXISTS runtime_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            request_id TEXT,
            strategy_id TEXT,
            detail TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS legacy_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            strategy_id TEXT NOT NULL,
            received_at REAL NOT NULL,
            event_json TEXT NOT NULL,
            source TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_legacy_strategy
            ON legacy_events(strategy_id, received_at DESC);
        """,
    ),
]


class WebhookRepository:
    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else default_db_path()
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()

    def open(self) -> None:
        with self._lock:
            if self._conn is not None:
                return
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(
                self.db_path,
                check_same_thread=False,
                timeout=30.0,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            self._conn = conn
            self._ensure_migrations_table()
            self._apply_migrations()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("WebhookRepository is not open")
        return self._conn

    def schema_version(self) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations"
            ).fetchone()
            return int(row["v"])

    def _ensure_migrations_table(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )
        self.conn.commit()

    def _apply_migrations(self) -> None:
        current = self.schema_version()
        for version, sql in MIGRATIONS:
            if version <= current:
                continue
            self.conn.executescript(sql)
            self.conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (version, datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")),
            )
            self.conn.commit()
            log.info("Applied webhook schema migration v%s", version)

    def accept_alert(
        self,
        *,
        strategy_id: str,
        idempotency_key: str,
        strategy_snapshot: dict[str, Any],
        payload: dict[str, Any],
        now: float | None = None,
        request_id: str | None = None,
    ) -> AcceptResult:
        ts = time.time() if now is None else now
        accepted_at = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        rid = request_id or uuid.uuid4().hex
        safe_payload = redact_payload_secrets(payload)
        with self._lock:
            try:
                self.conn.execute(
                    """
                    INSERT INTO alerts (
                        request_id, strategy_id, idempotency_key, strategy_snapshot,
                        payload, received_at, state, retry_count, next_attempt_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'accepted', 0, ?)
                    """,
                    (
                        rid,
                        strategy_id,
                        idempotency_key,
                        json.dumps(strategy_snapshot, default=str),
                        json.dumps(safe_payload, default=str),
                        ts,
                        ts,
                    ),
                )
                self.conn.commit()
                return AcceptResult(request_id=rid, duplicate=False, accepted_at=accepted_at)
            except sqlite3.IntegrityError:
                self.conn.rollback()
                row = self.conn.execute(
                    """
                    SELECT request_id, received_at FROM alerts
                    WHERE strategy_id=? AND idempotency_key=?
                    """,
                    (strategy_id, idempotency_key),
                ).fetchone()
                if row is None:
                    raise
                dup_at = datetime.fromtimestamp(float(row["received_at"]), tz=timezone.utc)
                return AcceptResult(
                    request_id=str(row["request_id"]),
                    duplicate=True,
                    accepted_at=dup_at.isoformat().replace("+00:00", "Z"),
                )

    def get_alert(self, request_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM alerts WHERE request_id=?", (request_id,)
            ).fetchone()
        if row is None:
            return None
        return self._alert_row(row)

    def count_alerts(self, *, strategy_id: str | None = None) -> int:
        with self._lock:
            if strategy_id:
                row = self.conn.execute(
                    "SELECT COUNT(*) AS c FROM alerts WHERE strategy_id=?",
                    (strategy_id,),
                ).fetchone()
            else:
                row = self.conn.execute("SELECT COUNT(*) AS c FROM alerts").fetchone()
        return int(row["c"])

    def claim_next(
        self,
        *,
        worker_id: str,
        lease_ttl_sec: int,
        now: float | None = None,
        strategy_id: str | None = None,
    ) -> dict[str, Any] | None:
        ts = time.time() if now is None else now
        expires = ts + lease_ttl_sec
        with self._lock:
            # Skip strategies that already have a non-expired processing lease
            busy = {
                r["strategy_id"]
                for r in self.conn.execute(
                    """
                    SELECT DISTINCT strategy_id FROM alerts
                    WHERE state='processing'
                      AND lease_expires_at IS NOT NULL
                      AND lease_expires_at > ?
                    """,
                    (ts,),
                ).fetchall()
            }
            params: list[Any] = [ts, ts]
            sql = """
                SELECT request_id FROM alerts
                WHERE (
                    state='accepted'
                    OR state='retry_wait'
                    OR (state='processing' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?)
                )
                AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
            """
            if strategy_id:
                sql += " AND strategy_id=?"
                params.append(strategy_id)
            sql += " ORDER BY received_at ASC LIMIT 50"
            candidates = self.conn.execute(sql, params).fetchall()
            chosen = None
            for cand in candidates:
                row = self.conn.execute(
                    "SELECT * FROM alerts WHERE request_id=?",
                    (cand["request_id"],),
                ).fetchone()
                if row is None:
                    continue
                sid = row["strategy_id"]
                if sid in busy:
                    continue
                self.conn.execute(
                    """
                    UPDATE alerts
                    SET state='processing', lease_owner=?, lease_expires_at=?, terminal_error=NULL
                    WHERE request_id=?
                    """,
                    (worker_id, expires, cand["request_id"]),
                )
                self.conn.commit()
                chosen = self.conn.execute(
                    "SELECT * FROM alerts WHERE request_id=?",
                    (cand["request_id"],),
                ).fetchone()
                break
            return self._alert_row(chosen) if chosen else None

    def mark_submitted(self, request_id: str, *, attempt_id: str) -> None:
        with self._lock:
            self.conn.execute(
                """
                UPDATE alerts SET state='submitted', attempt_id=?, lease_expires_at=NULL
                WHERE request_id=?
                """,
                (attempt_id, request_id),
            )
            self.conn.commit()

    def mark_executed(self, request_id: str) -> None:
        with self._lock:
            self.conn.execute(
                """
                UPDATE alerts
                SET state='executed', lease_owner=NULL, lease_expires_at=NULL, terminal_error=NULL
                WHERE request_id=?
                """,
                (request_id,),
            )
            self.conn.commit()

    def mark_rejected(self, request_id: str, *, error: str) -> None:
        with self._lock:
            self.conn.execute(
                """
                UPDATE alerts
                SET state='rejected', terminal_error=?, lease_owner=NULL, lease_expires_at=NULL
                WHERE request_id=?
                """,
                (error, request_id),
            )
            self.conn.commit()

    def mark_retry_wait(
        self,
        request_id: str,
        *,
        next_attempt_at: float,
        error: str,
    ) -> None:
        with self._lock:
            self.conn.execute(
                """
                UPDATE alerts
                SET state='retry_wait',
                    next_attempt_at=?,
                    terminal_error=?,
                    retry_count=retry_count+1,
                    lease_owner=NULL,
                    lease_expires_at=NULL
                WHERE request_id=?
                """,
                (next_attempt_at, error, request_id),
            )
            self.conn.commit()

    def mark_dead_letter(self, request_id: str, *, error: str) -> None:
        with self._lock:
            self.conn.execute(
                """
                UPDATE alerts
                SET state='dead_letter',
                    terminal_error=?,
                    lease_owner=NULL,
                    lease_expires_at=NULL
                WHERE request_id=?
                """,
                (error, request_id),
            )
            self.conn.commit()

    def mark_reconcile_required(self, request_id: str, *, error: str) -> None:
        with self._lock:
            self.conn.execute(
                """
                UPDATE alerts
                SET state='reconcile_required',
                    terminal_error=?,
                    lease_owner=NULL,
                    lease_expires_at=NULL
                WHERE request_id=?
                """,
                (error, request_id),
            )
            self.conn.commit()

    def create_attempt(
        self,
        *,
        request_id: str,
        strategy_id: str,
        controller_id: str,
        trading_pair: str,
        side: int,
        amount: float,
        now: float | None = None,
    ) -> str:
        attempt_id = uuid.uuid4().hex
        ts = time.time() if now is None else now
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO execution_attempts (
                    attempt_id, request_id, strategy_id, started_at,
                    controller_id, trading_pair, side, amount, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'started')
                """,
                (
                    attempt_id,
                    request_id,
                    strategy_id,
                    ts,
                    controller_id,
                    trading_pair,
                    side,
                    amount,
                ),
            )
            self.conn.commit()
        return attempt_id

    def update_attempt(self, attempt_id: str, *, status: str, error: str | None = None) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE execution_attempts SET status=?, error=? WHERE attempt_id=?",
                (status, error, attempt_id),
            )
            self.conn.commit()

    def bind_executor(
        self,
        *,
        request_id: str,
        strategy_id: str,
        executor_id: str,
        trade_id: str,
        side: int,
        now: float | None = None,
    ) -> None:
        ts = time.time() if now is None else now
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO executor_bindings (
                    executor_id, request_id, strategy_id, trade_id, side, bound_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(executor_id) DO UPDATE SET
                    request_id=excluded.request_id,
                    strategy_id=excluded.strategy_id,
                    trade_id=excluded.trade_id,
                    side=excluded.side,
                    bound_at=excluded.bound_at
                """,
                (executor_id, request_id, strategy_id, trade_id, side, ts),
            )
            self.conn.commit()

    def get_binding_by_executor(self, executor_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM executor_bindings WHERE executor_id=?",
                (executor_id,),
            ).fetchone()
        return dict(row) if row else None

    def list_open_bindings(self, *, strategy_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if strategy_id:
                rows = self.conn.execute(
                    """
                    SELECT * FROM executor_bindings
                    WHERE strategy_id=? AND exit_recorded=0
                    """,
                    (strategy_id,),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM executor_bindings WHERE exit_recorded=0"
                ).fetchall()
        return [dict(r) for r in rows]

    def record_exit(
        self,
        *,
        executor_id: str,
        close_type: str | None,
        pnl: float | None,
        now: float | None = None,
    ) -> bool:
        """Idempotent exit recording. Returns True if newly recorded."""
        ts = time.time() if now is None else now
        with self._lock:
            row = self.conn.execute(
                "SELECT exit_recorded FROM executor_bindings WHERE executor_id=?",
                (executor_id,),
            ).fetchone()
            if row is None:
                return False
            if int(row["exit_recorded"]) == 1:
                return False
            self.conn.execute(
                """
                UPDATE executor_bindings
                SET exit_recorded=1, close_type=?, pnl=?, exited_at=?
                WHERE executor_id=? AND exit_recorded=0
                """,
                (close_type, pnl, ts, executor_id),
            )
            self.conn.commit()
            return True

    def set_runtime(self, key: str, value: str, *, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO runtime_state(key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, value, ts),
            )
            self.conn.commit()

    def get_runtime(self, key: str) -> str | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM runtime_state WHERE key=?", (key,)
            ).fetchone()
        return None if row is None else str(row["value"])

    def requeue_for_retry(self, request_id: str, *, actor: str) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT state, strategy_id FROM alerts WHERE request_id=?",
                (request_id,),
            ).fetchone()
            if row is None:
                return False
            if row["state"] not in {"dead_letter", "rejected", "reconcile_required"}:
                return False
            prev = row["state"]
            self.conn.execute(
                """
                UPDATE alerts
                SET state='accepted',
                    retry_count=0,
                    next_attempt_at=?,
                    terminal_error=NULL,
                    lease_owner=NULL,
                    lease_expires_at=NULL
                WHERE request_id=?
                """,
                (time.time(), request_id),
            )
            self.conn.execute(
                """
                INSERT INTO audit_log(ts, actor, action, request_id, strategy_id, detail)
                VALUES (?, ?, 'manual_retry', ?, ?, ?)
                """,
                (
                    time.time(),
                    actor,
                    request_id,
                    row["strategy_id"],
                    json.dumps({"previous_state": prev}),
                ),
            )
            self.conn.commit()
            return True

    def list_audit(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["detail"] = json.loads(d["detail"])
            except Exception:
                pass
            out.append(d)
        return out

    def list_activity(
        self,
        *,
        strategy_id: str,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT * FROM alerts
                WHERE strategy_id=?
                ORDER BY received_at DESC
                LIMIT ? OFFSET ?
                """,
                (strategy_id, limit, offset),
            ).fetchall()
            legacy = self.conn.execute(
                """
                SELECT event_json, received_at FROM legacy_events
                WHERE strategy_id=?
                ORDER BY received_at DESC
                LIMIT ?
                """,
                (strategy_id, limit),
            ).fetchall()
        events = [self._alert_as_event(self._alert_row(r)) for r in rows]
        for lr in legacy:
            try:
                ev = json.loads(lr["event_json"])
            except Exception:
                continue
            ev.setdefault("ts", datetime.fromtimestamp(float(lr["received_at"]), tz=timezone.utc)
                          .isoformat().replace("+00:00", "Z"))
            events.append(ev)
        events.sort(key=lambda e: e.get("ts") or "", reverse=True)
        return events[:limit]

    def queue_stats(self, *, strategy_id: str | None = None) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            where = "WHERE 1=1"
            params: list[Any] = []
            if strategy_id:
                where += " AND strategy_id=?"
                params.append(strategy_id)
            rows = self.conn.execute(
                f"SELECT state, received_at FROM alerts {where}",
                params,
            ).fetchall()
        pending = processing = retry = dead = 0
        oldest: float | None = None
        for r in rows:
            st = r["state"]
            if st == "accepted":
                pending += 1
                oldest = r["received_at"] if oldest is None else min(oldest, float(r["received_at"]))
            elif st == "retry_wait":
                pending += 1
                retry += 1
                oldest = r["received_at"] if oldest is None else min(oldest, float(r["received_at"]))
            elif st == "processing":
                processing += 1
            elif st == "dead_letter":
                dead += 1
        return {
            "pending_count": pending,
            "processing_count": processing,
            "retry_count": retry,
            "dead_letter_count": dead,
            "oldest_queued_age_sec": None if oldest is None else max(0.0, now - float(oldest)),
        }

    def import_legacy(self, trades_root: Path | None = None) -> dict[str, int]:
        root = trades_root or default_trades_root()
        imported_keys = 0
        imported_events = 0
        flag = self.get_runtime("legacy_import_complete")
        # Allow re-entry for incremental imports; track per-key via unique constraint

        idem_path = root / "_idempotency.json"
        if idem_path.exists():
            store = IdempotencyStore(idem_path)
            # Directly read keys from file
            try:
                data = json.loads(idem_path.read_text(encoding="utf-8"))
                keys = data.get("keys") or {}
            except Exception:
                keys = {}
            for key, ts in keys.items():
                # strategy_id is prefix before first ':'
                parts = str(key).split(":", 1)
                strategy_id = parts[0] if parts else "unknown"
                result = self.accept_alert(
                    strategy_id=strategy_id,
                    idempotency_key=str(key),
                    strategy_snapshot={"strategy_id": strategy_id, "imported": True},
                    payload={"imported": True, "source": "idempotency"},
                    now=float(ts) if ts else time.time(),
                )
                if not result.duplicate:
                    self.mark_rejected(result.request_id, error="imported_idempotency_only")
                    imported_keys += 1
                else:
                    # already present
                    pass

        if root.exists():
            for strat_dir in root.iterdir():
                if not strat_dir.is_dir():
                    continue
                strategy_id = strat_dir.name
                trades = strat_dir / "trades.jsonl"
                if not trades.exists():
                    continue
                for line in trades.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    # Dedup by storing fingerprint
                    fingerprint = f"legacy:{strategy_id}:{line[:120]}"
                    with self._lock:
                        exists = self.conn.execute(
                            "SELECT 1 FROM runtime_state WHERE key=?",
                            (fingerprint,),
                        ).fetchone()
                        if exists:
                            continue
                        ts_raw = event.get("ts")
                        try:
                            if isinstance(ts_raw, str) and ts_raw.endswith("Z"):
                                received = datetime.fromisoformat(
                                    ts_raw.replace("Z", "+00:00")
                                ).timestamp()
                            else:
                                received = time.time()
                        except Exception:
                            received = time.time()
                        self.conn.execute(
                            """
                            INSERT INTO legacy_events(strategy_id, received_at, event_json, source)
                            VALUES (?, ?, ?, 'trades.jsonl')
                            """,
                            (strategy_id, received, json.dumps(event, default=str)),
                        )
                        self.conn.execute(
                            """
                            INSERT INTO runtime_state(key, value, updated_at)
                            VALUES (?, '1', ?)
                            """,
                            (fingerprint, time.time()),
                        )
                        # Bind executor if present
                        eid = event.get("executor_id")
                        if eid and event.get("event") == "entry":
                            side_raw = event.get("side")
                            side = 1 if side_raw in ("long", 1, "1") else 2 if side_raw in (
                                "short",
                                2,
                                "2",
                            ) else None
                            self.conn.execute(
                                """
                                INSERT OR IGNORE INTO executor_bindings (
                                    executor_id, request_id, strategy_id, trade_id, side, bound_at
                                ) VALUES (?, NULL, ?, ?, ?, ?)
                                """,
                                (
                                    str(eid),
                                    strategy_id,
                                    event.get("trade_id"),
                                    side,
                                    received,
                                ),
                            )
                        self.conn.commit()
                        imported_events += 1

        self.set_runtime("legacy_import_complete", "1")
        _ = flag
        return {"idempotency_keys": imported_keys, "trade_events": imported_events}

    def compact_terminal(self, *, retention_days: int, now: float | None = None) -> int:
        ts = time.time() if now is None else now
        cutoff = ts - retention_days * 86400
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT request_id, strategy_id FROM alerts
                WHERE state IN ('executed', 'rejected', 'dead_letter')
                  AND received_at < ?
                  AND payload != '{}'
                """,
                (cutoff,),
            ).fetchall()
            for r in rows:
                snap = json.dumps({"strategy_id": r["strategy_id"], "compacted": True})
                self.conn.execute(
                    "UPDATE alerts SET payload='{}', strategy_snapshot=? WHERE request_id=?",
                    (snap, r["request_id"]),
                )
            self.conn.commit()
            return len(rows)

    def backup_to(self, dest: Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            # Online backup API
            dest_conn = sqlite3.connect(dest)
            try:
                self.conn.backup(dest_conn)
            finally:
                dest_conn.close()
        return dest

    def integrity_ok(self) -> bool:
        with self._lock:
            row = self.conn.execute("PRAGMA integrity_check").fetchone()
        return bool(row) and str(row[0]).lower() == "ok"

    def _alert_row(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        for key in ("strategy_snapshot", "payload"):
            try:
                d[key] = json.loads(d[key]) if d.get(key) else {}
            except Exception:
                pass
        return d

    def _alert_as_event(self, alert: dict[str, Any]) -> dict[str, Any]:
        ts = datetime.fromtimestamp(float(alert["received_at"]), tz=timezone.utc)
        payload = alert.get("payload") or {}
        snap = alert.get("strategy_snapshot") or {}
        alert_iv = payload.get("interval") if isinstance(payload, dict) else None
        chart = ""
        if isinstance(snap, dict):
            chart = str(snap.get("chart_interval") or "")
        iv = interval_event_fields(alert_interval=alert_iv, chart_interval=chart)
        return {
            "ts": ts.isoformat().replace("+00:00", "Z"),
            "event": "alert",
            "request_id": alert["request_id"],
            "strategy_id": alert["strategy_id"],
            "state": alert["state"],
            "status": alert["state"],
            "retry_count": alert.get("retry_count", 0),
            "terminal_error": alert.get("terminal_error"),
            "payload": payload,
            "idempotency_key": alert.get("idempotency_key"),
            **iv,
        }


_repo_singleton: WebhookRepository | None = None
_repo_lock = threading.Lock()


def get_webhook_repository() -> WebhookRepository:
    global _repo_singleton
    with _repo_lock:
        if _repo_singleton is None:
            _repo_singleton = WebhookRepository()
            _repo_singleton.open()
        return _repo_singleton


def reset_webhook_repository_for_tests() -> None:
    global _repo_singleton
    with _repo_lock:
        if _repo_singleton is not None:
            _repo_singleton.close()
        _repo_singleton = None
