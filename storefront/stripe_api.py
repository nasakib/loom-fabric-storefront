"""Spotlight Local-compatible Stripe Checkout & HMAC-SHA256 webhook verification."""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from typing import Any, Dict, List

import httpx

STRIPE_API_BASE = "https://api.stripe.com/v1"
STRIPE_API_VERSION = "2023-10-16"


def get_stripe_secret_key() -> str:
    return os.environ.get("STRIPE_SECRET_KEY", "").strip()


def get_stripe_webhook_secret() -> str:
    return os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()


def get_stripe_publishable_key() -> str:
    return (
        os.environ.get("NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY", "").strip()
        or os.environ.get("STRIPE_PUBLISHABLE_KEY", "").strip()
    )


def create_checkout_session(
    *,
    stripe_secret_key: str,
    order_id: str,
    tier: Dict[str, Any],
    customer_org: str,
    customer_email: str,
    success_url: str,
    cancel_url: str,
    final_amount_cents: int | None = None,
    discount_code: str = "",
    discount_cents: int = 0,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    """Create a Stripe Checkout Session supporting Cash App Pay + Card with invoice creation."""
    unit_amount = int(final_amount_cents if final_amount_cents is not None else tier["amount_cents"])
    clean_code = discount_code.strip().upper()
    product_name = f"Loom Fabric Enterprise — {tier['name']}"
    if clean_code:
        product_name += f" (Promo: {clean_code})"

    form: Dict[str, str] = {
        "mode": "payment",
        "payment_method_types[0]": "cashapp",
        "payment_method_types[1]": "card",
        "invoice_creation[enabled]": "true",
        "customer_email": customer_email,
        "client_reference_id": order_id,
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": str(tier["currency"]),
        "line_items[0][price_data][unit_amount]": str(unit_amount),
        "line_items[0][price_data][product_data][name]": product_name,
        "line_items[0][price_data][product_data][description]": str(tier["summary"]),
        "metadata[orderId]": order_id,
        "metadata[tierId]": str(tier["tier_id"]),
        "metadata[customerOrg]": customer_org,
        "metadata[customerEmail]": customer_email,
        "metadata[type]": "loom_license_purchase",
        "success_url": success_url,
        "cancel_url": cancel_url,
    }
    if clean_code:
        form["metadata[discountCode]"] = clean_code
        form["metadata[discountCents]"] = str(int(discount_cents))
    else:
        form["allow_promotion_codes"] = "true"
    resp = httpx.post(
        f"{STRIPE_API_BASE}/checkout/sessions",
        data=form,
        headers={
            "Authorization": f"Bearer {stripe_secret_key}",
            "Stripe-Version": STRIPE_API_VERSION,
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()


def verify_stripe_signature(
    payload: bytes,
    sig_header: str,
    webhook_secret: str,
    tolerance_sec: int = 300,
    now_ts: int | None = None,
) -> bool:
    """Verify Stripe's `Stripe-Signature` (`t=...,v1=...`) header in constant time."""
    if not sig_header or not webhook_secret:
        return False

    timestamp_str = ""
    v1_sigs: List[str] = []
    for part in sig_header.split(","):
        item = part.strip()
        if "=" not in item:
            continue
        key, val = item.split("=", 1)
        if key == "t":
            timestamp_str = val.strip()
        elif key == "v1":
            v1_sigs.append(val.strip())

    if not timestamp_str or not v1_sigs:
        return False

    try:
        ts = int(timestamp_str)
    except ValueError:
        return False

    now = int(time.time()) if now_ts is None else int(now_ts)
    if abs(now - ts) > tolerance_sec:
        return False

    signed_payload = f"{timestamp_str}.".encode("utf-8") + payload
    expected = hmac.new(
        webhook_secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()

    return any(hmac.compare_digest(expected, candidate) for candidate in v1_sigs)


def verify_generic_webhook_signature(payload: bytes, signature: str, secret: str) -> bool:
    """Spotlight-compatible raw HMAC-SHA256 hex webhook verifier (matches `webhook-auth.ts`)."""
    if not payload or not signature or not secret:
        return False
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature.strip(), expected)
