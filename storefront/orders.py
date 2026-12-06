"""Atomic SQLite WAL order store supporting fulfilled, failed, and refunded states."""

from __future__ import annotations

from datetime import datetime, timezone
import hmac
import json
from pathlib import Path
import secrets
import sqlite3
import threading
from typing import Any, Dict, Optional
import uuid


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class OrderStore:
    """Thread-safe SQLite WAL store for Stripe / Cash App orders and idempotent webhooks."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS orders (
                        order_id TEXT PRIMARY KEY,
                        download_token TEXT NOT NULL,
                        tier_id TEXT NOT NULL,
                        amount_cents INTEGER NOT NULL,
                        currency TEXT NOT NULL,
                        customer_org TEXT NOT NULL,
                        customer_email TEXT NOT NULL,
                        stripe_session_id TEXT,
                        stripe_payment_intent TEXT,
                        status TEXT NOT NULL,
                        license_json TEXT,
                        email_sent INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        fulfilled_at TEXT
                    );
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS processed_webhooks (
                        event_id TEXT PRIMARY KEY,
                        event_type TEXT NOT NULL,
                        received_at TEXT NOT NULL
                    );
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_session ON orders (stripe_session_id);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_pi ON orders (stripe_payment_intent);")

    @staticmethod
    def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        d = dict(row)
        d["email_sent"] = bool(d.get("email_sent"))
        return d

    def create_order(
        self,
        *,
        tier_id: str,
        amount_cents: int,
        currency: str,
        customer_org: str,
        customer_email: str,
    ) -> Dict[str, Any]:
        order_id = f"ord_{uuid.uuid4().hex[:16]}"
        download_token = secrets.token_urlsafe(24)
        now = _utc_now()
        with self._lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    conn.execute(
                        """
                        INSERT INTO orders (
                            order_id, download_token, tier_id, amount_cents, currency,
                            customer_org, customer_email, status, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            order_id,
                            download_token,
                            tier_id,
                            int(amount_cents),
                            currency.lower(),
                            customer_org,
                            customer_email,
                            "pending",
                            now,
                        ),
                    )
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise
        created = self.get_order(order_id)
        assert created is not None
        return created

    def attach_stripe_session(self, order_id: str, stripe_session_id: str) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    conn.execute(
                        "UPDATE orders SET stripe_session_id = ? WHERE order_id = ?",
                        (stripe_session_id, order_id),
                    )
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise

    def get_order(self, order_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
                return self._row_to_dict(row)

    def get_order_by_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM orders WHERE stripe_session_id = ?", (session_id,)).fetchone()
                return self._row_to_dict(row)

    def get_order_by_payment_intent(self, payment_intent: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM orders WHERE stripe_payment_intent = ?",
                    (payment_intent,),
                ).fetchone()
                return self._row_to_dict(row)

    def verify_download_token(self, order: Dict[str, Any], token: str) -> bool:
        expected = str(order.get("download_token") or "")
        provided = str(token or "")
        return bool(expected) and hmac.compare_digest(expected, provided)

    def is_webhook_processed(self, event_id: str) -> bool:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT event_id FROM processed_webhooks WHERE event_id = ?", (event_id,)).fetchone()
                return row is not None

    def record_webhook_event(self, event_id: str, event_type: str) -> None:
        now = _utc_now()
        with self._lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    conn.execute(
                        "INSERT OR IGNORE INTO processed_webhooks (event_id, event_type, received_at) VALUES (?, ?, ?)",
                        (event_id, event_type, now),
                    )
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise

    def fulfill_order(
        self,
        *,
        order_id: str,
        event_id: str,
        event_type: str,
        payment_intent: str,
        license_doc: Dict[str, Any],
        email_sent: bool = False,
    ) -> Dict[str, Any]:
        now = _utc_now()
        lic_raw = json.dumps(license_doc, indent=2)
        with self._lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    conn.execute(
                        "INSERT OR IGNORE INTO processed_webhooks (event_id, event_type, received_at) VALUES (?, ?, ?)",
                        (event_id, event_type, now),
                    )
                    conn.execute(
                        """
                        UPDATE orders
                        SET status = 'paid_fulfilled',
                            stripe_payment_intent = ?,
                            license_json = COALESCE(license_json, ?),
                            email_sent = CASE WHEN email_sent = 1 OR ? = 1 THEN 1 ELSE 0 END,
                            fulfilled_at = COALESCE(fulfilled_at, ?)
                        WHERE order_id = ?
                        """,
                        (payment_intent, lic_raw, 1 if email_sent else 0, now, order_id),
                    )
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise
        updated = self.get_order(order_id)
        assert updated is not None
        return updated

    def set_order_status(self, *, order_id: str, status: str, event_id: str, event_type: str) -> Optional[Dict[str, Any]]:
        now = _utc_now()
        with self._lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    conn.execute(
                        "INSERT OR IGNORE INTO processed_webhooks (event_id, event_type, received_at) VALUES (?, ?, ?)",
                        (event_id, event_type, now),
                    )
                    conn.execute("UPDATE orders SET status = ? WHERE order_id = ?", (status, order_id))
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise
        return self.get_order(order_id)

    def mark_email_sent(self, order_id: str) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    conn.execute("UPDATE orders SET email_sent = 1 WHERE order_id = ?", (order_id,))
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise
