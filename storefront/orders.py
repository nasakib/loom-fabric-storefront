"""Atomic SQLite WAL order & discount-code store supporting comp licenses, Stripe discounts, and refunds."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
from typing import Any, Dict, List, Optional
import uuid

_CODE_RE = re.compile(r"^[A-Z0-9_-]{3,40}$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    dt_val = datetime.fromisoformat(str(raw))
    if dt_val.tzinfo is None:
        dt_val = dt_val.replace(tzinfo=timezone.utc)
    return dt_val


def normalize_discount_code(raw: str) -> str:
    code = (raw or "").strip().upper()
    if not _CODE_RE.fullmatch(code):
        raise ValueError("Discount code must be 3-40 characters (letters, numbers, '-' or '_').")
    return code


def compute_discount_amounts(
    *,
    percent_off: Optional[int],
    amount_off_cents: Optional[int],
    original_cents: int,
) -> tuple[int, int]:
    """Return `(discount_cents, final_cents)` honoring 100%-free comps and Stripe's $0.50 minimum."""
    orig = max(0, int(original_cents))
    if percent_off is not None:
        pct = int(percent_off)
        if pct >= 100:
            return orig, 0
        discount = int(round(orig * pct / 100.0))
        final = max(0, orig - discount)
    else:
        amt = int(amount_off_cents or 0)
        discount = min(orig, max(0, amt))
        final = max(0, orig - discount)

    if 0 < final < 50:
        final = 50
        discount = max(0, orig - final)
    return discount, final


class OrderStore:
    """Thread-safe SQLite WAL store for Stripe / Cash App orders, discount codes, and idempotent webhooks."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()
        self.seed_discount_codes_from_env()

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
                        discount_code TEXT,
                        discount_cents INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        fulfilled_at TEXT
                    );
                    """
                )
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(orders);").fetchall()}
                if "discount_code" not in cols:
                    conn.execute("ALTER TABLE orders ADD COLUMN discount_code TEXT;")
                if "discount_cents" not in cols:
                    conn.execute("ALTER TABLE orders ADD COLUMN discount_cents INTEGER NOT NULL DEFAULT 0;")

                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS discount_codes (
                        code TEXT PRIMARY KEY,
                        percent_off INTEGER,
                        amount_off_cents INTEGER,
                        allowed_tiers_json TEXT,
                        max_uses INTEGER,
                        uses_count INTEGER NOT NULL DEFAULT 0,
                        active INTEGER NOT NULL DEFAULT 1,
                        expires_at TEXT,
                        note TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL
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
        d["discount_cents"] = int(d.get("discount_cents") or 0)
        return d

    @staticmethod
    def _discount_row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        d = dict(row)
        raw_tiers = d.pop("allowed_tiers_json", None)
        d["allowed_tiers"] = json.loads(raw_tiers) if raw_tiers else []
        d["active"] = bool(d.get("active"))
        d["uses_count"] = int(d.get("uses_count") or 0)
        d["max_uses"] = int(d["max_uses"]) if d.get("max_uses") is not None else None
        d["percent_off"] = int(d["percent_off"]) if d.get("percent_off") is not None else None
        d["amount_off_cents"] = int(d["amount_off_cents"]) if d.get("amount_off_cents") is not None else None
        d["remaining_uses"] = (
            max(0, d["max_uses"] - d["uses_count"]) if d["max_uses"] is not None else None
        )
        return d

    def upsert_discount_code(
        self,
        *,
        code: str,
        percent_off: Optional[int] = None,
        amount_off_cents: Optional[int] = None,
        allowed_tiers: Optional[List[str]] = None,
        max_uses: Optional[int] = None,
        expires_at: Optional[str] = None,
        note: str = "",
        active: bool = True,
    ) -> Dict[str, Any]:
        norm_code = normalize_discount_code(code)
        has_pct = percent_off is not None
        has_amt = amount_off_cents is not None
        if has_pct == has_amt:
            raise ValueError("Provide exactly one of percent_off (1-100) or amount_off_cents (>= 100).")
        if has_pct:
            pct = int(percent_off)  # type: ignore[arg-type]
            if not (1 <= pct <= 100):
                raise ValueError("percent_off must be between 1 and 100.")
            amt = None
        else:
            amt = int(amount_off_cents)  # type: ignore[arg-type]
            if amt < 100:
                raise ValueError("amount_off_cents must be at least 100 ($1.00).")
            pct = None

        if max_uses is not None and int(max_uses) < 1:
            raise ValueError("max_uses must be >= 1 when specified.")

        clean_tiers = [str(t).strip() for t in (allowed_tiers or []) if str(t).strip()]
        tiers_json = json.dumps(clean_tiers) if clean_tiers else None
        if expires_at:
            _parse_iso(expires_at)

        now = _utc_now()
        with self._lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    conn.execute(
                        """
                        INSERT INTO discount_codes (
                            code, percent_off, amount_off_cents, allowed_tiers_json,
                            max_uses, uses_count, active, expires_at, note, created_at
                        ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                        ON CONFLICT(code) DO UPDATE SET
                            percent_off = excluded.percent_off,
                            amount_off_cents = excluded.amount_off_cents,
                            allowed_tiers_json = excluded.allowed_tiers_json,
                            max_uses = excluded.max_uses,
                            active = excluded.active,
                            expires_at = excluded.expires_at,
                            note = excluded.note
                        """,
                        (
                            norm_code,
                            pct,
                            amt,
                            tiers_json,
                            int(max_uses) if max_uses is not None else None,
                            1 if active else 0,
                            expires_at,
                            (note or "")[:200],
                            now,
                        ),
                    )
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise
        saved = self.get_discount_code(norm_code)
        assert saved is not None
        return saved

    def seed_discount_codes_from_env(self) -> int:
        raw = os.environ.get("LOOM_DISCOUNT_CODES_JSON", "").strip()
        if not raw:
            return 0
        try:
            items = json.loads(raw)
        except ValueError:
            return 0
        if not isinstance(items, list):
            return 0
        count = 0
        for item in items:
            if not isinstance(item, dict) or not item.get("code"):
                continue
            try:
                self.upsert_discount_code(
                    code=str(item["code"]),
                    percent_off=item.get("percent_off"),
                    amount_off_cents=item.get("amount_off_cents"),
                    allowed_tiers=item.get("allowed_tiers"),
                    max_uses=item.get("max_uses"),
                    expires_at=item.get("expires_at"),
                    note=str(item.get("note") or ""),
                    active=bool(item.get("active", True)),
                )
                count += 1
            except ValueError:
                continue
        return count

    def get_discount_code(self, code: str) -> Optional[Dict[str, Any]]:
        clean = (code or "").strip().upper()
        if not clean:
            return None
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM discount_codes WHERE code = ?", (clean,)).fetchone()
                return self._discount_row_to_dict(row)

    def list_discount_codes(self) -> List[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute("SELECT * FROM discount_codes ORDER BY created_at DESC").fetchall()
                return [self._discount_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def count_active_discount_codes(self) -> int:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT COUNT(*) AS cnt FROM discount_codes WHERE active = 1").fetchone()
                return int(row["cnt"]) if row else 0

    def deactivate_discount_code(self, code: str) -> Optional[Dict[str, Any]]:
        clean = (code or "").strip().upper()
        with self._lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    conn.execute("UPDATE discount_codes SET active = 0 WHERE code = ?", (clean,))
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise
        return self.get_discount_code(clean)

    def evaluate_discount(
        self,
        code: str,
        *,
        tier_id: str,
        original_cents: int,
    ) -> Dict[str, Any]:
        clean = (code or "").strip().upper()
        base = {
            "valid": False,
            "code": clean,
            "percent_off": None,
            "amount_off_cents": None,
            "original_cents": int(original_cents),
            "discount_cents": 0,
            "final_cents": int(original_cents),
            "is_free": False,
            "remaining_uses": None,
            "label": "",
            "reason": "",
        }
        if not clean:
            base["reason"] = "Enter a discount code."
            return base

        rec = self.get_discount_code(clean)
        if rec is None:
            base["reason"] = f"Discount code '{clean}' was not found."
            return base
        if not rec["active"]:
            base["reason"] = f"Discount code '{clean}' has been deactivated."
            return base

        exp_dt = _parse_iso(rec.get("expires_at"))
        if exp_dt is not None and datetime.now(timezone.utc) >= exp_dt:
            base["reason"] = f"Discount code '{clean}' has expired."
            return base

        allowed = rec.get("allowed_tiers") or []
        if allowed and tier_id not in allowed:
            base["reason"] = f"Code '{clean}' only applies to: {', '.join(allowed)}."
            return base

        if rec["max_uses"] is not None and rec["uses_count"] >= rec["max_uses"]:
            base["reason"] = f"Discount code '{clean}' has reached its maximum usage limit."
            return base

        discount_cents, final_cents = compute_discount_amounts(
            percent_off=rec.get("percent_off"),
            amount_off_cents=rec.get("amount_off_cents"),
            original_cents=original_cents,
        )
        if final_cents == 0:
            label = "100% OFF — Free Signed Key"
        elif rec.get("percent_off") is not None:
            label = f"{rec['percent_off']}% OFF (-${discount_cents / 100:,.2f})"
        else:
            label = f"-${discount_cents / 100:,.2f} OFF"

        return {
            "valid": True,
            "code": clean,
            "percent_off": rec.get("percent_off"),
            "amount_off_cents": rec.get("amount_off_cents"),
            "original_cents": int(original_cents),
            "discount_cents": discount_cents,
            "final_cents": final_cents,
            "is_free": final_cents == 0,
            "remaining_uses": rec.get("remaining_uses"),
            "label": label,
            "reason": "Applied",
        }

    def create_order(
        self,
        *,
        tier_id: str,
        amount_cents: int,
        currency: str,
        customer_org: str,
        customer_email: str,
        discount_code: Optional[str] = None,
        discount_cents: int = 0,
    ) -> Dict[str, Any]:
        order_id = f"ord_{uuid.uuid4().hex[:16]}"
        download_token = secrets.token_urlsafe(24)
        now = _utc_now()
        clean_code = discount_code.strip().upper() if discount_code else None
        with self._lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    conn.execute(
                        """
                        INSERT INTO orders (
                            order_id, download_token, tier_id, amount_cents, currency,
                            customer_org, customer_email, status, discount_code, discount_cents, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                            clean_code,
                            int(discount_cents),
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
                    cur_row = conn.execute(
                        "SELECT status, discount_code FROM orders WHERE order_id = ?",
                        (order_id,),
                    ).fetchone()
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
                    if cur_row and cur_row["status"] != "paid_fulfilled" and cur_row["discount_code"]:
                        conn.execute(
                            "UPDATE discount_codes SET uses_count = uses_count + 1 WHERE code = ?",
                            (cur_row["discount_code"],),
                        )
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise
        updated = self.get_order(order_id)
        assert updated is not None
        return updated

    def redeem_comp_order(
        self,
        *,
        code: str,
        tier_id: str,
        original_cents: int,
        currency: str,
        customer_org: str,
        customer_email: str,
        license_doc: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Atomically verify & consume 1 use of a 100%-off code and store a fulfilled order."""
        clean_code = (code or "").strip().upper()
        order_id = f"ord_{uuid.uuid4().hex[:16]}"
        download_token = secrets.token_urlsafe(24)
        now = _utc_now()
        lic_raw = json.dumps(license_doc, indent=2)

        with self._lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    row = conn.execute("SELECT * FROM discount_codes WHERE code = ?", (clean_code,)).fetchone()
                    rec = self._discount_row_to_dict(row)
                    if rec is None:
                        raise ValueError(f"Discount code '{clean_code}' was not found.")
                    if not rec["active"]:
                        raise ValueError(f"Discount code '{clean_code}' has been deactivated.")
                    exp_dt = _parse_iso(rec.get("expires_at"))
                    if exp_dt is not None and datetime.now(timezone.utc) >= exp_dt:
                        raise ValueError(f"Discount code '{clean_code}' has expired.")
                    allowed = rec.get("allowed_tiers") or []
                    if allowed and tier_id not in allowed:
                        raise ValueError(f"Code '{clean_code}' is not valid for tier '{tier_id}'.")
                    if rec["max_uses"] is not None and rec["uses_count"] >= rec["max_uses"]:
                        raise ValueError(f"Discount code '{clean_code}' has reached its maximum usage limit.")

                    discount_cents, final_cents = compute_discount_amounts(
                        percent_off=rec.get("percent_off"),
                        amount_off_cents=rec.get("amount_off_cents"),
                        original_cents=original_cents,
                    )
                    if final_cents != 0:
                        raise ValueError(f"Discount code '{clean_code}' does not reduce this tier to $0.")

                    conn.execute(
                        "UPDATE discount_codes SET uses_count = uses_count + 1 WHERE code = ?",
                        (clean_code,),
                    )
                    conn.execute(
                        """
                        INSERT INTO orders (
                            order_id, download_token, tier_id, amount_cents, currency,
                            customer_org, customer_email, stripe_payment_intent, status,
                            license_json, discount_code, discount_cents, created_at, fulfilled_at
                        ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, 'paid_fulfilled', ?, ?, ?, ?, ?)
                        """,
                        (
                            order_id,
                            download_token,
                            tier_id,
                            currency.lower(),
                            customer_org,
                            customer_email,
                            f"comp_{clean_code}",
                            lic_raw,
                            clean_code,
                            int(discount_cents),
                            now,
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


def compute_expires_iso(expires_days: Optional[int]) -> Optional[str]:
    if expires_days is None:
        return None
    days_int = int(expires_days)
    if days_int < 1:
        raise ValueError("expires_days must be >= 1.")
    return (datetime.now(timezone.utc) + timedelta(days=days_int)).isoformat()
